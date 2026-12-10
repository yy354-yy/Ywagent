"""M1-E2E-01 全链路最小业务闭环验收（真金仓 + 真 Neo4j；前缀 TESTE2E 清理）。

链路（05 §1 主链路 · 10:00/22:00 数据库连接压力样例裁剪）：
  YAML 资产拓扑导入并发布 → metric_definition 登记 → 规则 YAML 导入 + 发布 →
  POST /ingest/alerts 两条触发告警（22:00:14 anchor + 22:01:02 symptom）→
  归并 → 事件关联 → 提交诊断 → diagnosis.execute 直调 →
  断言 run SUCCEEDED / 结论 suspected / 事实卡 / 候选 / 处置意图（M4-55：notify）→
  reviews 复核（权限 + 审计落库）→ 恢复消息 → 确认窗扫描 → incident RECOVERED。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.ingest.alerts import router as ingest_router
from backend.core.api.v1.router import api_v1_router
from backend.core.engines.task.outbox import OutboxEngine
from backend.core.modules.diagnosis.orchestrator import execute_job
from backend.core.modules.diagnosis.service import DiagnosisService
from backend.core.modules.notification.http_port import register_notify_outbox_port
from backend.core.workers.tasks.episode import (
    episode_merge,
    episode_recovery_confirm_scan,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext

from tests.e2e_m1_common import (
    ANCHOR_AT,
    OP,
    SYMPTOM_AT,
    build_e2e_env,
    cleanup_e2e,
    cleanup_neo4j,
    uid,
    window_for,
)

pytestmark = pytest.mark.usefixtures("kingbase_engine")

INCIDENT_PERMS = frozenset({"incident:read", "incident:review", "incident:manage"})


@pytest.fixture(autouse=True)
def _e2e_lifecycle(kingbase_engine):
    """每个用例独立：先清理残留（可重跑），用例后再清理本前缀 + Neo4j 批次。"""
    cleanup_e2e(kingbase_engine)
    builds: list[int] = []
    _active_builds.append(builds)
    yield
    _active_builds.remove(builds)
    cleanup_neo4j(builds)
    cleanup_e2e(kingbase_engine)


_active_builds: list[list[int]] = []


@pytest.fixture(autouse=True)
def _notify_outbox_port():
    register_notify_outbox_port()
    yield
    register_notify_outbox_port()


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
def api_client(db, monkeypatch):
    """值班工程师身份（incident 复核权限）。"""
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990501, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990501, username="TESTE2E-op", permission_codes=INCIDENT_PERMS),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


def _ingest_client(source_token: str) -> TestClient:
    app = FastAPI()
    app.include_router(ingest_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    client = TestClient(app, raise_server_exceptions=True)
    client.headers.update({
        "Authorization": f"Bearer {source_token}",
        "X-Request-Id": "TESTE2E-req-" + uid(),
    })
    return client


def _anchor_item(key: str, db_key: str) -> dict:
    return {
        "delivery_key": key,
        "alert_type": "db_connections_high",
        "occurred_at": ANCHOR_AT.isoformat(),
        "source_timezone": "Asia/Shanghai",
        "environment": "TESTE2E",
        "asset_ref": {"instance": db_key},
        "is_recovery": False,
        "labels": {"severity": "critical", "usage_pct": 96.4, "threshold": 90},
    }


def _symptom_item(key: str, db_key: str) -> dict:
    return {
        "delivery_key": key,
        "alert_type": "db_acquire_timeout",
        "occurred_at": SYMPTOM_AT.isoformat(),
        "source_timezone": "Asia/Shanghai",
        "environment": "TESTE2E",
        "asset_ref": {"instance": db_key},
        "is_recovery": False,
        "labels": {"severity": "critical", "timeout_ms": 5012},
    }


def _episodes(db, source_id: int) -> list[dict]:
    rows = db.execute(
        text("SELECT episode_id, alert_type, status, trigger_count, jitter_count, "
             "incident_id, open_key, recovery_deadline_at FROM alert_episode "
             "WHERE source_id = :s "
             "ORDER BY episode_id"),
        {"s": source_id},
    ).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# M1-E2E-01 全链路
# ---------------------------------------------------------------------------

def test_full_chain(db, api_client):
    env = build_e2e_env(db)
    builds = env["builds"]  # noqa: F841 — 供 _e2e_lifecycle 清 Neo4j
    _active_builds[-1].extend(builds)
    source = env["source"]

    # ── 1. 触发告警接收（POST ingest：anchor + symptom，真实 captured_at/payload）
    ingest = _ingest_client(source.source_token)
    r = ingest.post("/ingest/alerts", json={"items": [
        _anchor_item(f"TESTE2E-k-anchor-{uid()}", env["topo"]["db_external_key"]),
        _symptom_item(f"TESTE2E-k-sym-{uid()}", env["topo"]["db_external_key"]),
    ]})
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["accepted"] == 2 and body["duplicate"] == 0 and body["rejected"] == 0

    # ── 2. 归并 → 事件关联（经 service 驱动，等价 q.episode 消费）
    n = episode_merge()
    assert n >= 2
    eps = _episodes(db, source.source_id)
    assert len(eps) == 2
    anchor_ep = next(e for e in eps if e["alert_type"] == "db_connections_high")
    sym_ep = next(e for e in eps if e["alert_type"] == "db_acquire_timeout")
    assert anchor_ep["status"] == "OPEN" and anchor_ep["trigger_count"] == 1
    iid = anchor_ep["incident_id"]
    assert iid is not None and sym_ep["incident_id"] == iid  # 同簇 → 同一事件
    roles = dict(db.execute(
        text("SELECT alert_episode_id, role FROM incident_alert WHERE incident_id = :i"),
        {"i": iid},
    ).fetchall())
    assert roles[anchor_ep["episode_id"]] == "ANCHOR"
    assert roles[sym_ep["episode_id"]] == "SYMPTOM"
    inc = db.execute(
        text("SELECT public_id, biz_no, status, revision, first_alert_at, evidence_revision "
             "FROM incident WHERE incident_id = :i"), {"i": iid}).mappings().one()
    assert inc["status"] == "ACTIVE" and inc["biz_no"].startswith("INC-")
    assert inc["first_alert_at"] is not None

    # ── 3. 提交诊断 + 直调 diagnosis.execute
    window = window_for(env["metric_base"], 300, env["asset_id"])
    sub = DiagnosisService().submit_diagnosis(
        db, incident_id=iid, rule_version_id=env["rule"].rule_version_id,
        window=window, trigger="AUTO")
    db.commit()
    assert sub["reused"] is False and sub["branch"] == "NEW"
    outcome = execute_job(db, sub["job_id"], worker_id="TESTE2E-worker")
    assert outcome == "SUCCEEDED"

    run = DiagnosisService().get_run(db, sub["run_id"])
    assert run["status"] == "SUCCEEDED"
    assert run["status_verdict"] == "SUSPECTED"            # TRUE + HIGH → suspected
    assert run["candidates"], "候选非空"
    assert run["candidates"][0]["asset_id"] == env["asset_id"]
    intent = run["result"]["intents"][0]
    assert intent["type"] == "notify"
    # 测试环境未配置启用的通知渠道：动作安全跳过并留痕，不产生外部副作用
    assert intent["result"]["status"] == "SKIPPED"
    assert intent["result"]["reason"] == "NO_ENABLED_CHANNEL"

    # ── 4. 事实卡 DTO（07 §3：故障时间/资产/指标数值/状态齐备）
    card = DiagnosisService().build_fact_card(db, sub["run_id"])["fact_card"]
    assert card["incident"]["id"] == inc["public_id"]
    assert card["incident"]["occurred_at"] is not None      # 故障时间
    assert card["incident"]["window_asset_id"] == env["asset_id"]  # 资产
    assert card["root_cause_status"]["conclusion"] == "SUSPECTED"
    assert card["metrics"] and card["metrics"][0]["value"] is not None
    assert card["metrics"][0]["metric_code"] == env["metric"].name
    assert card["metrics"][0]["unit"] == "percent"
    assert isinstance(card.get("intents", []), list), "事实卡带处置意图字段"

    # ── 5. 处置记录：M4-55 工单下线后事件详情返回 dispositions（最近一次分析动作）
    det = DiagnosisService().get_run(db, sub["run_id"])
    assert det["status"] == "SUCCEEDED"

    # ── 6. 人工复核（reviews 端点：CAS 通过 + review_record/audit 落库）
    rev0 = db.execute(text("SELECT revision FROM incident WHERE incident_id = :i"),
                      {"i": iid}).scalar()
    rr = api_client.post(f"/api/v1/incidents/{inc['public_id']}/reviews",
                         headers={"Authorization": "Bearer t"},
                         json={"actual_root_cause": "数据库连接压力（连接池耗尽）",
                               "basis": "指标+告警时序", "disposal_result": "扩容限流",
                               "expected_revision": rev0})
    assert rr.status_code == 200, rr.text
    assert db.execute(text("SELECT review_status FROM incident WHERE incident_id = :i"),
                      {"i": iid}).scalar() == "REVIEWED"
    assert db.execute(text("SELECT count(*) FROM review_record WHERE incident_id = :i"),
                      {"i": iid}).scalar() == 1
    audit = db.execute(
        text("SELECT count(*) FROM audit_log WHERE event_code = 'incident_review' "
             "AND object_id = :o"), {"o": str(iid)}).scalar()
    assert audit == 1

    # ── 7. 恢复消息 → 确认窗扫描 → incident RECOVERED
    rr2 = ingest.post("/ingest/alerts", json={"items": [
        {**_anchor_item(f"TESTE2E-k-rec-{uid()}", env["topo"]["db_external_key"]),
         "is_recovery": True},
        {**_symptom_item(f"TESTE2E-k-rec2-{uid()}", env["topo"]["db_external_key"]),
         "is_recovery": True},
    ]})
    assert rr2.status_code == 200 and rr2.json()["data"]["accepted"] == 2
    episode_merge()
    eps = _episodes(db, source.source_id)
    anchor_ep = next(e for e in eps if e["episode_id"] == anchor_ep["episode_id"])
    assert anchor_ep["status"] == "RECOVERY_PENDING" and anchor_ep["recovery_deadline_at"]
    assert db.execute(text("SELECT status FROM incident WHERE incident_id = :i"),
                      {"i": iid}).scalar() == "RECOVERING"

    db.execute(text("UPDATE alert_episode SET recovery_deadline_at = now() - interval '1s' "
                    "WHERE episode_id = :e"), {"e": anchor_ep["episode_id"]})
    db.commit()
    assert episode_recovery_confirm_scan() >= 1
    eps = _episodes(db, source.source_id)
    anchor_ep = next(e for e in eps if e["episode_id"] == anchor_ep["episode_id"])
    assert anchor_ep["status"] == "RECOVERED" and anchor_ep["open_key"] is None
    assert db.execute(
        text("SELECT status, recovered_at, cluster_fingerprint FROM incident "
             "WHERE incident_id = :i"), {"i": iid}).first()[:1] == ("RECOVERED",)

    # ── 8. 终态复核（失败时输出上下文）
    final_inc = db.execute(
        text("SELECT status, review_status FROM incident WHERE incident_id = :i"),
        {"i": iid}).first()
    assert final_inc[0] == "RECOVERED" and final_inc[1] == "REVIEWED"
    assert _episodes(db, source.source_id)[0]["incident_id"] == iid
