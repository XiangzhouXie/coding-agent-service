"""Local FastAPI entry point for registered repair tasks and persisted results."""

import asyncio
import json
import math
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from coding_agent.baseline import ROOT
from coding_agent.task_registry import case_catalog, registered_case
from coding_agent.task_store import TERMINAL_STATUSES, QueueFull, TaskStore
from coding_agent.task_worker import QueueWorker


@dataclass(frozen=True)
class ServerSettings:
    data_dir: Path = field(default_factory=lambda: ROOT / "runs/service")
    image: str = "coding-agent-python:3.11.14"
    allow_model: bool = False
    queue_limit: int = 32
    task_timeout_seconds: float = 1800
    shutdown_grace_seconds: float = 15


class CreateTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str = Field(default="synthetic-query-parser", min_length=1, max_length=128)
    mode: Literal["smoke", "model"] = Field(
        default="smoke", description="smoke 为固定动作演示，不调用模型；model 需服务端显式开启。",
    )


class TaskEvent(BaseModel):
    stage: str
    event: str
    attempt: int
    created_at: str


class TaskView(BaseModel):
    task_id: str
    case_id: str
    mode: Literal["smoke", "model"]
    status: Literal["queued", "running", "succeeded", "review_pending", "failed", "interrupted"]
    stage: str
    attempt: int
    created_at: str
    updated_at: str
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    events: list[TaskEvent] = Field(default_factory=list)


class TaskResult(BaseModel):
    task_id: str
    case_id: str
    mode: Literal["smoke", "model"]
    status: str
    accepted: bool = False
    summary: dict = Field(default_factory=dict)
    patch: str = ""
    tests: dict | None = None
    verification: dict | None = None
    usage: dict | None = None
    error_code: str | None = None
    error_message: str | None = None


def get_store(request: Request) -> TaskStore:
    return request.app.state.task_store


StoreDependency = Annotated[TaskStore, Depends(get_store)]


def find_task(store: TaskStore, task_id: str) -> dict:
    task = store.get(task_id)
    if task is None:
        raise HTTPException(404, detail={"code": "task_not_found", "message": "任务不存在。"})
    return task


def create_app(settings: ServerSettings | None = None, *, worker_factory=QueueWorker) -> FastAPI:
    settings = settings or ServerSettings()
    if (settings.queue_limit < 1 or not math.isfinite(settings.task_timeout_seconds)
            or settings.task_timeout_seconds <= 0 or settings.shutdown_grace_seconds < 0
            or not math.isfinite(settings.shutdown_grace_seconds)):
        raise ValueError("Queue limit and task timeout must be positive")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = TaskStore(settings.data_dir)
        worker = worker_factory(store, timeout_seconds=settings.task_timeout_seconds,
                                grace_seconds=settings.shutdown_grace_seconds,
                                allow_model=settings.allow_model)
        app.state.task_store, app.state.queue_worker = store, worker
        worker.start()
        try:
            yield
        finally:
            await asyncio.to_thread(worker.stop)

    app = FastAPI(title="Coding Agent 任务服务", version="0.1.0", lifespan=lifespan,
                  description="提交已登记案例，后台执行修复并查询结果。默认 smoke 模式不调用模型。")

    @app.get("/health", tags=["service"])
    def health(request: Request):
        return {"status": "ok", "worker_active": request.app.state.queue_worker.has_lock.is_set(),
                "model_execution_enabled": settings.allow_model}

    @app.get("/cases", tags=["cases"])
    def cases():
        return case_catalog(settings.allow_model)

    @app.post("/tasks", response_model=TaskView, status_code=202, tags=["tasks"])
    def create_task(payload: CreateTask, request: Request, response: Response,
                    store: StoreDependency):
        try:
            registered_case(payload.case_id)
        except KeyError:
            raise HTTPException(404, detail={"code": "case_not_found", "message": "案例未登记。"}) from None
        if payload.mode == "model" and not settings.allow_model:
            raise HTTPException(403, detail={"code": "model_disabled", "message": "服务未启用模型执行。"})
        if payload.mode == "smoke" and payload.case_id != "synthetic-query-parser":
            raise HTTPException(400, detail={"code": "unsupported_mode", "message": "该案例不支持固定动作演示。"})
        try:
            task = store.create(payload.case_id, payload.mode, settings.image, limit=settings.queue_limit)
        except QueueFull as exc:
            raise HTTPException(429, detail={"code": "queue_full", "message": str(exc)},
                                headers={"Retry-After": "1"}) from None
        request.app.state.queue_worker.notify()
        response.headers["Location"] = f"/tasks/{task['task_id']}"
        return TaskView(**task, events=store.events(task["task_id"]))

    @app.get("/tasks/{task_id}", response_model=TaskView, tags=["tasks"])
    def task_status(task_id: str, store: StoreDependency):
        return TaskView(**find_task(store, task_id), events=store.events(task_id))

    @app.get("/tasks/{task_id}/result", response_model=TaskResult, tags=["tasks"])
    def task_result(task_id: str, store: StoreDependency):
        task = find_task(store, task_id)
        if task["status"] not in TERMINAL_STATUSES:
            raise HTTPException(409, detail={"code": "task_not_finished", "status": task["status"],
                                            "message": "任务尚未结束，请查询任务状态。"})
        result = json.loads(task["result_json"]) if task["result_json"] else {}
        return TaskResult(task_id=task_id, case_id=task["case_id"], mode=task["mode"],
                          status=task["status"], error_code=task["error_code"],
                          error_message=task["error_message"], **result)

    return app
