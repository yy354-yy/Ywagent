"""Item67：损坏 PDF 确定性失败不重试 + RETRYING 释放租约 + 退避 run 状态一致性。"""

from __future__ import annotations

from types import SimpleNamespace

from backend.core.engines.task.engine import FAILED, RETRYING, TaskEngine
from backend.core.modules.knowledge import pipeline as pipeline_mod
from backend.shared.common.timeutil import utcnow


class _Result:
    rowcount = 1


class _CaptureSession:
    def __init__(self) -> None:
        self.statements: list[tuple[object, object]] = []

    def execute(self, stmt, params=None):  # noqa: ANN001, ANN201
        self.statements.append((stmt, params))
        return _Result()

    def rollback(self) -> None:
        return None


def test_transition_to_retrying_clears_lease_and_heartbeat_keeps_next_retry(monkeypatch):
    session = _CaptureSession()
    engine = TaskEngine(session)
    job = {
        "job_id": 1, "status": "RUNNING", "revision": 3, "attempts": 1,
        "max_attempts": 8, "lease_owner": "worker-1",
        "lease_until": utcnow().replace(year=2099),
        "heartbeat_at": utcnow().replace(year=2099),
        "next_retry_at": None, "execution_token": 7,
    }
    monkeypatch.setattr(engine, "_load_job", lambda _jid: dict(job))
    monkeypatch.setattr(engine, "_close_attempt", lambda *a, **kw: None)
    assert engine.transition(
        1, RETRYING,
        params={"execution_token": 7, "error_summary": "transient"}) is True
    update_stmt = session.statements[0][0]
    values = dict(getattr(update_stmt, "_values", {}))
    assert values is not None
    assert values.get("lease_owner") is None
    assert values.get("lease_until") is None
    assert values.get("heartbeat_at") is None
    # 保留 next_retry_at：transition 不改写该列；fail() 随后只设置退避时间。
    assert "next_retry_at" not in values


def test_fail_retryable_sets_retrying_backoff_and_keeps_lease_cleanup(monkeypatch):
    session = _CaptureSession()
    engine = TaskEngine(session)
    monkeypatch.setattr(engine, "_load_job", lambda _jid: {
        "job_id": 2, "status": "RUNNING", "revision": 1, "attempts": 1,
        "max_attempts": 8, "execution_token": 9,
    })
    calls: list[tuple[int, str]] = []

    def fake_transition(job_id, to_status, **kwargs):  # noqa: ANN001, ANN201
        calls.append((job_id, to_status))
        return True

    monkeypatch.setattr(engine, "transition", fake_transition)
    assert engine.fail(2, 9, "transient", retryable=True) == RETRYING
    assert calls == [(2, RETRYING)]
    text_sql = " ".join(str(stmt) for stmt, _ in session.statements)
    assert "next_retry_at" in text_sql
    assert "lease_owner" not in text_sql
    # 不可重试 → 直接终态 FAILED，不进 RETRYING 退避
    calls.clear()
    monkeypatch.setattr(engine, "_load_job", lambda _jid: {
        "job_id": 3, "status": "RUNNING", "revision": 1, "attempts": 1,
        "max_attempts": 8, "execution_token": 10,
    })
    assert engine.fail(3, 10, "KB-1001 bad pdf", retryable=False) == FAILED
    assert calls == [(3, FAILED)]


def test_document_failure_non_retryable_only_for_parse_content_error(monkeypatch):
    import backend.shared.persistence.base as base

    def fake_transactional(*args, **kwargs):  # noqa: ANN002, ANN003
        def deco(fn):
            return fn

        return deco

    monkeypatch.setattr(base, "transactional", fake_transactional)
    row = SimpleNamespace(
        status="FAILED", process_step="PARSE",
        error_summary="KB-1001: pdf content parse failed")
    monkeypatch.setattr(
        base, "current_session",
        lambda: SimpleNamespace(get=lambda *_a, **_kw: row))
    assert pipeline_mod.document_failure_non_retryable(10) is True

    row.process_step = "CHUNK"
    assert pipeline_mod.document_failure_non_retryable(10) is False
    row.process_step = "PARSE"
    row.status = "PUBLISHED"
    assert pipeline_mod.document_failure_non_retryable(10) is False
    row.status = "FAILED"
    row.error_summary = "KN-1004: vector timeout"
    assert pipeline_mod.document_failure_non_retryable(10) is False


def test_worker_retryable_helper_direct_failure_for_bad_pdf(monkeypatch):
    from backend.core.workers.tasks import document as doc_task

    monkeypatch.setattr(
        pipeline_mod, "document_failure_non_retryable", lambda _vid: True)
    assert doc_task._document_failure_retryable(10) is False
    monkeypatch.setattr(
        pipeline_mod, "document_failure_non_retryable", lambda _vid: False)
    assert doc_task._document_failure_retryable(10) is True


def test_worker_source_keeps_run_failed_during_backoff_and_resumes_on_claim():
    import pathlib

    src = pathlib.Path(
        "backend/core/workers/tasks/document.py").read_text(encoding="utf-8")
    assert 'if job_status == "RETRYING":' not in src
    claim_resume = src.index("resume_pipeline_run(run_id, doc_version_id)")
    process_call = src.index("final = process_document(")
    assert claim_resume < process_call
    assert "mark_pipeline_run_failed(" in src
    assert "retryable = _document_failure_retryable(doc_version_id)" in src
