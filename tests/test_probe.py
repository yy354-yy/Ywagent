"""M1-AL-06/07 探针接入与状态机集成测试（连真金仓；前缀 TESTPRB，用例后清理）。

覆盖：一次性注册凭证（二次注册被拒 PROBE-1002）、心跳正常/偏差超限 423
PROBE-1003、reports 去重（重发 10 次只处理一次）、ALERT 转标准告警进入
alert_delivery（probe:{public_id} 源指纹）、backfill seq 升序校验与
FIRST/DUPLICATE verdict、OFFLINE 判定与迟滞恢复、EXPIRED→PENDING_REGISTER 重签、
吊销后上报被拒 PROBE-1006、管理端权限 403。
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.probes import router as probes_router
from backend.core.modules.probe.service import ProbeService
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m1prb"


def _name() -> str:
    return f"TESTPRB-{uuid.uuid4().hex[:10]}"


def _admin_token() -> str:
    """测试用管理员 JWT（权限快照由 _admin_resolver 注入，不走会话权威校验）。"""
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "jti": f"t-{uuid.uuid4().hex[:8]}",
         "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _admin_hdr() -> dict:
    return {"Authorization": f"Bearer {_admin_token()}"}


@pytest.fixture(autouse=True)
def _admin_resolver():
    """注入权威权限解析器：默认授权 probe:read/probe:manage；用例内可覆盖。"""
    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"probe:read", "probe:manage"}),
        )
    set_authorization_resolver(_resolver)
    perm_cache.clear()
    yield
    set_authorization_resolver(None)
    perm_cache.clear()


@pytest.fixture
def db(sessionmaker_):
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(probes_router)
    app.include_router(probes_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


@pytest.fixture
def pending_probe(db):
    """管理员登记待注册探针（一次性凭证已签发）。"""
    view = ProbeService().create_probe(_name(), host_ip="10.0.0.9", operator=OPERATOR)
    db.commit()
    return view


@pytest.fixture
def probe(db, pending_probe):
    """已注册探针（持有 identity_secret）。"""
    reg = ProbeService().register(
        pending_probe["register_token"],
        {"host_identifier": _name(), "arch": "x86_64", "agent_version": "1.0.0"},
    )
    db.commit()
    return reg


def _hb(probe_, dropped=0):
    return {"probe_id": probe_["probe_id"], "dropped_count": dropped,
            "ts": utcnow().isoformat()}


def _hdr(secret):
    return {"Authorization": f"Bearer {secret}"}


def _alert_item(seq, **extra):
    return {"seq": seq, "kind": "ALERT", "captured_at": utcnow().isoformat(),
            "payload": {"alert_type": "cpu_high",
                        "asset_ref": {"instance": "node-1"},
                        "labels": {"severity": "critical"},
                        "environment": "prod", **extra}}


# --------------------------------------------------------------- 注册 ----

def test_register_one_time_token(db, client, pending_probe):
    tok = pending_probe["register_token"]
    r = client.post("/probes/register", json={
        "register_token": tok,
        "host_info": {"host_identifier": _name(), "arch": "x86_64"},
    })
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["status"] == "ACTIVE"
    assert data["identity_secret"]
    pid = data["probe_id"]

    # 二次注册（重放）被拒：PROBE-1002
    r2 = client.post("/probes/register", json={"register_token": tok, "host_info": {}})
    assert r2.status_code == 401
    assert r2.json()["code"] == "PROBE-1002"

    # 凭证已消费：register_token 激活键已置 NULL
    n = db.execute(
        text("SELECT count(*) FROM probe_credential WHERE probe_id=:p AND register_token IS NOT NULL"),
        {"p": pid},
    ).scalar()
    assert n == 0


def test_register_invalid_token(client):
    r = client.post("/probes/register", json={"register_token": "no-such-token", "host_info": {}})
    assert r.status_code == 401
    assert r.json()["code"] == "PROBE-1001"


# --------------------------------------------------------------- 心跳 ----

def test_heartbeat_ok_and_dropped_accumulate(db, client, probe):
    r = client.post("/probes/heartbeat", json=_hb(probe, dropped=3),
                    headers=_hdr(probe["identity_secret"]))
    assert r.status_code == 200
    assert r.json()["data"]["accepted"] is True
    replay = client.post("/probes/heartbeat", json=_hb(probe, dropped=3),
                         headers=_hdr(probe["identity_secret"]))
    assert replay.status_code == 200
    row = db.execute(
        text("SELECT dropped_count_cumulative, consecutive_missed FROM probe WHERE probe_id=:p"),
        {"p": probe["probe_id"]},
    ).first()
    assert row[0] == 3
    assert row[1] == 0


def test_heartbeat_clock_skew_423(client, probe):
    stale = (utcnow() - timedelta(seconds=600)).isoformat()
    r = client.post(
        "/probes/heartbeat",
        json={"probe_id": probe["probe_id"], "dropped_count": 0, "ts": stale},
        headers=_hdr(probe["identity_secret"]),
    )
    assert r.status_code == 423
    body = r.json()
    assert body["code"] == "PROBE-1003"
    assert "hint" in body["details"]


def test_heartbeat_bad_identity_401(client, probe):
    r = client.post("/probes/heartbeat", json=_hb(probe),
                    headers=_hdr("wrong-secret"))
    assert r.status_code == 401
    assert r.json()["code"] == "PROBE-1006"


# --------------------------------------------------------------- 上报 ----

def test_reports_dedup_and_alert_delivery(db, client, probe):
    pid, sec = probe["probe_id"], probe["identity_secret"]
    item = _alert_item(101)
    r1 = client.post("/probes/reports", json={"probe_id": pid, "items": [item]},
                     headers=_hdr(sec))
    assert r1.status_code == 200
    d1 = r1.json()["data"]
    assert d1["accepted"] == 1 and d1["duplicate"] == 0

    # 重发 10 次：全部 DUPLICATE，不重复入库/不重复转告警
    for _ in range(10):
        rd = client.post("/probes/reports", json={"probe_id": pid, "items": [item]},
                         headers=_hdr(sec))
        assert rd.json()["data"]["duplicate"] == 1
    n = db.execute(
        text("SELECT count(*) FROM probe_report WHERE probe_id=:p AND seq=101"),
        {"p": pid},
    ).scalar()
    assert n == 1

    # 标准告警进入 alert_delivery：源 = probe:{public_id}
    row = db.execute(text("""
        SELECT s.code, d.delivery_key, d.is_recovery, d.standard_fields_json
        FROM alert_delivery d JOIN alert_source s ON s.source_id=d.source_id
        WHERE d.delivery_key = :k
    """), {"k": f"{probe['public_id']}:101"}).first()
    assert row is not None
    assert row[0] == f"probe:{probe['public_id']}"
    assert row[2] is False
    assert row[3]["alert_type"] == "cpu_high"
    # 待办与回链
    n2 = db.execute(
        text("SELECT count(*) FROM delivery_processing dp "
             "JOIN alert_delivery d ON d.delivery_id=dp.delivery_id WHERE d.delivery_key=:k"),
        {"k": f"{probe['public_id']}:101"},
    ).scalar()
    assert n2 == 1
    back = db.execute(
        text("SELECT delivery_id FROM probe_report WHERE probe_id=:p AND seq=101"),
        {"p": pid},
    ).scalar()
    assert back is not None


def test_recovery_converts_is_recovery(db, client, probe):
    item = {"seq": 202, "kind": "RECOVERY", "captured_at": utcnow().isoformat(),
            "payload": {"alert_type": "cpu_high", "environment": "prod"}}
    r = client.post("/probes/reports", json={"probe_id": probe["probe_id"], "items": [item]},
                    headers=_hdr(probe["identity_secret"]))
    assert r.status_code == 200
    flag = db.execute(text("""
        SELECT d.is_recovery FROM alert_delivery d
        JOIN alert_source s ON s.source_id=d.source_id
        WHERE d.delivery_key=:k
    """), {"k": f"{probe['public_id']}:202"}).scalar()
    assert flag is True


# --------------------------------------------------------------- 补传 ----

def test_probe_backfill_recovers_from_lost_ack(db, client, pending_probe, tmp_path, monkeypatch):
    from probe.ywprobe.agent import ProbeAgent
    from probe.ywprobe.config import Config

    agent = ProbeAgent(Config("https://testserver", None), str(tmp_path / "buffer.db"),
                       str(tmp_path / "credential"))
    agent.client._http.close()
    agent.client._http = client
    try:
        identity = agent.client.register(pending_probe["register_token"], "asset-test", _name())
        assert agent.client.token() == identity["identity_secret"]
        agent._emit([{"kind": "METRIC", "captured_at": utcnow().isoformat(), "payload": {"metric": 42}}])
        assert agent.buffer.pending_count() == 1
        agent.heartbeat_once()
        backfill = agent.client.backfill

        def lose_ack(batch_no, rows):
            assert backfill(batch_no, rows)["accepted"] == 1
            raise OSError("reply unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(agent.client, "backfill", lose_ack)
            agent._emit([])
        assert agent.buffer.pending_count() == 1
        agent._emit([])
        assert agent.buffer.pending_count() == 0
        count = db.execute(text("SELECT count(*) FROM probe_report WHERE probe_id=:p"),
                           {"p": identity["probe_id"]}).scalar_one()
        assert count == 1
    finally:
        agent.buffer.close()


def test_backfill_ascending_and_verdicts(db, client, probe):
    pid, sec = probe["probe_id"], probe["identity_secret"]
    items = [
        {"seq": 301, "kind": "METRIC", "captured_at": utcnow().isoformat(), "payload": {}},
        {"seq": 302, "kind": "METRIC", "captured_at": utcnow().isoformat(), "payload": {}},
        {"seq": 303, "kind": "ALERT", "captured_at": utcnow().isoformat(),
         "payload": {"alert_type": "disk_full"}},
    ]
    r = client.post("/probes/backfill", json={"probe_id": pid, "batch_no": "b-1", "items": items},
                    headers=_hdr(sec))
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["accepted"] == 3
    assert [x["verdict"] for x in d["results"]] == ["FIRST", "FIRST", "FIRST"]
    assert d["confirmed_seqs"] == [301, 302, 303]

    # 重复补传：per-item DUPLICATE，confirmed 为空（客户端据此保留本地缓冲）
    r2 = client.post("/probes/backfill", json={"probe_id": pid, "batch_no": "b-1", "items": items},
                     headers=_hdr(sec))
    d2 = r2.json()["data"]
    assert all(x["verdict"] == "DUPLICATE" for x in d2["results"])
    assert d2["confirmed_seqs"] == []
    conflict = client.post("/probes/backfill", headers=_hdr(sec), json={
        "probe_id": pid, "batch_no": "b-conflict", "items": [{**items[0], "payload": {"changed": True}}],
    })
    assert conflict.status_code == 200
    assert conflict.json()["data"]["dropped"] == 1
    assert conflict.json()["data"]["results"] == [
        {"seq": 301, "verdict": "CONFLICT", "reason": "PROBE-1004"},
    ]
    audit = db.execute(text(
        "SELECT detail_json FROM audit_log WHERE object_id=:p AND event_code='probe_buffer_reconciled' "
        "AND detail_json->>'batch_no' = 'b-conflict'"
    ), {"p": str(pid)}).scalar_one()
    assert (audit["accepted"], audit["duplicate"], audit["dropped"]) == (0, 0, 1)

    # 乱序补传整批拒：PROBE-1005
    r3 = client.post("/probes/backfill", json={"probe_id": pid, "batch_no": "b-2", "items": [
        {"seq": 305, "kind": "METRIC", "payload": {}},
        {"seq": 304, "kind": "METRIC", "payload": {}},
    ]}, headers=_hdr(sec))
    assert r3.status_code == 400
    assert r3.json()["code"] == "PROBE-1005"


# --------------------------------------------------------------- 状态机 ----

def _set_heartbeat(db, probe_id, minutes_ago):
    db.execute(text(
        "UPDATE probe SET last_heartbeat_at = now() - make_interval(mins => :m) WHERE probe_id=:p"
    ), {"m": minutes_ago, "p": probe_id})
    db.commit()


def test_offline_then_hysteresis_recover(db, client, probe):
    svc = ProbeService()
    pid, sec = probe["probe_id"], probe["identity_secret"]
    _set_heartbeat(db, pid, 10)
    changed = svc.offline_scan()
    db.commit()
    assert changed >= 1
    status = db.execute(
        text("SELECT status, offline_since IS NOT NULL FROM probe WHERE probe_id=:p"), {"p": pid}
    ).first()
    assert status[0] == "OFFLINE" and status[1] is True

    # 第一次正常心跳：仍 OFFLINE（迟滞，单次恢复不切状态）
    client.post("/probes/heartbeat", json=_hb(probe), headers=_hdr(sec))
    assert db.execute(text("SELECT status FROM probe WHERE probe_id=:p"),
                      {"p": pid}).scalar() == "OFFLINE"
    # 第二次正常心跳：OFFLINE → ACTIVE
    client.post("/probes/heartbeat", json=_hb(probe), headers=_hdr(sec))
    assert db.execute(text("SELECT status FROM probe WHERE probe_id=:p"),
                      {"p": pid}).scalar() == "ACTIVE"
    assert db.execute(
        text("SELECT offline_since FROM probe WHERE probe_id=:p"), {"p": pid}
    ).scalar() is None


def test_expired_and_resign(db, client, pending_probe):
    svc = ProbeService()
    pid = pending_probe["probe_id"]
    # 一次性凭证过期（未消费）→ EXPIRED
    db.execute(text(
        "UPDATE probe_credential SET expires_at = now() - interval '1 hour' "
        "WHERE probe_id=:p AND consumed_at IS NULL"
    ), {"p": pid})
    db.commit()
    svc.offline_scan()
    db.commit()
    assert db.execute(
        text("SELECT status FROM probe WHERE probe_id=:p"), {"p": pid}
    ).scalar() == "EXPIRED"

    # EXPIRED→PENDING_REGISTER：管理员重签（旧凭证作废）
    r = client.post(f"/probes/{pid}/register-token", headers=_admin_hdr())
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["status"] == "PENDING_REGISTER" and d["register_token"]
    old_void = db.execute(
        text("SELECT count(*) FROM probe_credential WHERE probe_id=:p AND revoked_at IS NOT NULL"),
        {"p": pid},
    ).scalar()
    assert old_void >= 1
    reg = client.post("/probes/register",
                      json={"register_token": d["register_token"], "host_info": {}})
    assert reg.status_code == 200


def test_revoke_blocks_reports(db, client, probe):
    svc = ProbeService()
    pid, sec = probe["probe_id"], probe["identity_secret"]
    svc.revoke(pid, operator=OPERATOR)
    db.commit()
    assert db.execute(
        text("SELECT status FROM probe WHERE probe_id=:p"), {"p": pid}
    ).scalar() == "REVOKED"
    r = client.post("/probes/reports", json={"probe_id": pid, "items": [_alert_item(401)]},
                    headers=_hdr(sec))
    assert r.status_code == 401
    assert r.json()["code"] == "PROBE-1006"


# --------------------------------------------------------------- 权限 ----

def test_admin_permission_403(client, pending_probe):
    def _deny(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(),
        )
    set_authorization_resolver(_deny)
    perm_cache.clear()
    r1 = client.post("/probes", headers=_admin_hdr(), json={"name": _name()})
    assert r1.status_code == 403 and r1.json()["code"] == "AUTH-1403"
    r2 = client.get("/probes", headers=_admin_hdr())
    assert r2.status_code == 403
    r3 = client.post(f"/probes/{pending_probe['probe_id']}/revoke", headers=_admin_hdr())
    assert r3.status_code == 403


def test_admin_create_and_list(db, client):
    r = client.post("/probes", headers=_admin_hdr(),
                    json={"name": _name(), "report_period_s": 30})
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["status"] == "PENDING_REGISTER" and d["register_token"]
    r2 = client.get("/probes", headers=_admin_hdr())
    assert r2.status_code == 200
    ids = [row["probe_id"] for row in r2.json()["data"]]
    assert d["probe_id"] in ids


# ------------------------------------------- M4-24 详情 / 上报明细 / 删除 ----


def test_heartbeat_snapshot_whitelisted(db, client, probe):
    """心跳带 load_summary → 详情可看最近快照；未知字段不落库。"""
    pid, sec = probe["probe_id"], probe["identity_secret"]
    body = {
        **_hb(probe),
        "load_summary": {
            "host": "node-01", "cpu_percent": 12.5, "mem_percent": 40,
            "disk_percent": 61.2, "disk_path": "/", "disk_inode_percent": 5.5,
            "load_1m": 0.42, "net_sent_bytes": 1024, "net_recv_bytes": 2048,
            "process_alive": {"agent": True, "nginx": False},
            "identity_secret": "must-not-be-stored",
        },
    }
    r = client.post("/probes/heartbeat", json=body, headers=_hdr(sec))
    assert r.status_code == 200

    detail = client.get(f"/probes/{pid}", headers=_admin_hdr()).json()["data"]
    snap = detail["latest_snapshot"]
    assert snap["host"] == "node-01"
    assert snap["cpu_percent"] == 12.5
    assert snap["process_alive"] == {"agent": True, "nginx": False}
    assert "identity_secret" not in snap
    assert detail["snapshot_at"]
    assert detail["credential"]["identity_issued"] is True
    assert detail["credential"]["has_pending_token"] is False


def test_report_list_paging_and_kind_filter(db, client, probe):
    pid, sec = probe["probe_id"], probe["identity_secret"]
    r = client.post("/probes/reports",
                    json={"probe_id": pid, "items": [_alert_item(9001), _alert_item(9002)]},
                    headers=_hdr(sec))
    assert r.status_code == 200

    r2 = client.get(f"/probes/{pid}/reports?page=1&page_size=1", headers=_admin_hdr())
    assert r2.status_code == 200
    body = r2.json()
    assert body["total"] == 2 and len(body["data"]) == 1
    row = body["data"][0]
    assert row["kind"] == "ALERT" and row["seq"] == 9002
    assert row["payload"]["alert_type"] == "cpu_high"

    r3 = client.get(f"/probes/{pid}/reports?kind=METRIC", headers=_admin_hdr())
    assert r3.status_code == 200 and r3.json()["total"] == 0


def test_delete_probe_requires_revoked(db, client, probe):
    pid = probe["probe_id"]
    r = client.delete(f"/probes/{pid}", headers=_admin_hdr())
    assert r.status_code == 409
    assert r.json()["code"] == "PROBE-1007"

    assert client.post(f"/probes/{pid}/revoke", headers=_admin_hdr()).status_code == 200
    r2 = client.delete(f"/probes/{pid}", headers=_admin_hdr())
    assert r2.status_code == 200
    data = r2.json()["data"]
    assert data["status"] == "REVOKED"
    assert data["deleted"]["credentials"] >= 1

    assert db.execute(text("SELECT count(*) FROM probe WHERE probe_id=:p"),
                      {"p": pid}).scalar() == 0
    assert db.execute(text("SELECT count(*) FROM probe_credential WHERE probe_id=:p"),
                      {"p": pid}).scalar() == 0
    assert db.execute(
        text("SELECT count(*) FROM audit_log WHERE subject_id=:s AND event_code='probe_deleted'"),
        {"s": probe["public_id"]},
    ).scalar() == 1
    ids = [row["probe_id"] for row in
           client.get("/probes", headers=_admin_hdr()).json()["data"]]
    assert pid not in ids

    # 未注册（待注册）也能直接删除，避免为清理误登记而先吊销
    pending = client.post("/probes", headers=_admin_hdr(), json={"name": _name()})
    pending_id = pending.json()["data"]["probe_id"]
    r3 = client.delete(f"/probes/{pending_id}", headers=_admin_hdr())
    assert r3.status_code == 200
    assert r3.json()["data"]["deleted"]["credentials"] >= 1


# ------------------------------------------- M4-25 准实时 / 有效期 / 多探针 ----

def test_effective_status_offline_without_beat(db, client, probe):
    """beat 停摆时库内仍是 ACTIVE，但列表按心跳年龄返回 effective_status=OFFLINE。"""
    pid = probe["probe_id"]
    db.execute(
        text("UPDATE probe SET last_heartbeat_at = now() - interval '1 hour' WHERE probe_id=:p"),
        {"p": pid},
    )
    db.commit()
    rows = client.get("/probes", headers=_admin_hdr()).json()["data"]
    row = next(r for r in rows if r["probe_id"] == pid)
    assert row["status"] == "ACTIVE"
    assert row["effective_status"] == "OFFLINE"
    assert row["heartbeat_age_s"] >= 3000
    assert row["offline_deadline_s"] >= 30

    detail = client.get(f"/probes/{pid}", headers=_admin_hdr()).json()["data"]
    assert detail["effective_status"] == "OFFLINE"


def test_update_config_dispatched_by_heartbeat(db, client, probe):
    """PATCH 周期 → 详情/心跳响应带新配置（探针据此热更新）。"""
    pid = probe["probe_id"]
    r = client.patch(f"/probes/{pid}", headers=_admin_hdr(),
                     json={"report_period_s": 10, "heartbeat_period_s": 15})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["report_period_s"] == 10 and data["heartbeat_period_s"] == 15

    detail = client.get(f"/probes/{pid}", headers=_admin_hdr()).json()["data"]
    assert detail["report_period_s"] == 10
    assert detail["offline_deadline_s"] == 45  # 3 × max(10, 15)

    hb = client.post("/probes/heartbeat", json=_hb(probe),
                     headers=_hdr(probe["identity_secret"]))
    assert hb.status_code == 200
    assert hb.json()["data"]["config"] == {
        "collect_interval_s": 10, "heartbeat_interval_s": 15}

    # 越界直接 422，不会把探针逼成忙轮询
    bad = client.patch(f"/probes/{pid}", headers=_admin_hdr(),
                       json={"report_period_s": 1})
    assert bad.status_code == 422

    assert db.execute(
        text("SELECT count(*) FROM audit_log WHERE subject_id=:s "
             "AND event_code='probe_config_updated'"),
        {"s": probe["public_id"]},
    ).scalar() == 1


def _ttl_seconds(value) -> float:
    """响应里的 expires_at（ISO 字符串或 datetime）→ 距现在的秒数。"""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (value - utcnow()).total_seconds()


def test_register_token_ttl_configurable(db, client):
    """登记与重签都支持有效期；过期时间随参数变化。"""
    created = client.post("/probes", headers=_admin_hdr(),
                          json={"name": _name(), "token_ttl_s": 3600}).json()["data"]
    assert 3500 <= _ttl_seconds(created["expires_at"]) <= 3700

    # 消费前重签成 7 天：旧凭证作废，新凭证按新有效期
    pid = created["probe_id"]
    resigned = client.post(f"/probes/{pid}/register-token", headers=_admin_hdr(),
                           json={"token_ttl_s": 604800}).json()["data"]
    assert 604700 <= _ttl_seconds(resigned["expires_at"]) <= 604900
    assert resigned["register_token"] != created["register_token"]

    # 不传 body 仍兼容默认 24 小时
    created2 = client.post("/probes", headers=_admin_hdr(),
                           json={"name": _name()}).json()["data"]
    assert 86300 <= _ttl_seconds(created2["expires_at"]) <= 86500


def test_same_host_allows_multiple_probes(db, client):
    """同一台服务器允许多个探针：注册不再顶替同 IP + 同主机名的旧记录。"""
    host = _name()
    first = client.post("/probes", headers=_admin_hdr(),
                        json={"name": _name(), "host_ip": "10.9.9.9"}).json()["data"]
    second = client.post("/probes", headers=_admin_hdr(),
                         json={"name": _name(), "host_ip": "10.9.9.9"}).json()["data"]

    info = {"host_identifier": host, "host_ip": "10.9.9.9",
            "arch": "x86_64", "agent_version": "1.0.0"}
    r1 = client.post("/probes/register",
                     json={"register_token": first["register_token"], "host_info": info})
    r2 = client.post("/probes/register",
                     json={"register_token": second["register_token"], "host_info": info})
    assert r1.status_code == 200 and r2.status_code == 200

    rows = client.get("/probes", headers=_admin_hdr()).json()["data"]
    by_id = {r["probe_id"]: r for r in rows}
    assert by_id[first["probe_id"]]["status"] == "ACTIVE"
    assert by_id[second["probe_id"]]["status"] == "ACTIVE"
    assert by_id[first["probe_id"]]["effective_status"] == "ACTIVE"
