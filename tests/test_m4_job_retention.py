"""M4-63 任务中心可追溯：job 软删除 / 恢复 / 审计 / 列表过滤。

背景（用户报障）：任务中心里的历史任务会「莫名其妙消失」。排查确认启动链路、
beat 扫描与测试清理都不删 job，唯一删除入口是任务中心删除接口，且此前为物理删除、
无审计。本用例锁定修复后的语义：

- 删除只写 deleted_at/deleted_by，不物理删；
- 默认列表过滤已删除，deleted=true 只看已删除；
- 删除/恢复都写 audit_log（job_deleted / job_restored）；
- RUNNING/UNKNOWN 仍不可删（JOB-1411）。

数据前缀 TESTTK（conftest 已按 public_id LIKE 'TESTTK%' 兜底清理）。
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
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.security.deps import AuthContext

ALL_CODES = frozenset({
    "job:read", "job:retry", "job:cancel", "job:reconcile", "job:delete",
})


@pytest.fixture
def client(sessionmaker_, monkeypatch):
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990002, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990002, username="TESTTK-op1", permission_codes=ALL_CODES,
        ),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


HDR = {"Authorization": "Bearer test-token"}


def _k() -> str:
    return f"TESTTK{uuid.uuid4().hex[:12]}"


def _make_job(s, *, status: str = "SUCCEEDED", queue: str | None = None) -> int:
    job = Job(
        public_id="TESTTK" + new_public_id()[6:],
        type="tkapi.test",
        status=status,
        idempotency_key=_k() if status == "PENDING" else None,
        queue=queue or _k(),
    )
    s.add(job)
    s.commit()
    return job.job_id


def _row(s, job_id: int) -> dict:
    return dict(s.execute(
        text("SELECT * FROM job WHERE job_id = :jid"), {"jid": job_id}
    ).mappings().first())


def _ids(client, queue: str, deleted: bool = False) -> list[int]:
    r = client.get(
        f"/api/v1/jobs?queue={queue}&page=1&page_size=50"
        + ("&deleted=true" if deleted else ""),
        headers=HDR,
    )
    assert r.status_code == 200, r.text
    return [int(x["job_id"]) for x in r.json()["data"]]


def test_soft_delete_keeps_row_and_hides_from_default_list(client, sessionmaker_):
    s = sessionmaker_()
    queue = _k()
    jid = _make_job(s, queue=queue)
    assert jid in _ids(client, queue)

    r = client.delete(f"/api/v1/jobs/{jid}", headers=HDR)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["deleted"] is True

    # 行仍在（软删），默认列表不显示，已删除列表可见
    row = _row(s, jid)
    assert row["deleted_at"] is not None and row["deleted_by"] == "TESTTK-op1"
    assert jid not in _ids(client, queue)
    assert jid in _ids(client, queue, deleted=True)

    # 审计留痕
    audit = s.execute(
        text(
            "SELECT event_code, object_type, object_id FROM audit_log "
            "WHERE object_id = :oid AND event_code IN ('job_deleted','job_restored') "
            "ORDER BY log_id DESC"
        ),
        {"oid": str(jid)},
    ).fetchall()
    assert ("job_deleted", "job", str(jid)) in [(a[0], a[1], a[2]) for a in audit]
    s.close()


def test_restore_brings_job_back(client, sessionmaker_):
    s = sessionmaker_()
    queue = _k()
    jid = _make_job(s, queue=queue)
    assert client.delete(f"/api/v1/jobs/{jid}", headers=HDR).status_code == 200

    r = client.post(f"/api/v1/jobs/{jid}/restore", headers=HDR)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["restored"] is True

    row = _row(s, jid)
    assert row["deleted_at"] is None and row["deleted_by"] is None
    assert jid in _ids(client, queue)

    audit = s.execute(
        text(
            "SELECT count(*) FROM audit_log WHERE object_id = :oid "
            "AND event_code = 'job_restored'"
        ),
        {"oid": str(jid)},
    ).scalar()
    assert int(audit or 0) >= 1
    s.close()


def test_delete_rejects_running_job(client, sessionmaker_):
    s = sessionmaker_()
    jid = _make_job(s, status="RUNNING")
    r = client.delete(f"/api/v1/jobs/{jid}", headers=HDR)
    assert r.status_code == 409, r.text
    assert _row(s, jid)["deleted_at"] is None
    s.close()


def test_delete_twice_and_restore_unneeded_are_rejected(client, sessionmaker_):
    s = sessionmaker_()
    jid = _make_job(s)
    assert client.delete(f"/api/v1/jobs/{jid}", headers=HDR).status_code == 200
    r = client.delete(f"/api/v1/jobs/{jid}", headers=HDR)
    assert r.status_code == 409, r.text
    r2 = client.post(f"/api/v1/jobs/{jid}/restore", headers=HDR)
    assert r2.status_code == 200
    r3 = client.post(f"/api/v1/jobs/{jid}/restore", headers=HDR)
    assert r3.status_code == 409, r3.text
    s.close()
