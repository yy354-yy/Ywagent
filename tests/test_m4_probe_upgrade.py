"""M4-01 探针批量部署/升级回滚（连真金仓；前缀 TESTPRU / pytest-m4pru）。

覆盖：批量登记（逐项容忍失败、安装命令带一次性令牌）、升级两阶段
（ACTIVE→UPGRADING→SUCCEEDED）、失败回滚保留旧版本、回调身份校验、
重复回调冲突、同版本拒绝、回滚取最近成功升级前的版本、批量升级部分成功、
REST 全链路与迁移结构。ARM 实机验收按用户确认暂缓。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from backend.core.api.v1.probes import router as probes_router
from backend.core.modules.probe.service import (
    EVT_PROBE_UPGRADE_FINISHED,
    EVT_PROBE_UPGRADE_STARTED,
    ST_ACTIVE,
    ST_OFFLINE,
    ST_UPGRADING,
    ProbeService,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4pru"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _sess():
    from backend.shared.persistence.base import current_session

    session = current_session()
    assert session is not None
    return session


def _new_active(version: str = "1.0.0") -> tuple[int, str, str]:
    """登记 + 注册一台探针，返回 (probe_id, public_id, identity_secret)。"""
    svc = ProbeService()
    created = svc.create_probe(
        f"TESTPRU-{uuid.uuid4().hex[:8]}", host_ip="10.0.0.8",
        arch="x86_64", operator=OPERATOR)
    reg = svc.register(created["register_token"], {
        "hostname": "TESTPRU-host", "arch": "x86_64", "agent_version": version})
    probe_id = int(created["probe_id"])
    _run(lambda: _sess().execute(text(
        "UPDATE probe SET agent_version=:v, updated_by=:by WHERE probe_id=:p"
    ), {"v": version, "by": OPERATOR, "p": probe_id}))
    return probe_id, created["public_id"], reg["identity_secret"]


def _status(probe_id: int) -> tuple[str, str | None]:
    row = _run(lambda: _sess().execute(text(
        "SELECT status, agent_version FROM probe WHERE probe_id=:p"
    ), {"p": probe_id}).first())
    return row[0], row[1]


def _history(upgrade_id: int) -> dict:
    row = _run(lambda: _sess().execute(text(
        "SELECT upgrade_id, probe_id, action, from_version, to_version, status, "
        "result, operator, approval_id FROM probe_upgrade_history WHERE upgrade_id=:i"
    ), {"i": upgrade_id}).mappings().first())
    return dict(row)


# ---- 1. 批量登记：逐项容忍失败 + 安装命令 --------------------------------------
def test_batch_install_partial_success() -> None:
    result = _run(lambda: ProbeService().batch_install([
        {"name": "TESTPRU-a", "host_ip": "10.0.0.1", "arch": "x86_64"},
        {"name": "TESTPRU-b", "arch": "mips"},
        {"name": "TESTPRU-c", "arch": "aarch64"},
    ], operator=OPERATOR))
    assert (result["requested"], result["created"], result["failed"]) == (3, 2, 1)
    ok = [r for r in result["results"] if r["ok"]]
    bad = [r for r in result["results"] if not r["ok"]]
    assert len(ok) == 2 and bad[0]["error"]["code"] == "COMMON-0422"
    for row in ok:
        assert row["register_token"]
        assert "packaging/install.sh" in row["install_command"]
        assert "ywprobe --register" in row["install_command"]
        assert row["register_token"] in row["install_command"]


# ---- 2. 升级两阶段 + 回调幂等/身份校验 -----------------------------------------
def test_upgrade_two_phase_and_callback() -> None:
    probe_id, _pid, secret = _new_active("1.0.0")
    started = _run(lambda: ProbeService().start_upgrade(
        probe_id, to_version="1.1.0", approval_id=7, operator=OPERATOR))
    assert started["status"] == "PENDING" and started["action"] == "UPGRADE"
    assert started["from_version"] == "1.0.0" and started["to_version"] == "1.1.0"
    assert _status(probe_id) == (ST_UPGRADING, "1.0.0")

    with pytest.raises(ApiError) as exc:
        _run(lambda: ProbeService().complete_upgrade(
            probe_id, "bad-token", upgrade_id=started["upgrade_id"],
            result="SUCCEEDED"))
    assert exc.value.code == "PROBE-1006"

    done = _run(lambda: ProbeService().complete_upgrade(
        probe_id, secret, upgrade_id=started["upgrade_id"],
        result="SUCCEEDED", agent_version="1.1.0", detail={"elapsed_s": 12}))
    assert done["status"] == "SUCCEEDED" and done["result"] == "SUCCEEDED"
    assert _status(probe_id) == (ST_ACTIVE, "1.1.0")
    assert done["detail"]["reported_at"]

    # 重复回调 → 409（PENDING 才可回调）
    with pytest.raises(ApiError) as exc:
        _run(lambda: ProbeService().complete_upgrade(
            probe_id, secret, upgrade_id=started["upgrade_id"],
            result="SUCCEEDED"))
    assert exc.value.code == "COMMON-1409"

    # 审计：开始与结束各一条
    events = _run(lambda: _sess().execute(text(
        "SELECT event_code FROM public.audit_log WHERE created_by IN (:op, 'probe') "
        "AND event_code IN (:a, :b)"), {
        "op": OPERATOR, "a": EVT_PROBE_UPGRADE_STARTED,
        "b": EVT_PROBE_UPGRADE_FINISHED}).fetchall())
    assert len(events) >= 2


# ---- 3. 失败回滚保留旧版本 + 同版本拒绝 ----------------------------------------
def test_failed_rollback_keeps_old_version() -> None:
    probe_id, _pid, secret = _new_active("2.0.0")
    started = _run(lambda: ProbeService().start_upgrade(
        probe_id, to_version="2.1.0", operator=OPERATOR))
    done = _run(lambda: ProbeService().complete_upgrade(
        probe_id, secret, upgrade_id=started["upgrade_id"],
        result="FAILED_ROLLBACK", detail={"error": "checksum mismatch"}))
    assert done["status"] == "FAILED_ROLLBACK"
    assert _status(probe_id) == (ST_ACTIVE, "2.0.0")

    with pytest.raises(ApiError) as exc:
        _run(lambda: ProbeService().start_upgrade(
            probe_id, to_version="2.0.0", operator=OPERATOR))
    assert exc.value.code == "COMMON-0409"


# ---- 4. 回滚取最近成功升级前的版本 + 离线拒绝 ----------------------------------
def test_rollback_previous_version_and_offline_guard() -> None:
    probe_id, _pid, secret = _new_active("3.0.0")
    up = _run(lambda: ProbeService().start_upgrade(
        probe_id, to_version="3.1.0", operator=OPERATOR))
    _run(lambda: ProbeService().complete_upgrade(
        probe_id, secret, upgrade_id=up["upgrade_id"], result="SUCCEEDED",
        agent_version="3.1.0"))

    rb = _run(lambda: ProbeService().rollback_probe(probe_id, operator=OPERATOR))
    assert rb["action"] == "ROLLBACK" and rb["to_version"] == "3.0.0"
    assert rb["from_version"] == "3.1.0"
    _run(lambda: ProbeService().complete_upgrade(
        probe_id, secret, upgrade_id=rb["upgrade_id"], result="SUCCEEDED",
        agent_version="3.0.0"))
    assert _status(probe_id) == (ST_ACTIVE, "3.0.0")

    _run(lambda: _sess().execute(text(
        "UPDATE probe SET status=:s WHERE probe_id=:p"
    ), {"s": ST_OFFLINE, "p": probe_id}))
    with pytest.raises(ApiError) as exc:
        _run(lambda: ProbeService().start_upgrade(
            probe_id, to_version="3.2.0", operator=OPERATOR))
    assert exc.value.code == "PROBE-1001"


# ---- 5. 批量升级：部分成功 -----------------------------------------------------
def test_batch_upgrade_partial() -> None:
    p1, _a, _s1 = _new_active("4.0.0")
    p2, _b, _s2 = _new_active("4.0.0")
    _run(lambda: _sess().execute(text(
        "UPDATE probe SET status=:s WHERE probe_id=:p"
    ), {"s": ST_OFFLINE, "p": p2}))
    result = _run(lambda: ProbeService().batch_upgrade(
        [p1, p2, 999999], to_version="4.1.0", operator=OPERATOR))
    assert result["requested"] == 3 and result["started"] == 1
    assert result["failed"] == 2
    assert _status(p1)[0] == ST_UPGRADING


# ---- 6. REST 全链路 ------------------------------------------------------------
def _admin_token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 9, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(probes_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"probe:manage", "probe:read"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_probe_upgrade_rest() -> None:
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        batch = api.post("/api/v1/probes/batch-install", headers=hdr, json={
            "items": [{"name": "TESTPRU-rest", "arch": "x86_64"}]})
        assert batch.status_code == 200, batch.text
        row = batch.json()["data"]["results"][0]
        probe_id = row["probe_id"]
        token = row["register_token"]

        reg = api.post("/api/v1/probes/register", json={
            "register_token": token,
            "host_info": {"hostname": "TESTPRU-rest", "arch": "x86_64",
                          "agent_version": "1.0.0"}})
        assert reg.status_code == 200, reg.text
        secret = reg.json()["data"]["identity_secret"]

        started = api.post(f"/api/v1/probes/{probe_id}/upgrade", headers=hdr, json={
            "to_version": "1.2.0", "approval_id": 11})
        assert started.status_code == 200, started.text
        upgrade_id = started.json()["data"]["upgrade_id"]

        callback = api.post(f"/api/v1/probes/{probe_id}/upgrade-callback", json={
            "upgrade_id": upgrade_id, "result": "SUCCEEDED",
            "agent_version": "1.2.0"}, headers={"Authorization": f"Bearer {secret}"})
        assert callback.status_code == 200, callback.text
        assert callback.json()["data"]["status"] == "SUCCEEDED"

        listed = api.get(f"/api/v1/probes/{probe_id}/upgrades", headers=hdr)
        assert listed.status_code == 200
        assert listed.json()["data"][0]["upgrade_id"] == upgrade_id

        rollback = api.post(f"/api/v1/probes/{probe_id}/rollback", headers=hdr, json={})
        assert rollback.status_code == 200, rollback.text
        assert rollback.json()["data"]["to_version"] == "1.0.0"

        unauth = api.post(f"/api/v1/probes/{probe_id}/upgrade", json={
            "to_version": "1.3.0"})
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 7. 迁移结构 ---------------------------------------------------------------
def test_probe_upgrade_migration(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    cols = {c["name"] for c in insp.get_columns("probe_upgrade_history")}
    assert {"upgrade_id", "probe_id", "from_version", "to_version",
            "action", "operator", "approval_id", "status", "result",
            "detail_json"} <= cols
