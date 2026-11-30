"""HTTP contract, persistence, input boundaries and disabled paid execution."""

import threading

import pytest
from fastapi.testclient import TestClient

from coding_agent.api import ServerSettings, create_app


class IdleWorker:
    def __init__(self, store, **kwargs):
        self.has_lock = threading.Event()

    def start(self):
        pass

    def stop(self):
        pass

    def notify(self):
        pass


def app_for(tmp_path, **settings):
    return create_app(ServerSettings(data_dir=tmp_path, **settings), worker_factory=IdleWorker)


def test_submit_returns_202_and_result_is_not_ready(tmp_path):
    with TestClient(app_for(tmp_path)) as client:
        response = client.post("/tasks", json={})
        assert response.status_code == 202
        task = response.json()
        assert task["mode"] == "smoke" and task["status"] == "queued"
        assert response.headers["location"] == f"/tasks/{task['task_id']}"
        assert "result_json" not in task and "image" not in task
        assert client.get(response.headers["location"]).json()["task_id"] == task["task_id"]
        assert client.get(f"/tasks/{task['task_id']}/result").status_code == 409
        assert client.get("/health").json()["model_execution_enabled"] is False


@pytest.mark.parametrize(("payload", "status"), [
    ({"case_id": "../../etc/passwd"}, 404), ({"mode": "model"}, 403),
    ({"mode": "unknown"}, 422), ({"source_dir": "/tmp/anything"}, 422),
    ({"case_id": "boltons-lru-348", "mode": "smoke"}, 400),
])
def test_unregistered_paths_and_unenabled_modes_cannot_create_jobs(tmp_path, payload, status):
    with TestClient(app_for(tmp_path)) as client:
        assert client.post("/tasks", json=payload).status_code == status
        assert client.app.state.task_store.claim() is None


def test_queue_full_and_unknown_tasks(tmp_path):
    with TestClient(app_for(tmp_path, queue_limit=1)) as client:
        assert client.post("/tasks", json={}).status_code == 202
        full = client.post("/tasks", json={})
        assert full.status_code == 429 and full.headers["retry-after"] == "1"
        assert client.get("/tasks/no-such-id").status_code == 404
        assert client.get("/tasks/no-such-id/result").status_code == 404
        catalog = client.get("/cases").json()
        assert catalog[0]["available_modes"] == ["smoke"]
        assert "source_dir" not in catalog[0]


@pytest.mark.parametrize("status", ["succeeded", "review_pending", "failed", "interrupted"])
def test_results_and_stage_events_survive_new_app_instance(tmp_path, status):
    with TestClient(app_for(tmp_path)) as client:
        task = client.post("/tasks", json={}).json()
        store = client.app.state.task_store
        store.claim()
        store.progress(task["task_id"], "verify", "started", 2)
        store.finish(task["task_id"], status, result={"accepted": status == "succeeded",
                     "patch": "--- a/querykit.py\n+++ b/querykit.py\n", "summary": {"attempts": 2}})
    with TestClient(app_for(tmp_path)) as client:
        view = client.get(f"/tasks/{task['task_id']}").json()
        result = client.get(f"/tasks/{task['task_id']}/result").json()
        assert view["status"] == result["status"] == status
        assert view["attempt"] == 2 and any(e["stage"] == "verify" for e in view["events"])
        assert result["accepted"] is (status == "succeeded") and result["patch"].startswith("---")


def test_interrupted_task_without_complete_artifacts_is_queryable(tmp_path):
    with TestClient(app_for(tmp_path)) as client:
        task = client.post("/tasks", json={}).json()
        store = client.app.state.task_store
        store.claim()
        store.recover_interrupted()
        result = client.get(f"/tasks/{task['task_id']}/result").json()
        assert result["status"] == "interrupted" and result["accepted"] is False
        assert result["error_code"] == "worker_lost" and result["patch"] == ""


def test_real_model_mode_requires_server_setting_but_still_only_registered_cases(tmp_path):
    with TestClient(app_for(tmp_path, allow_model=True)) as client:
        response = client.post("/tasks", json={"case_id": "boltons-lru-348", "mode": "model"})
        assert response.status_code == 202  # Idle worker: no model or executor is invoked.
        assert response.json()["mode"] == "model"


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_invalid_task_deadlines_rejected(tmp_path, timeout):
    with pytest.raises(ValueError):
        app_for(tmp_path, task_timeout_seconds=timeout)
