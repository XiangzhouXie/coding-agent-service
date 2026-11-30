"""One durable-queue dispatcher, with a separate process for each long-running task."""

import fcntl
import logging
import os
import signal
import subprocess
import sys
import threading
import time

from coding_agent.task_store import TASK_ID, TaskStore

logger = logging.getLogger(__name__)


def cleanup_task_containers(task_id: str):
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("Invalid container owner")
    try:
        result = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label=coding-agent.task-id={task_id}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        ids = result.stdout.split() if result.returncode == 0 else []
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        logger.exception("Could not finish task-owned container cleanup")


class QueueWorker:
    def __init__(self, store: TaskStore, *, timeout_seconds: float = 1800,
                 grace_seconds: float = 15, allow_model: bool = False, command_factory=None):
        self.store = store
        self.timeout_seconds = timeout_seconds
        self.grace_seconds = grace_seconds
        self.allow_model = allow_model
        self.command_factory = command_factory or self.command
        self.stopping = threading.Event()
        self.wakeup = threading.Event()
        self.has_lock = threading.Event()
        self.thread = threading.Thread(target=self.run, name="coding-agent-queue", daemon=True)

    def command(self, task):
        return [sys.executable, "-m", "coding_agent.task_runner", "--data-dir", str(self.store.root),
                "--task-id", task["task_id"]]

    def start(self):
        self.thread.start()

    def notify(self):
        self.wakeup.set()

    def stop(self):
        self.stopping.set()
        self.notify()
        self.thread.join(timeout=self.grace_seconds + 25)
        if self.thread.is_alive():
            raise RuntimeError("Queue worker did not stop within its shutdown budget")

    def run(self):
        fd = os.open(self.store.root / ".worker.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            while not self.stopping.is_set():
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.has_lock.set()
                    break
                except BlockingIOError:
                    self.stopping.wait(0.1)
            if not self.has_lock.is_set():
                return
            self.store.recover_interrupted()
            while not self.stopping.is_set():
                task = self.store.claim(allow_model=self.allow_model)
                if task is None:
                    self.wakeup.wait(0.1)
                    self.wakeup.clear()
                    continue
                self.execute(task, fd)
        except Exception:
            logger.exception("Queue dispatcher stopped unexpectedly")
        finally:
            self.has_lock.clear()
            # Do not explicitly LOCK_UN: a surviving job inherits this descriptor
            # and must retain the lease if the API process dies unexpectedly.
            os.close(fd)

    def terminate(self, process):
        try:
            os.killpg(process.pid, signal.SIGINT)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=self.grace_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)

    def execute(self, task: dict, lock_fd: int):
        task_id = task["task_id"]
        directory = self.store.directory(task_id)
        directory.mkdir(parents=True, exist_ok=True)
        process = None
        try:
            with (directory / "worker.log").open("ab") as output:
                process = subprocess.Popen(
                    self.command_factory(task), stdout=output, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=(lock_fd,),
                    env={**os.environ, "PYTHONUNBUFFERED": "1", "MSWEA_SILENT_STARTUP": "1",
                         "LITELLM_LOCAL_MODEL_COST_MAP": "True"},
                )
                deadline = time.monotonic() + self.timeout_seconds
                while process.poll() is None:
                    if self.stopping.is_set():
                        self.store.finish(task_id, "interrupted", error_code="service_stopped",
                                          error_message="服务停止，当前任务已中断；未自动重跑。")
                        self.terminate(process)
                        break
                    if time.monotonic() >= deadline:
                        self.store.finish(task_id, "failed", error_code="task_timeout",
                                          error_message="任务超过服务端执行时限，已停止。")
                        self.terminate(process)
                        break
                    self.stopping.wait(0.05)
            # A crash/exit without a committed result must not leave 'running' forever.
            self.store.finish(task_id, "failed", error_code="worker_exit",
                              error_message="执行进程退出但未保存完整结果，请查看本地 worker.log。")
        except Exception as exc:
            logger.exception("Task process failed")
            if process is not None and process.poll() is None:
                self.terminate(process)
            self.store.finish(task_id, "failed", error_code="worker_error",
                              error_message=f"后台执行异常（{type(exc).__name__}）。")
        finally:
            cleanup_task_containers(task_id)
