"""TaskService 任务删除/恢复审计单测（无数据库，验证 lint-imports 最小修复后的编排）。"""
from __future__ import annotations

from backend.core.modules.task import service as task_service


class _FakeEngine:
    def __init__(self, jobs: dict[int, dict]):
        self.jobs = jobs
        self.session = object()
        self.calls: list[tuple] = []

    def get_job(self, job_id: int) -> dict:
        return self.jobs[job_id]

    def delete_job(self, job_id: int, operator: str) -> dict:
        self.calls.append(("delete_job", job_id, operator))
        return {"job_id": job_id, "deleted": True, "deleted_by": operator}

    def restore_job(self, job_id: int, operator: str) -> dict:
        self.calls.append(("restore_job", job_id, operator))
        return {"job_id": job_id, "restored": True, "restored_by": operator}

    def delete_jobs(self, job_ids: list[int], operator: str) -> dict:
        self.calls.append(("delete_jobs", list(job_ids), operator))
        deleted = [jid for jid in job_ids if jid in self.jobs]
        rejected = [{"job_id": jid, "status": None, "reason": "x"}
                    for jid in job_ids if jid not in self.jobs]
        return {"deleted": deleted, "rejected": rejected,
                "deleted_count": len(deleted), "deleted_by": operator}


def _setup(monkeypatch, jobs: dict[int, dict]):
    engine = _FakeEngine(jobs)
    calls: list[tuple] = []

    def _record(session, **kwargs):
        calls.append((session, kwargs))

    monkeypatch.setattr(task_service, "TaskEngine", lambda: engine)
    monkeypatch.setattr(task_service, "record", _record)
    return task_service.TaskService(), engine, calls


_JOB = {"job_id": 7, "public_id": "JOBPUB", "type": "unit.test", "status": "FAILED",
        "business_key": "bk", "queue": "q.task"}


def test_delete_job_records_same_transaction_audit(monkeypatch):
    svc, engine, calls = _setup(monkeypatch, {7: _JOB})
    result = task_service.TaskService.delete_job.__wrapped__(svc, 7, "op1")
    assert result == {"job_id": 7, "deleted": True, "deleted_by": "op1"}
    assert engine.calls == [("delete_job", 7, "op1")]
    assert len(calls) == 1
    session, kwargs = calls[0]
    assert session is engine.session
    assert kwargs["event_code"] == "job_deleted"
    assert kwargs["subject_type"] == "USER"
    assert kwargs["subject_id"] == "op1"
    assert kwargs["object_type"] == "job"
    assert kwargs["object_id"] == "7"
    assert kwargs["created_by"] == "op1"
    assert kwargs["detail"] == {
        "public_id": "JOBPUB", "type": "unit.test", "status": "FAILED",
        "business_key": "bk", "queue": "q.task",
    }


def test_restore_job_records_audit(monkeypatch):
    svc, engine, calls = _setup(monkeypatch, {7: _JOB})
    result = task_service.TaskService.restore_job.__wrapped__(svc, 7, "op2")
    assert result == {"job_id": 7, "restored": True, "restored_by": "op2"}
    assert len(calls) == 1
    assert calls[0][1]["event_code"] == "job_restored"
    assert calls[0][1]["subject_id"] == "op2"


def test_delete_jobs_records_only_deleted(monkeypatch):
    svc, engine, calls = _setup(monkeypatch, {7: _JOB, 8: {**_JOB, "job_id": 8}})
    result = task_service.TaskService.delete_jobs.__wrapped__(svc, [7, 9, 8], "op3")
    assert result["deleted"] == [7, 8]
    assert [c[1]["object_id"] for c in calls] == ["7", "8"]
    assert all(c[1]["event_code"] == "job_deleted" for c in calls)
    assert engine.calls == [("delete_jobs", [7, 9, 8], "op3")]
