"""Exercise real subprocess timeouts, queue serialization and inherited process leases."""

import fcntl
import os
import subprocess
import sys
import time

import pytest

from coding_agent import task_worker
from coding_agent.task_store import TaskStore
from coding_agent.task_worker import QueueWorker

REAL_CLEANUP = task_worker.cleanup_task_containers


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Background operation did not finish")


@pytest.fixture(autouse=True)
def no_docker_cleanup_in_process_unit_tests(monkeypatch):
    monkeypatch.setattr(task_worker, "cleanup_task_containers", lambda task_id: None)


def success_command(store, delay=0.05):
    def command(task):
        code = (
            "import time; from pathlib import Path; from coding_agent.task_store import TaskStore; "
            f"time.sleep({delay!r}); "
            f"TaskStore(Path({str(store.root)!r})).finish({task['task_id']!r}, 'succeeded', "
            "result={'accepted': True})"
        )
        return [sys.executable, "-c", code]
    return command


def test_jobs_execute_in_child_processes_and_drain_persisted_queue(tmp_path):
    store = TaskStore(tmp_path)
    tasks = [store.create("case", "smoke", "image") for _ in range(3)]
    worker = QueueWorker(store, timeout_seconds=5, grace_seconds=0.2,
                         command_factory=success_command(store))
    worker.start()
    try:
        eventually(lambda: all(store.get(t["task_id"])["status"] == "succeeded" for t in tasks))
        assert all((store.directory(t["task_id"]) / "worker.log").exists() for t in tasks)
    finally:
        worker.stop()


def test_task_timeout_is_terminal_and_does_not_retry(tmp_path):
    store = TaskStore(tmp_path)
    task = store.create("case", "smoke", "image")
    worker = QueueWorker(store, timeout_seconds=0.2, grace_seconds=0.2,
                         command_factory=lambda task: [sys.executable, "-c", "import time; time.sleep(5)"])
    worker.start()
    try:
        eventually(lambda: store.get(task["task_id"])["status"] == "failed")
        assert store.get(task["task_id"])["error_code"] == "task_timeout"
        assert store.claim() is None
    finally:
        worker.stop()


def test_unexpected_child_exit_is_failed_instead_of_running_forever(tmp_path):
    store = TaskStore(tmp_path)
    task = store.create("case", "smoke", "image")
    worker = QueueWorker(store, grace_seconds=0.2,
                         command_factory=lambda task: [sys.executable, "-c", "raise SystemExit(17)"])
    worker.start()
    try:
        eventually(lambda: store.get(task["task_id"])["status"] == "failed")
        assert store.get(task["task_id"])["error_code"] == "worker_exit"
    finally:
        worker.stop()


def test_shutdown_interrupts_running_but_preserves_queued_job(tmp_path):
    store = TaskStore(tmp_path)
    active = store.create("case", "smoke", "image")
    queued = store.create("case", "smoke", "image")
    worker = QueueWorker(store, grace_seconds=0.2,
                         command_factory=lambda task: [sys.executable, "-c", "import time; time.sleep(5)"])
    worker.start()
    eventually(lambda: store.get(active["task_id"])["status"] == "running")
    worker.stop()
    assert store.get(active["task_id"])["status"] == "interrupted"
    assert store.get(queued["task_id"])["status"] == "queued"
    assert not worker.thread.is_alive()


def test_live_child_keeps_lease_after_parent_descriptor_closes(tmp_path):
    store = TaskStore(tmp_path)
    old = store.create("case", "model", "image")
    store.claim()
    fd = os.open(store.root / ".worker.lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"], pass_fds=(fd,))
    os.close(fd)  # Models the API disappearing while its job is still alive.
    worker = QueueWorker(store, grace_seconds=0.2)
    worker.start()
    try:
        time.sleep(0.1)
        assert not worker.has_lock.is_set()
        assert store.get(old["task_id"])["status"] == "running"
        child.wait(timeout=3)
        eventually(lambda: store.get(old["task_id"])["status"] == "interrupted")
        assert worker.has_lock.is_set()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
        worker.stop()


def test_cleanup_filter_can_only_target_one_valid_task(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "owned-container\n" if command[1] == "ps" else "", "")

    helper = REAL_CLEANUP
    monkeypatch.setattr(task_worker.subprocess, "run", run)
    task_id = "tsk_" + "a" * 32
    helper(task_id)
    assert calls[0][-1] == f"label=coding-agent.task-id={task_id}"
    assert calls[1] == ["docker", "rm", "-f", "owned-container"]
    with pytest.raises(ValueError):
        helper("")


def test_disabled_model_queue_waits_while_smoke_jobs_can_still_run(tmp_path):
    store = TaskStore(tmp_path)
    model = store.create("case", "model", "image")
    smoke = store.create("case", "smoke", "image")
    disabled = QueueWorker(store, grace_seconds=0.2, command_factory=success_command(store))
    disabled.start()
    try:
        eventually(lambda: store.get(smoke["task_id"])["status"] == "succeeded")
        assert store.get(model["task_id"])["status"] == "queued"
    finally:
        disabled.stop()
    enabled = QueueWorker(store, grace_seconds=0.2, allow_model=True,
                          command_factory=success_command(store))
    enabled.start()
    try:
        eventually(lambda: store.get(model["task_id"])["status"] == "succeeded")
    finally:
        enabled.stop()
