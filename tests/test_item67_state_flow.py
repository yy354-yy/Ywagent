"""Item67 独立状态流转契约测试（纯 fake session/状态模拟，不连真库/不写库）。

覆盖：退避期间取消收敛；旧 token fail 返回 False 不误标新 worker 的 RUNNING run；
瞬时失败 RETRYING→claim→resume→SUCCEEDED 流转；坏 PDF 异常逃逸与 final FAILED
两路径不重试且 job/run/version 收敛 FAILED。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.core.engines.task.engine import RETRYING, TaskEngine
from backend.core.modules.knowledge import pipeline as pipeline_mod
from backend.core.modules.knowledge.pipeline import sync_canceled_job_run
from backend.core.workers.tasks import document as doc_task


# ── a) 退避期间取消：job CANCELED，run (RUNNING|FAILED)→CANCELED，未完成 version→FAILED ──
class _CancelSession:
    def __init__(self, *, run_status: str, version_status: str):
        self.row = (1,)
        self.run = SimpleNamespace(
            run_id=1, doc_version_id=9, status=run_status, error_code=None,
            error_summary=None, finished_at=None, revision=3,
            updated_at=None, updated_by="worker",
        )
        self.version = SimpleNamespace(
            doc_version_id=9, status=version_status, error_summary=None,
            revision=2, updated_at=None, updated_by="worker",
        )
        self.objects = {1: self.run, 9: self.version}

    def execute(self, stmt, params=None):  # noqa: ANN001, ANN201
        return SimpleNamespace(first=lambda: self.row)

    def get(self, model, key, with_for_update=False):  # noqa: ANN001, ANN201
        return self.objects.get(int(key))


@pytest.mark.parametrize("run_status", ["RUNNING", "FAILED"])
def test_cancel_during_retry_backoff_converges_run_and_version(run_status):
    session = _CancelSession(run_status=run_status, version_status="UPLOADED")
    assert sync_canceled_job_run(session, 1, "用户取消") is True
    assert session.run.status == "CANCELED"
    assert session.run.error_code == "CANCELED"
    assert "用户取消" in (session.run.error_summary or "")
    assert session.run.finished_at is not None
    assert session.run.revision == 4
    assert session.version.status == "FAILED"
    assert "用户取消" in (session.version.error_summary or "")
    assert session.version.revision == 3


def test_cancel_never_overwrites_published_or_already_canceled_run():
    published = _CancelSession(run_status="RUNNING", version_status="PUBLISHED")
    assert sync_canceled_job_run(published, 1, "取消") is True
    assert published.run.status == "CANCELED"
    assert published.version.status == "PUBLISHED"
    assert published.version.revision == 2

    done = _CancelSession(run_status="CANCELED", version_status="FAILED")
    assert sync_canceled_job_run(done, 1, "取消") is False
    assert done.run.status == "CANCELED"
    assert done.version.status == "FAILED"


# ── 通用 fake worker 环境：monkeypatch transaction/current_session/worker 依赖 ──
class _Lease:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        return self

    def stop(self):
        pass


def _run_worker(monkeypatch, *, attempts_state: dict, process_fn,
                fail_return="RETRYING", retryable=False):
    """在纯内存中驱动一次 document_process 尝试，不访问数据库。"""
    from backend.shared.persistence import base as base_mod

    claimed = SimpleNamespace(
        payload_json={"doc_version_id": 9, "run_id": 1, "pipeline_id": 2},
        attempts=attempts_state.get("attempt", 1),
        execution_token=attempts_state.get("token", 1),
        cancel_requested=False,
    )
    calls: dict = {
        "fail": [], "transition": [], "resume": [], "mark_failed": [],
        "process": [], "claims": 0,
    }
    state = attempts_state

    def fake_claim(session, job_id, worker, task_type="document.process", lease_s=0):
        calls["claims"] += 1
        state["last_claim"] = {
            "job_id": job_id, "token": claimed.execution_token,
            "attempt": claimed.attempts,
        }
        return claimed

    method = {"GET": "GET"}

    class _FakeSession:
        pass

    def fake_transition(self, job_id, to_status, **kwargs):
        calls["transition"].append((to_status, kwargs))
        state["job"] = to_status
        return True

    def fake_fail(self, job_id, token, reason, retryable=True):
        calls["fail"].append({"token": token, "retryable": retryable,
                              "reason": reason})
        state["job"] = fail_return
        if fail_return == RETRYING:
            state["lease_cleared"] = True
        return fail_return

    def fake_resume(run_id, doc_version_id):
        # 与真实 resume_pipeline_run 同语义：仅 FAILED→RUNNING 才算有效恢复。
        if state.get("run") != "FAILED":
            return False
        calls["resume"].append((run_id, doc_version_id))
        state["run"] = "RUNNING"
        return True

    def fake_mark_failed(run_id, doc_version_id, code, summary, **kw):
        calls["mark_failed"].append({
            "run_id": run_id, "doc_version_id": doc_version_id,
            "code": code, "summary": summary})
        if state.get("run") == "RUNNING":
            state["run"] = "FAILED"

    def wrapped_process(*a, **kw):
        calls["process"].append((a, kw))
        return process_fn(state, calls)

    monkeypatch.setattr(doc_task, "_claim_specific", fake_claim)
    monkeypatch.setattr(doc_task, "_LeaseKeeper", _Lease)
    monkeypatch.setattr(doc_task, "_cancel_requested", lambda _jid: False)
    monkeypatch.setattr(TaskEngine, "transition", fake_transition)
    monkeypatch.setattr(TaskEngine, "fail", fake_fail)
    monkeypatch.setattr(base_mod, "transactional", lambda *a, **kw: (lambda f: f))
    monkeypatch.setattr(base_mod, "current_session", lambda: _FakeSession())
    monkeypatch.setattr(pipeline_mod, "process_document", wrapped_process)
    monkeypatch.setattr(pipeline_mod, "resume_pipeline_run", fake_resume)
    monkeypatch.setattr(pipeline_mod, "mark_pipeline_run_failed", fake_mark_failed)
    monkeypatch.setattr(
        pipeline_mod, "document_failure_non_retryable", lambda _vid: retryable)

    result = doc_task.document_process(101)
    return result, calls, state


# ── b) 旧 token _fail 返回 False：不得误标新 worker 已恢复 RUNNING 的 run ──
def test_old_token_fail_false_does_not_mark_new_worker_running_run(monkeypatch):
    state = {"attempt": 1, "token": 1, "job": "RUNNING", "run": "FAILED"}

    def raise_transient(_state, _calls):
        raise RuntimeError("worker exception")

    result, calls, state = _run_worker(
        monkeypatch, attempts_state=state, process_fn=raise_transient,
        fail_return=False, retryable=False)
    assert calls["fail"] and calls["fail"][0]["token"] == 1
    assert calls["mark_failed"] == [], (
        "旧 token 的 fail 已返回 False（job 已被取消/被新 worker 抢占），"
        "不得再把新 worker 已恢复 RUNNING 的 run 标成 FAILED")
    assert result in ("FAILED", "SKIPPED")


# ── c) 瞬时失败→RETRYING/run FAILED/退避不 resume→claim→resume→SUCCEEDED ──
def test_transient_retry_flow_backoff_then_claim_resume_success(monkeypatch):
    state = {
        "attempt": 1, "token": 1, "job": "RUNNING", "run": "RUNNING",
        "version": "PARSING", "lease_cleared": False,
    }

    def first_attempt(_state, _calls):
        _state["version"] = "FAILED"
        raise RuntimeError("transient gateway timeout")

    result1, calls1, state = _run_worker(
        monkeypatch, attempts_state=state, process_fn=first_attempt,
        fail_return=RETRYING, retryable=False)
    assert calls1["fail"][0]["retryable"] is True
    assert state["job"] == RETRYING
    assert state["run"] == "FAILED", "退避期间 run 应保持 FAILED，等待 claim 后 resume"
    assert state["lease_cleared"] is True
    assert calls1["resume"] == [], "退避期间不得提前 resume RUNNING"
    assert calls1["mark_failed"], "异常路径应把 RUNNING run 收敛 FAILED"
    assert result1 == "FAILED"

    # 下一次 claim 成功：进入本次尝试前先 resume FAILED→RUNNING，再执行并成功收尾
    state["attempt"] = 2
    state["token"] = 2
    state["job"] = "RUNNING"
    state["run"] = "FAILED"

    def second_attempt(_state, _calls):
        assert _state["run"] == "RUNNING", "resume 必须先于 process_document 执行"
        _state["version"] = "PUBLISHED"
        _state["run"] = "SUCCEEDED"
        return "PUBLISHED"

    result2, calls2, state = _run_worker(
        monkeypatch, attempts_state=state, process_fn=second_attempt,
        fail_return="SUCCEEDED", retryable=False)
    assert calls2["resume"] == [(1, 9)]
    assert state["job"] == "SUCCEEDED"
    assert state["version"] == "PUBLISHED"
    assert result2 == "SUCCEEDED"
    assert calls2["mark_failed"] == [], "成功尝试不得再标 run FAILED"


# ── d) 坏 PDF：异常逃逸路径与 final FAILED 路径均不重试且收敛 FAILED ──
@pytest.mark.parametrize("mode", ["exception", "final_failed"])
def test_bad_pdf_non_retryable_both_paths_fail_without_retry(monkeypatch, mode):
    state = {
        "attempt": 1, "token": 1, "job": "RUNNING", "run": "RUNNING",
        "version": "PARSING",
    }

    if mode == "exception":
        def bad_pdf(_state, _calls):
            _state["version"] = "FAILED"
            raise RuntimeError("KB-1001 bad pdf")
    else:
        def bad_pdf(_state, _calls):
            _state["version"] = "FAILED"
            return "FAILED"

    result, calls, state = _run_worker(
        monkeypatch, attempts_state=state, process_fn=bad_pdf,
        fail_return="FAILED", retryable=True)  # document_failure_non_retryable=True
    assert calls["fail"], "必须调用 fail"
    assert calls["fail"][0]["retryable"] is False, "坏 PDF 不得进入 RETRYING"
    assert state["job"] == "FAILED"
    assert state["run"] == "FAILED"
    assert state["version"] == "FAILED"
    assert calls["resume"] == []
    assert result == "FAILED"


def test_document_failure_non_retryable_is_scoped_to_parse_kb1001(monkeypatch):
    import backend.shared.persistence.base as base

    monkeypatch.setattr(base, "transactional", lambda *a, **kw: (lambda f: f))
    row = SimpleNamespace(
        status="FAILED", process_step="PARSE",
        error_summary="KB-1001: pdf parse failed")
    monkeypatch.setattr(base, "current_session",
                        lambda: SimpleNamespace(get=lambda *a, **kw: row))
    assert pipeline_mod.document_failure_non_retryable(9) is True

    row.status = "FAILED"; row.process_step = "CHUNK"
    assert pipeline_mod.document_failure_non_retryable(9) is False
    row.process_step = "PARSE"; row.status = "PUBLISHED"
    assert pipeline_mod.document_failure_non_retryable(9) is False
    row.status = "FAILED"; row.error_summary = "KN-1004: transient"
    assert pipeline_mod.document_failure_non_retryable(9) is False
