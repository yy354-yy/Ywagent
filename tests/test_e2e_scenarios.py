"""M1-E2E-02 必测场景（方案 §15.3 M1 部分，逐条断言记录）+ M1-E2E-03 故障注入。

E2E-02：
① 两个服务报错、共享库无异常 → 同簇同一事件，库列待核查/缺失证据；
② 数据库异常 + 三个依赖服务（anchor+3 symptom 归并计数）；
③ 重复投递 10 次并发（同 delivery_key 只处理一次）；
④ 恢复后复发与迟到（窗内 jitter+1；窗外新发作；迟到 evidence_revision+1）；
⑤ 两个业务同时超时（不同 fingerprint 保持独立事件）；
⑥ 模型网关不可用 / 图库不可用 / worker 中断后恢复。

E2E-03 故障注入：
① worker 租约过期（lease_recover → 重跑成功；预算耗尽 → FAILED → 新版本重跑）；
② 图谱构建成功但 release.activate 前置失败 → READY 残留不影响 active_build_id；
③ 指标清理后回放（删 metric_sample → replay_historical 用已存证据重现）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.ingest.alerts import router as ingest_router
from backend.core.engines.task.outbox import OutboxEngine
from backend.core.modules.alert.models import AlertSource
from backend.core.modules.alert.service import AlertService
from backend.core.modules.diagnosis.orchestrator import execute_job
from backend.core.modules.diagnosis.service import DiagnosisService
from backend.core.modules.ticket.service import register_ticket_outbox_port
from backend.core.workers.tasks.episode import episode_merge, episode_recovery_confirm_scan
from backend.core.workers.tasks.lease_recover import recover_lost_leases
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional

from tests.e2e_m1_common import (
    ANCHOR_AT,
    SYMPTOM_AT,
    build_e2e_env,
    cleanup_e2e,
    cleanup_neo4j,
    uid,
    window_for,
)

pytestmark = pytest.mark.usefixtures("kingbase_engine")


# ---------------------------------------------------------------- 公共夹具

@pytest.fixture(autouse=True)
def _e2e_lifecycle(kingbase_engine):
    cleanup_e2e(kingbase_engine)
    builds: list[int] = []
    _active_builds.append(builds)
    yield
    _active_builds.remove(builds)
    cleanup_neo4j(builds)
    cleanup_e2e(kingbase_engine)


_active_builds: list[list[int]] = []


@pytest.fixture(autouse=True)
def _ticket_outbox_port():
    register_ticket_outbox_port()
    yield
    register_ticket_outbox_port()


@pytest.fixture
def db(sessionmaker_):
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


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


def _item(key: str, alert_type: str, db_key: str, *, recovery: bool = False,
          late: bool = False, at: str | None = None) -> dict:
    return {
        "delivery_key": key,
        "alert_type": alert_type,
        "occurred_at": at or (SYMPTOM_AT if alert_type != "db_connections_high"
                              else ANCHOR_AT).isoformat(),
        "source_timezone": "Asia/Shanghai",
        "environment": "TESTE2E",
        "asset_ref": {"instance": db_key},
        "is_recovery": recovery,
        "late_flag": late,
        "labels": {"severity": "critical"},
    }


def _post(ingest: TestClient, items: list[dict]) -> None:
    r = ingest.post("/ingest/alerts", json={"items": items})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["accepted"] == len(items), r.text


def _episodes(db, source_id: int) -> list[dict]:
    rows = db.execute(
        text("SELECT episode_id, alert_type, status, trigger_count, jitter_count, "
             "incident_id, open_key, recovery_deadline_at FROM alert_episode "
             "WHERE source_id = :s ORDER BY episode_id"),
        {"s": source_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def _diagnose(db, env: dict, iid: int) -> dict:
    """提交并直调执行一次诊断，返回 run DTO。"""
    sub = DiagnosisService().submit_diagnosis(
        db, incident_id=iid, rule_version_id=env["rule"].rule_version_id,
        window=window_for(env["metric_base"] or
                          __import__("datetime").datetime.now(__import__("datetime").UTC),
                          300, env["asset_id"]),
        trigger="AUTO")
    db.commit()
    outcome = execute_job(db, sub["job_id"], worker_id="TESTE2E-worker")
    assert outcome in ("SUCCEEDED", "PARTIAL"), outcome
    db.commit()
    return DiagnosisService().get_run(db, sub["run_id"])


def _merge() -> int:
    return episode_merge()


# ---------------------------------------------------------------------------
# ① 两个服务报错、共享库无异常（§15.3 必测行 1）
# ---------------------------------------------------------------------------

def test_s1_two_service_errors_shared_db_no_evidence(db):
    env = build_e2e_env(db, with_metric_samples=False, with_topology=True)
    source = env["source"]
    ingest = _ingest_client(source.source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [_item(f"TESTE2E-1a-{uid()}", "service_error", k),
                   _item(f"TESTE2E-1b-{uid()}", "db_acquire_timeout", k)])
    _merge()

    eps = _episodes(db, source.source_id)
    assert len(eps) == 2
    iids = {e["incident_id"] for e in eps}
    assert len(iids) == 1  # 同拓扑簇（共享库 asset_ref）→ 同一事件
    iid = iids.pop()
    roles = dict(db.execute(text(
        "SELECT alert_episode_id, role FROM incident_alert WHERE incident_id = :i"),
        {"i": iid}).fetchall())
    assert sorted(roles.values()) == ["ANCHOR", "SYMPTOM"]
    # 共享库自身无告警：无 db_connections_high 发作
    assert all(e["alert_type"] != "db_connections_high" for e in eps)

    run = _diagnose(db, env, iid)
    # 库无异常证据 → 指标 UNKNOWN → 根因待查；不建单
    assert run["result"]["verdict"] == "UNKNOWN"
    assert run["result"]["intents"] == []
    unknown_sources = {m["source"] for m in run["missing_evidence"]}
    assert "metric" in unknown_sources
    # 库被列为待核查：候选带库资产 或 缺失证据明示（拓扑缺席 → missing）
    topo_rows = db.execute(text(
        "SELECT count(*) FROM evidence WHERE run_id = :r AND kind = 'TOPOLOGY' "
        "AND content_json::text LIKE '%topology_path%'"), {"r": run["run_id"]}).scalar()
    assert topo_rows >= 1 or any(
        c.get("asset_id") == env["asset_id"] for c in run["candidates"])
    assert run["evidence_completeness"] == "PARTIAL"


# ---------------------------------------------------------------------------
# ② 数据库异常 + 三个依赖服务（anchor+3 symptom 归并计数）
# ---------------------------------------------------------------------------

def test_s2_db_anchor_plus_three_symptoms(db):
    env = build_e2e_env(db)
    source = env["source"]
    ingest = _ingest_client(source.source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [
        _item(f"TESTE2E-2a1-{uid()}", "db_connections_high", k),
        _item(f"TESTE2E-2a2-{uid()}", "db_connections_high", k),  # 同指纹重复触发
        _item(f"TESTE2E-2s1-{uid()}", "db_acquire_timeout", k),
        _item(f"TESTE2E-2s2-{uid()}", "service_error", k),
        _item(f"TESTE2E-2s3-{uid()}", "app_latency_high", k),
    ])
    _merge()

    eps = _episodes(db, source.source_id)
    assert len(eps) == 4  # anchor 1 + symptom 3（同指纹归并计数）
    anchor = next(e for e in eps if e["alert_type"] == "db_connections_high")
    assert anchor["trigger_count"] == 2
    symptoms = [e for e in eps if e["alert_type"] != "db_connections_high"]
    assert [e["trigger_count"] for e in symptoms] == [1, 1, 1]
    iids = {e["incident_id"] for e in eps}
    assert len(iids) == 1
    iid = iids.pop()
    roles = dict(db.execute(text(
        "SELECT alert_episode_id, role FROM incident_alert WHERE incident_id = :i"),
        {"i": iid}).fetchall())
    assert sum(1 for v in roles.values() if v == "ANCHOR") == 1
    assert sum(1 for v in roles.values() if v == "SYMPTOM") == 3

    run = _diagnose(db, env, iid)
    assert run["status"] == "SUCCEEDED" and run["status_verdict"] == "SUSPECTED"
    assert run["result"]["intents"][0]["type"] == "create_ticket"
    db.commit()
    assert db.execute(text(
        "SELECT count(*) FROM work_order WHERE incident_id = :i AND purpose = 'CREATE'"),
        {"i": iid}).scalar() == 1  # 同一事件仅一张主单


# ---------------------------------------------------------------------------
# ③ 重复投递 10 次并发（同 delivery_key 只处理一次）
# ---------------------------------------------------------------------------

def test_s3_duplicate_delivery_10_concurrent(db, sessionmaker_):
    env = build_e2e_env(db)
    source = env["source"]
    key = f"TESTE2E-dup-{uid()}"
    item = _item(key, "db_connections_high", env["topo"]["db_external_key"])

    def _worker(_: int) -> tuple[str, int, int]:
        s = sessionmaker_()
        try:
            src = s.get(AlertSource, source.source_id)
            result = AlertService().receive_batch(
                src, [item], request_id=f"TESTE2E-req-{uid()}")
            return ("ok", int(result["accepted"]), int(result["duplicate"]))
        except Exception as exc:  # noqa: BLE001 — D-1 修复后并发败者必须是 DUPLICATE 幂等回执
            raise AssertionError(f"并发败者抛异常（应为 DUPLICATE 回执）: {exc!r}") from exc
        finally:
            s.rollback()
            s.close()

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_worker, range(10)))
    accepted = sum(r[1] for r in results)
    duplicates = sum(r[2] for r in results)
    assert accepted == 1  # 并发去重：只生效一次
    assert duplicates == 9  # 并发败者全部为 DUPLICATE 语义回执（不再容忍 500/异常）
    # 败者回执留痕：alert_receive_log 中 DUPLICATE 计 9、ACCEPTED 计 1
    log_counts = dict(db.execute(text(
        "SELECT result, count(*) FROM alert_receive_log WHERE delivery_key = :k "
        "GROUP BY result"), {"k": key}).fetchall())
    assert log_counts.get("ACCEPTED") == 1 and log_counts.get("DUPLICATE") == 9
    # 缺陷 D-1 已修复：并发败者经 SAVEPOINT 捕获 ux_alert_delivery_key 冲突后
    # 转 DUPLICATE 幂等回执，与单线程去重口径一致。

    counts = db.execute(text(
        "SELECT (SELECT count(*) FROM alert_delivery WHERE source_id = :s AND "
        "delivery_key = :k), (SELECT count(*) FROM delivery_processing dp "
        "JOIN alert_delivery ad ON ad.delivery_id = dp.delivery_id "
        "WHERE ad.source_id = :s AND ad.delivery_key = :k)"),
        {"s": source.source_id, "k": key}).first()
    assert counts[0] == 1 and counts[1] == 1

    _merge()
    eps = _episodes(db, source.source_id)
    assert len(eps) == 1 and eps[0]["trigger_count"] == 1  # 同次投递只归并一次
    iid = eps[0]["incident_id"]
    run = _diagnose(db, env, iid)
    db.commit()
    assert run["result"]["intents"][0].get("ticket", {}).get("created") is True
    assert db.execute(text(
        "SELECT count(*) FROM work_order WHERE incident_id = :i AND purpose = 'CREATE'"),
        {"i": iid}).scalar() == 1  # 同一事件至同一目的端仅一张主单


# ---------------------------------------------------------------------------
# ④ 恢复后复发与迟到（窗内 jitter+1；窗外新发作；迟到 evidence_revision+1）
# ---------------------------------------------------------------------------

def _er(db, iid: int) -> int:
    return int(db.execute(text(
        "SELECT evidence_revision FROM incident WHERE incident_id = :i"),
        {"i": iid}).scalar() or 0)


def test_s4_recovery_refire_and_late_evidence(db):
    env = build_e2e_env(db)
    source = env["source"]
    ingest = _ingest_client(source.source_token)
    k = env["topo"]["db_external_key"]
    anchor_key = f"TESTE2E-4a-{uid()}"

    _post(ingest, [_item(anchor_key, "db_connections_high", k)])
    _merge()
    ep0 = _episodes(db, source.source_id)[0]
    iid_old = ep0["incident_id"]

    # 恢复 → RECOVERY_PENDING
    _post(ingest, [_item(f"TESTE2E-4r1-{uid()}", "db_connections_high", k, recovery=True)])
    _merge()
    assert _episodes(db, source.source_id)[0]["status"] == "RECOVERY_PENDING"

    # 窗内复发 → jitter+1
    _post(ingest, [_item(f"TESTE2E-4f1-{uid()}", "db_connections_high", k)])
    _merge()
    ep = _episodes(db, source.source_id)[0]
    assert ep["status"] == "OPEN" and ep["jitter_count"] == 1

    # 再次恢复，确认窗满 → RECOVERED
    _post(ingest, [_item(f"TESTE2E-4r2-{uid()}", "db_connections_high", k, recovery=True)])
    _merge()
    db.execute(text("UPDATE alert_episode SET recovery_deadline_at = now() - interval '1s' "
                    "WHERE episode_id = :e"), {"e": ep0["episode_id"]})
    db.commit()
    assert episode_recovery_confirm_scan() >= 1
    assert _episodes(db, source.source_id)[0]["status"] == "RECOVERED"

    # 窗外复发 → 新发作 + 新事件
    _post(ingest, [_item(f"TESTE2E-4f2-{uid()}", "db_connections_high", k)])
    _merge()
    eps = _episodes(db, source.source_id)
    assert len(eps) == 2
    old = next(e for e in eps if e["episode_id"] == ep0["episode_id"])
    new = next(e for e in eps if e["episode_id"] != ep0["episode_id"])
    assert old["status"] == "RECOVERED" and old["trigger_count"] == 2  # 窗内复发计数递增
    assert new["status"] == "OPEN" and new["incident_id"] not in (None, iid_old)
    iid_new = new["incident_id"]

    # 迟到证据：归并置 PENDING 标记轮 → 重算标记 → evidence_revision+1
    #（D-2 已修复：HTTP ingest AlertItemIn 已补 late_flag/backfill_flag 字段）
    er0 = _er(db, iid_new)
    late_key = f"TESTE2E-4late-{uid()}"

    @transactional()
    def _ingest_late() -> None:
        from backend.shared.persistence.base import current_session

        src = current_session().get(AlertSource, source.source_id)
        AlertService().receive_batch(
            src, [_item(late_key, "db_connections_high", k, late=True)],
            request_id=f"TESTE2E-req-{uid()}")

    _ingest_late()
    _merge()
    dp = db.execute(text(
        "SELECT dp.processing_state, dp.last_error FROM delivery_processing dp "
        "JOIN alert_delivery ad ON ad.delivery_id = dp.delivery_id "
        "WHERE ad.delivery_key = :k"), {"k": late_key}).first()
    assert dp[0] == "PENDING" and dp[1] == "LATE_EVIDENCE_RECOMPUTE"
    _merge()  # 标记轮
    dp = db.execute(text(
        "SELECT dp.processing_state, dp.last_error FROM delivery_processing dp "
        "JOIN alert_delivery ad ON ad.delivery_id = dp.delivery_id "
        "WHERE ad.delivery_key = :k"), {"k": late_key}).first()
    assert dp[0] == "DONE" and dp[1] is None
    assert _er(db, iid_new) == er0 + 1


def test_s4b_late_flag_http_ingest_entry(db):
    """D-2：HTTP 入口 late_flag=true 透传 → delivery.late_flag 落库，
    归并后置 PENDING 重算标记 → 标记轮完成 → evidence_revision+1（05 §2）。"""
    env = build_e2e_env(db)
    source = env["source"]
    ingest = _ingest_client(source.source_token)
    k = env["topo"]["db_external_key"]

    # 先建立活跃事件
    _post(ingest, [_item(f"TESTE2E-4ba-{uid()}", "db_connections_high", k)])
    _merge()
    iid = _episodes(db, source.source_id)[0]["incident_id"]

    # HTTP 入口投递 late_flag=true（07 §2.4 字段）
    late_key = f"TESTE2E-4blate-{uid()}"
    r = ingest.post("/ingest/alerts", json={"items": [
        _item(late_key, "db_connections_high", k, late=True)]})
    assert r.status_code == 200 and r.json()["data"]["accepted"] == 1
    flags = db.execute(text(
        "SELECT late_flag, backfill_flag FROM alert_delivery WHERE delivery_key = :k"),
        {"k": late_key}).first()
    assert flags[0] is True and flags[1] is False  # 透传落库，backfill 默认 False

    er0 = _er(db, iid)
    _merge()
    dp = db.execute(text(
        "SELECT dp.processing_state, dp.last_error FROM delivery_processing dp "
        "JOIN alert_delivery ad ON ad.delivery_id = dp.delivery_id "
        "WHERE ad.delivery_key = :k"), {"k": late_key}).first()
    assert dp[0] == "PENDING" and dp[1] == "LATE_EVIDENCE_RECOMPUTE"
    _merge()  # 标记轮
    dp = db.execute(text(
        "SELECT dp.processing_state, dp.last_error FROM delivery_processing dp "
        "JOIN alert_delivery ad ON ad.delivery_id = dp.delivery_id "
        "WHERE ad.delivery_key = :k"), {"k": late_key}).first()
    assert dp[0] == "DONE" and dp[1] is None
    assert _er(db, iid) == er0 + 1  # 迟到证据触发事件重算标记


# ---------------------------------------------------------------------------
# ⑤ 两个业务同时超时（不同 fingerprint 保持独立事件）
# ---------------------------------------------------------------------------

def test_s5_two_businesses_independent(db):
    env = build_e2e_env(db)
    source = env["source"]
    ingest = _ingest_client(source.source_token)
    # 两个业务各自的库资产引用（不同 fingerprint 簇）
    key_a = env["topo"]["db_external_key"]
    key_b = key_a + "-biz-b"
    _post(ingest, [_item(f"TESTE2E-5a-{uid()}", "db_acquire_timeout", key_a),
                   _item(f"TESTE2E-5b-{uid()}", "db_acquire_timeout", key_b)])
    _merge()
    eps = _episodes(db, source.source_id)
    assert len(eps) == 2
    iids = [e["incident_id"] for e in eps]
    assert None not in iids and iids[0] != iids[1]  # 保持独立
    assert all(db.execute(text(
        "SELECT role FROM incident_alert WHERE alert_episode_id = :e"),
        {"e": e["episode_id"]}).scalar() == "ANCHOR" for e in eps)


# ---------------------------------------------------------------------------
# ⑥ 模型网关不可用 / 图库不可用 / worker 中断后恢复
# ---------------------------------------------------------------------------

def test_s6a_no_model_gateway_dependency(db, monkeypatch):
    from backend.settings import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", None, raising=False)
    assert get_settings().llm_base_url is None  # 模型网关不可用（不配置）

    env = build_e2e_env(db)
    ingest = _ingest_client(env["source"].source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [_item(f"TESTE2E-6a-{uid()}", "db_connections_high", k),
                   _item(f"TESTE2E-6b-{uid()}", "db_acquire_timeout", k)])
    _merge()
    iid = _episodes(db, env["source"].source_id)[0]["incident_id"]
    run = _diagnose(db, env, iid)  # 规则路径：诊断不依赖 LLM 仍完成
    assert run["status"] == "SUCCEEDED" and run["status_verdict"] == "SUSPECTED"
    assert run["result"]["intents"][0]["type"] == "create_ticket"
    db.commit()
    assert db.execute(text(
        "SELECT count(*) FROM work_order WHERE incident_id = :i AND purpose = 'CREATE'"),
        {"i": iid}).scalar() == 1  # 模型故障不阻断规则建单


def test_s6b_graph_unavailable_topology_missing(db, monkeypatch):
    """图库不可用（引擎查询即失败）→ 拓扑证据缺席 → missing 登记，不阻断诊断。"""
    from backend.core.modules.diagnosis import orchestrator
    from backend.core.modules.diagnosis.adapter import DiagnosisEvidenceAdapter

    class _GraphDown(DiagnosisEvidenceAdapter):
        def _engine_or_default(self):
            raise ApiError("TOP-1002", details={"reason": "graph_unavailable"})

    monkeypatch.setattr(orchestrator, "DiagnosisEvidenceAdapter", _GraphDown)
    env = build_e2e_env(db, with_topology=True)  # 规则声明拓扑证据
    ingest = _ingest_client(env["source"].source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [_item(f"TESTE2E-6c-{uid()}", "db_connections_high", k),
                   _item(f"TESTE2E-6d-{uid()}", "db_acquire_timeout", k)])
    _merge()
    iid = _episodes(db, env["source"].source_id)[0]["incident_id"]
    run = _diagnose(db, env, iid)
    # 图库不可用 → 拓扑证据缺席 → missing 登记，不升级判定、不阻断诊断
    assert run["status"] == "SUCCEEDED"
    assert run["evidence_completeness"] == "PARTIAL"
    missing = {m["source"] for m in run["missing_evidence"]}
    assert "topology_path" in missing
    assert run["impact"]["unknown"]
    topo_missing = db.execute(text(
        "SELECT count(*) FROM evidence WHERE run_id = :r AND kind = 'TOPOLOGY' "
        "AND content_json::text LIKE '%topology_path%'"), {"r": run["run_id"]}).scalar()
    assert topo_missing >= 1
    # 拓扑缺席降级证据等级（MEDIUM）→ 不建单（UNKNOWN 绝不建单口径保持）
    assert not any(i.get("ticket") for i in run["result"]["intents"]) or \
        run["result"]["verdict"] != "TRUE"


def test_s6b2_topology_evidence_persisted_and_replayed(db):
    """图库可用：拓扑路径落 evidence（边按真实方向），回放只读快照还原同一路径。"""
    env = build_e2e_env(db, with_topology=True)
    ingest = _ingest_client(env["source"].source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [_item(f"TESTE2E-6e-{uid()}", "db_connections_high", k),
                   _item(f"TESTE2E-6f-{uid()}", "db_acquire_timeout", k)])
    _merge()
    iid = _episodes(db, env["source"].source_id)[0]["incident_id"]
    run = _diagnose(db, env, iid)

    assert run["status"] == "SUCCEEDED"
    assert run["evidence_completeness"] == "COMPLETE"
    assert "topology_path" not in {m["source"] for m in run["missing_evidence"]}
    rows = db.execute(text(
        "SELECT content_json FROM evidence WHERE run_id = :r AND kind = 'TOPOLOGY'"),
        {"r": run["run_id"]}).fetchall()
    edges = [c["edges"] for (c,) in rows if c.get("edges")]
    assert edges, rows  # 拓扑证据已落库
    edge = edges[0][0]
    assert edge["relationship"] == "DEPENDS_ON"
    assert edge["to_asset"] == env["asset_id"]   # Application --DEPENDS_ON--> DatabaseInstance
    assert edge["depth"] == 1

    rep = DiagnosisService().replay_historical(db, run["run_id"])
    assert rep["topology"]["path"] == edges[0], rep["topology"]
    assert rep["topology"]["missing"] is None


def test_s6c_worker_interrupt_and_recover(db):
    """diag job 失租（worker 中断）→ lease_recover → 重投重跑成功。"""
    env = build_e2e_env(db)
    ingest = _ingest_client(env["source"].source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [_item(f"TESTE2E-6e-{uid()}", "db_connections_high", k)])
    _merge()
    iid = _episodes(db, env["source"].source_id)[0]["incident_id"]

    sub = DiagnosisService().submit_diagnosis(
        db, incident_id=iid, rule_version_id=env["rule"].rule_version_id,
        window=window_for(env["metric_base"], 300, env["asset_id"]), trigger="AUTO")
    db.commit()
    # 模拟 worker 中断：job 已 RUNNING 且租约过期
    db.execute(text(
        "UPDATE job SET status = 'RUNNING', execution_token = "
        "coalesce(execution_token, 0) + 1, lease_until = now() - interval '1 hour' "
        "WHERE job_id = :j"), {"j": sub["job_id"]})
    db.commit()
    recovered = recover_lost_leases(db)
    db.commit()
    assert any(r["job_id"] == sub["job_id"] and r["to"] == "PENDING" for r in recovered)
    assert db.execute(text("SELECT status FROM job WHERE job_id = :j"),
                      {"j": sub["job_id"]}).scalar() == "PENDING"

    # 新 worker 重投重跑成功
    assert execute_job(db, sub["job_id"], worker_id="TESTE2E-worker-2") == "SUCCEEDED"
    run = DiagnosisService().get_run(db, sub["run_id"])
    assert run["status"] == "SUCCEEDED" and run["status_verdict"] == "SUSPECTED"


# ===========================================================================
# M1-E2E-03 故障注入
# ===========================================================================

def _setup_open_diagnosis(db) -> tuple[dict, int, dict]:
    """环境 + 告警 + 归并 + 提交诊断（未执行）；返回 (env, iid, submit)。"""
    env = build_e2e_env(db)
    ingest = _ingest_client(env["source"].source_token)
    k = env["topo"]["db_external_key"]
    _post(ingest, [_item(f"TESTE2E-fi-{uid()}", "db_connections_high", k),
                   _item(f"TESTE2E-fi2-{uid()}", "db_acquire_timeout", k)])
    _merge()
    iid = _episodes(db, env["source"].source_id)[0]["incident_id"]
    sub = DiagnosisService().submit_diagnosis(
        db, incident_id=iid, rule_version_id=env["rule"].rule_version_id,
        window=window_for(env["metric_base"], 300, env["asset_id"]), trigger="AUTO")
    db.commit()
    return env, iid, sub


def test_fi1_lease_expired_then_rerun_success(db):
    """① worker 租约过期：lease_recover → PENDING → 重跑成功（终态正确）。"""
    env, iid, sub = _setup_open_diagnosis(db)
    db.execute(text(
        "UPDATE job SET status = 'RUNNING', execution_token = 7, "
        "lease_until = now() - interval '1 hour' WHERE job_id = :j"),
        {"j": sub["job_id"]})
    db.commit()
    recovered = recover_lost_leases(db)
    db.commit()
    assert any(r["job_id"] == sub["job_id"] and r["to"] == "PENDING" for r in recovered)
    job = db.execute(text("SELECT status, attempts FROM job WHERE job_id = :j"),
                     {"j": sub["job_id"]}).first()
    assert job[0] == "PENDING"
    assert execute_job(db, sub["job_id"], worker_id="TESTE2E-worker-fi") == "SUCCEEDED"
    run = DiagnosisService().get_run(db, sub["run_id"])
    assert run["status"] == "SUCCEEDED"
    assert db.execute(text("SELECT status FROM job WHERE job_id = :j"),
                      {"j": sub["job_id"]}).scalar() == "SUCCEEDED"


def test_fi1b_lease_budget_exhausted_then_new_version(db):
    """① 预算耗尽分支：recover → FAILED + run FAILED；重提交开新版本重跑成功。"""
    from backend.core.engines.task.engine import TaskEngine
    from backend.core.modules.diagnosis.orchestrator import mark_failed_for_job

    env, iid, sub = _setup_open_diagnosis(db)
    db.execute(text(
        "UPDATE job SET status = 'RUNNING', execution_token = 7, attempts = max_attempts, "
        "lease_until = now() - interval '1 hour' WHERE job_id = :j"),
        {"j": sub["job_id"]})
    db.commit()
    recovered = recover_lost_leases(db)
    db.commit()
    assert any(r["job_id"] == sub["job_id"] and r["to"] == "FAILED" for r in recovered)
    mark_failed_for_job(db, sub["job_id"], "lease_lost_budget_exhausted")
    db.commit()
    assert DiagnosisService().get_run(db, sub["run_id"])["status"] == "FAILED"

    # 重新提交 → 复用三分支 NEW（FAILED 不复用）→ 新版本重跑成功
    sub2 = DiagnosisService().submit_diagnosis(
        db, incident_id=iid, rule_version_id=env["rule"].rule_version_id,
        window=window_for(env["metric_base"], 300, env["asset_id"]), trigger="AUTO")
    db.commit()
    assert sub2["reused"] is False and sub2["branch"] == "NEW"
    assert sub2["version"] == sub["version"] + 1
    assert execute_job(db, sub2["job_id"], worker_id="TESTE2E-worker-fi") == "SUCCEEDED"
    assert DiagnosisService().get_run(db, sub2["run_id"])["status"] == "SUCCEEDED"
    _ = TaskEngine  # 引用完整性（迁移守卫口径同 06 §13.1）


def test_fi2_release_activate_failure_ready_residual(db, monkeypatch):
    """② 图谱构建成功但 release.activate 前置失败 → 指针不动，READY 残留不影响线上。"""
    from backend.core.modules.release import service as release_svc
    from backend.core.modules.release.service import ReleaseService
    from backend.core.modules.topology.service import TopologyService

    env = build_e2e_env(db)  # v1 已发布（active_build_id = env build）
    v1_build = env["topo"]["build_id"]
    v1_release = env["topo"]["release_id"]

    built = TopologyService().import_assets_yaml(
        __import__("tests.e2e_m1_common", fromlist=["TOPO_YAML_TMPL"]).TOPO_YAML_TMPL.format(
            u=uid()),
        publish=False, operator="pytest-e2e")
    _active_builds[-1].append(int(built["build_id"]))
    assert built["status"] == "READY"
    ref = str(built["build_id"])
    rel = ReleaseService().create_release("GRAPH", ref, {"build_id": built["build_id"]},
                                          operator="pytest-e2e")

    def _boom(*a, **k):  # noqa: ANN002, ANN003 — 指针切换前审计写失败注入
        raise RuntimeError("TESTE2E release activate injected failure")

    monkeypatch.setattr(release_svc, "record", _boom)
    with pytest.raises(RuntimeError):
        ReleaseService().activate("GRAPH", ref, rel["release_id"], operator="pytest-e2e")

    # 事务回滚：新 release 仍 READY，指针仍指 v1，active_build_id 不受影响
    assert ReleaseService().get_release(rel["release_id"])["status"] == "READY"
    assert ReleaseService().active_release_id("GRAPH", str(v1_build)) == v1_release
    active = TopologyService().active_topology()
    assert active["active_build_id"] == v1_build
    # READY 残留（孤儿批次）不产生任何指针
    assert ReleaseService().active_release_id("GRAPH", ref) is None
    _ = OutboxEngine  # 保持公共引擎引用口径（本用例不涉及 outbox）


def test_fi3_metric_purged_replay_with_saved_evidence(db):
    """③ 指标历史清理后回放：已存证据快照重现结论（或明确标注缺失）。"""
    env, iid, sub = _setup_open_diagnosis(db)
    assert execute_job(db, sub["job_id"], worker_id="TESTE2E-worker-fi") == "SUCCEEDED"
    original = DiagnosisService().get_run(db, sub["run_id"])
    assert original["status"] == "SUCCEEDED" and original["result"]["verdict"] == "TRUE"

    # 清理指标历史（metric_sample 行全删）
    db.execute(text("DELETE FROM metric_sample WHERE metric_id = :m"),
               {"m": env["metric"].metric_id})
    db.commit()

    rep = DiagnosisService().replay_historical(db, sub["run_id"])
    db.commit()
    assert rep["mode"] == "historical"
    assert rep["original_verdict"] == "TRUE"
    assert rep["replay_verdict"] == "TRUE"          # 用已存证据重现
    assert rep["verdict_changed"] is False
    assert rep["replay_status_verdict"] == "SUSPECTED"
    assert rep["missing_in_replay"] == []
