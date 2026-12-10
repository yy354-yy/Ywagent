"""M0-TK-06 任务中心 REST 端点集成测试（连真金仓；前缀 TESTTKAPI，用例后清理）。

覆盖：列表分页、详情、retry 仅终态 FAILED、cancel 置位、
job/outbox reconcile 并发唯一（第二次 409 COMMON-1409）、权限拒绝。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.router import api_v1_router
from backend.core.engines.task.models import Job
from backend.core.engines.task.outbox import OutboxEngine
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.security.deps import AuthContext

ALL_CODES = frozenset({
    "job:read", "job:retry", "job:cancel", "job:reconcile", "job:delete",
    "outbox:read", "outbox:reconcile",
})


@pytest.fixture
def db(sessionmaker_):
    """每用例一个受管 session：teardown 先回滚再关闭，杜绝锁遗留。"""
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


@pytest.fixture
def client(db, sessionmaker_, monkeypatch):
    """端点 TestClient：注入测试身份（TESTTKAPI-op1，全权限码）。"""
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990001, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990001, username="TESTTKAPI-op1",
            permission_codes=ALL_CODES,
        ),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


HDR = {"Authorization": "Bearer test-token"}


def _k() -> str:
    return f"TESTTKAPI{uuid.uuid4().hex[:12]}"


def _make_job(s, *, status="PENDING", queue=None, **extra) -> int:
    job = Job(
        public_id="TESTTK" + new_public_id()[6:],
        type="tkapi.test",
        status=status,
        idempotency_key=_k(),
        queue=queue or _k(),
        **extra,
    )
    s.add(job)
    s.commit()
    return job.job_id


def _get(s, job_id: int) -> dict:
    return dict(s.execute(
        text("SELECT * FROM job WHERE job_id = :jid"), {"jid": job_id}
    ).mappings().first())


# ---------------------------------------------------------------------------
# 列表分页 + 详情
# ---------------------------------------------------------------------------

def test_list_jobs_filter_and_pagination(db, client):
    queue = _k()
    ids = [_make_job(db, queue=queue) for _ in range(3)]
    r = client.get(f"/api/v1/jobs?queue={queue}&page=1&page_size=2", headers=HDR)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3 and body["page"] == 1 and body["page_size"] == 2
    assert len(body["data"]) == 2
    r2 = client.get(f"/api/v1/jobs?queue={queue}&page=2&page_size=2", headers=HDR)
    assert len(r2.json()["data"]) == 1
    r3 = client.get(f"/api/v1/jobs?queue={queue}&status=FAILED", headers=HDR)
    assert r3.json()["total"] == 0
    assert all(i in ids for i in
               [b["job_id"] for b in body["data"] + r2.json()["data"]])


def test_get_job_detail(db, client):
    jid = _make_job(db, status="RUNNING", attempts=2)
    r = client.get(f"/api/v1/jobs/{jid}", headers=HDR)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["job_id"] == jid and data["status"] == "RUNNING"
    assert data["revision"] >= 1 and "attempts" in data
    r404 = client.get("/api/v1/jobs/999999999", headers=HDR)
    assert r404.status_code == 404 and r404.json()["code"] == "COMMON-0404"


# ---------------------------------------------------------------------------
# retry：仅终态 FAILED
# ---------------------------------------------------------------------------

def test_retry_only_from_failed(db, client, sessionmaker_):
    jid = _make_job(db, status="FAILED", error_summary="boom")
    r = client.post(f"/api/v1/jobs/{jid}/retry", headers=HDR)
    assert r.status_code == 202
    new_id = r.json()["data"]["job_id"]
    assert new_id != jid
    assert _get(db, new_id)["status"] == "PENDING"

    # 非终态 RUNNING → 409 JOB-1411
    j_run = _make_job(db, status="RUNNING", execution_token=1)
    r2 = client.post(f"/api/v1/jobs/{j_run}/retry", headers=HDR)
    assert r2.status_code == 409 and r2.json()["code"] == "JOB-1411"

    # UNKNOWN → 409 JOB-1409（须先对账）
    j_unk = _make_job(db, status="UNKNOWN")
    r3 = client.post(f"/api/v1/jobs/{j_unk}/retry", headers=HDR)
    assert r3.status_code == 409 and r3.json()["code"] == "JOB-1409"


# ---------------------------------------------------------------------------
# cancel：PENDING/RETRYING 直接取消；RUNNING 置位
# ---------------------------------------------------------------------------

def test_cancel_states(db, client):
    j_pend = _make_job(db, status="PENDING")
    r = client.post(f"/api/v1/jobs/{j_pend}/cancel", json={"reason": "TESTTKAPI-cancel"},
                    headers=HDR)
    assert r.status_code == 202 and r.json()["data"]["status"] == "CANCELED"
    assert _get(db, j_pend)["status"] == "CANCELED"

    j_run = _make_job(db, status="RUNNING", execution_token=1)
    r2 = client.post(f"/api/v1/jobs/{j_run}/cancel", headers=HDR)
    assert r2.status_code == 202 and r2.json()["data"]["status"] == "RUNNING"
    row = _get(db, j_run)
    assert row["cancel_requested"] is True and row["status"] == "RUNNING"

    # 已终态 → 409 JOB-1411
    j_done = _make_job(db, status="SUCCEEDED")
    r3 = client.post(f"/api/v1/jobs/{j_done}/cancel", headers=HDR)
    assert r3.status_code == 409 and r3.json()["code"] == "JOB-1411"


# ---------------------------------------------------------------------------
# reconcile：并发唯一裁决（同一 expected_revision 第二次 → 409 COMMON-1409）
# ---------------------------------------------------------------------------

def test_job_reconcile_concurrent_unique(db, client):
    jid = _make_job(db, status="UNKNOWN")
    rev = _get(db, jid)["revision"]
    payload = {"conclusion": "CONFIRMED", "basis": "TESTTKAPI 对端已受理",
               "external_ref": "EXT-TESTTKAPI-1", "expected_revision": rev}
    r = client.post(f"/api/v1/jobs/{jid}/reconcile", json=payload, headers=HDR)
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "SUCCEEDED"
    assert r.json()["data"]["reconciled_by"] == "TESTTKAPI-op1"
    row = _get(db, jid)
    assert row["reconciliation_result"] == "CONFIRMED"
    assert row["reconciled_by"] == "TESTTKAPI-op1"

    # 第二值班员持同一 expected_revision 后到 → 唯一约束裁决 409 COMMON-1409
    r2 = client.post(f"/api/v1/jobs/{jid}/reconcile", json=payload, headers=HDR)
    assert r2.status_code == 409 and r2.json()["code"] == "COMMON-1409"
    cnt = db.execute(
        text("SELECT count(*) FROM reconciliation_record WHERE target_type='JOB' "
             "AND target_id=:jid"), {"jid": jid},
    ).scalar()
    assert cnt == 1


def test_job_reconcile_abandoned_and_stale_revision(db, client):
    jid = _make_job(db, status="UNKNOWN")
    rev = _get(db, jid)["revision"]
    r = client.post(f"/api/v1/jobs/{jid}/reconcile",
                    json={"conclusion": "ABANDONED", "basis": "TESTTKAPI 放弃",
                          "expected_revision": rev}, headers=HDR)
    assert r.status_code == 200 and r.json()["data"]["status"] == "FAILED"

    # 陈旧 revision（CAS 不匹配）→ 409
    jid2 = _make_job(db, status="UNKNOWN")
    r2 = client.post(f"/api/v1/jobs/{jid2}/reconcile",
                     json={"conclusion": "CONFIRMED", "basis": "x",
                           "expected_revision": 99999}, headers=HDR)
    assert r2.status_code == 409

    # 非法结论 RETRY（job 对账不走重试）→ 409
    jid3 = _make_job(db, status="UNKNOWN")
    r3 = client.post(f"/api/v1/jobs/{jid3}/reconcile",
                     json={"conclusion": "RETRY", "basis": "x",
                           "expected_revision": _get(db, jid3)["revision"]}, headers=HDR)
    assert r3.status_code == 409


def test_outbox_reconcile_retry_and_conflict(db, client):
    eng = OutboxEngine(db)
    oid = eng.enqueue("TICKET", _k(), "TESTTKAPI-target", {"v": 1})
    db.commit()
    db.execute(text("UPDATE outbox SET status='NEED_RECONCILIATION' WHERE outbox_id=:o"),
               {"o": oid})
    db.commit()
    rev = db.execute(text("SELECT revision FROM outbox WHERE outbox_id=:o"),
                     {"o": oid}).scalar()
    payload = {"conclusion": "RETRY", "basis": "TESTTKAPI 对端未受理",
               "expected_revision": rev}
    r = client.post(f"/api/v1/outbox/{oid}/reconcile", json=payload, headers=HDR)
    assert r.status_code == 200 and r.json()["data"]["status"] == "PENDING"
    assert db.execute(text("SELECT status FROM outbox WHERE outbox_id=:o"),
                      {"o": oid}).scalar() == "PENDING"

    # 同 expected_revision 第二次 → 409 COMMON-1409
    r2 = client.post(f"/api/v1/outbox/{oid}/reconcile", json=payload, headers=HDR)
    assert r2.status_code == 409 and r2.json()["code"] == "COMMON-1409"


# ---------------------------------------------------------------------------
# 权限：require_permission 生效
# ---------------------------------------------------------------------------

def test_permission_denied(db, sessionmaker_, monkeypatch):
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990002, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990002, username="TESTTKAPI-op2",
            permission_codes=frozenset({"job:read"}),  # 无 reconcile/retry 权限
        ),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    c = TestClient(app)
    jid = _make_job(db, status="UNKNOWN")
    r = c.post(f"/api/v1/jobs/{jid}/reconcile",
               json={"conclusion": "CONFIRMED", "basis": "x", "expected_revision": 1},
               headers=HDR)
    assert r.status_code == 403 and r.json()["code"] == "AUTH-1403"
    assert r.json()["details"]["required"] == "job:reconcile"

    r2 = c.post(f"/api/v1/jobs/{jid}/retry", headers=HDR)
    assert r2.status_code == 403 and r2.json()["details"]["required"] == "job:retry"

    # 有 job:read → 列表放行
    r3 = c.get("/api/v1/jobs?page=1&page_size=1", headers=HDR)
    assert r3.status_code == 200
