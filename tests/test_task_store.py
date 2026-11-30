"""SQLite transitions are atomic and final outcomes cannot be overwritten."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from coding_agent.task_store import QueueFull, TaskStore


def test_concurrent_submissions_respect_queue_limit(tmp_path):
    store = TaskStore(tmp_path)

    def submit(_):
        try:
            return store.create("case", "smoke", "image", limit=3)["task_id"]
        except QueueFull:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(submit, range(8)))
    assert len([i for i in ids if i]) == len({i for i in ids if i}) == 3


def test_claim_serializes_jobs_and_completed_result_cannot_be_reclassified(tmp_path):
    store = TaskStore(tmp_path)
    first = store.create("case", "smoke", "image")
    second = store.create("case", "smoke", "image")
    assert store.claim()["task_id"] == first["task_id"]
    assert store.claim() is None
    store.finish(first["task_id"], "succeeded", result={"accepted": True})
    store.finish(first["task_id"], "failed", error_code="late_crash")
    assert store.get(first["task_id"])["status"] == "succeeded"
    assert store.claim()["task_id"] == second["task_id"]


def test_restart_marks_only_running_interrupted_and_keeps_queued_work(tmp_path):
    store = TaskStore(tmp_path)
    first = store.create("case", "model", "image")
    second = store.create("case", "smoke", "image")
    store.claim()
    restarted = TaskStore(tmp_path)
    restarted.recover_interrupted()
    assert restarted.get(first["task_id"])["status"] == "interrupted"
    assert restarted.get(second["task_id"])["status"] == "queued"
    with pytest.raises(ValueError):
        restarted.directory("../../outside")
