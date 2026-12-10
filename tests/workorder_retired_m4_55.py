"""M1-WO 单测（真金仓，前缀 TESTWO 清理；诊断链路 TESTWO 造 incident+run）。

注意：M1-WO-02 接线后，诊断编排（execute_job）在事务内自动执行 create_ticket
意图——主单在诊断成功时即已创建；显式 execute_intent 对既有主单转 APPEND。
并发首建用例用「诊断期 policy 不存在（登记 dispatch_error）+ 两线程手动执行
有效 policy」构造真正的主单竞争。

覆盖任务卡：并发 execute_intent 两线程只建一张主单（SAVEPOINT 复用转追加）、
第 N 版 APPEND 一次、同键重复投递去重、CLOSE 关单、状态机全边+非法+CAS、
tickets 端点权限、reviews→工单联动冒烟。
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.router import api_v1_router
from backend.core.engines.task.outbox import OutboxEngine
from backend.core.modules.diagnosis.orchestrator import execute_job
from backend.core.modules.diagnosis.service import DiagnosisService
from backend.core.modules.disposition.service import DispositionService, execute_intent
from backend.core.modules.incident.models import Incident
from backend.core.modules.incident.service import IncidentService
from backend.core.modules.rule_mgmt.models import RuleVersion
from backend.core.modules.ticket.models import TicketTarget
from backend.core.modules.ticket.service import (
    ST_CLOSED,
    ST_CREATED,
    ST_CANCELED,
    ST_PENDING_ASSIGN,
    ST_PROCESSING,
    ST_RESOLVED,
    WorkOrderService,
    register_ticket_outbox_port,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext

pytestmark = pytest.mark.usefixtures("kingbase_engine")

ASSET_ID = 990_101


@pytest.fixture(autouse=True)
def _ticket_outbox_port():
    """每例重注册 TICKET 端口（test_task_engine 等会覆写全局 _ports，不复原）。"""
    register_ticket_outbox_port()
    yield
    register_ticket_outbox_port()


def _tag() -> str:
    return uuid.uuid4().hex[:10]


# ---------------------------------------------------------------- 夹具

@pytest.fixture
def db(sessionmaker_):
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception as exc:  # noqa: BLE001
        print(f"test session rollback skipped: {exc}")
    s.close()


@pytest.fixture
def ticket_target(db) -> TicketTarget:
    t = TicketTarget(target_code=f"TESTWO-{_tag()}", name="TESTWO 内置工单目标",
                     channel="BUILTIN", params_json={"severity": "HIGH"},
                     enabled=True, created_by="pytest-m1wo")
    db.add(t)
    db.commit()
    return t


@pytest.fixture
def incident(db) -> Incident:
    tag = _tag()
    inc = Incident(public_id=f"TESTWO{tag}", biz_no=f"TESTWO-{tag}",
                   title="TESTWO 工单事件", status="ACTIVE", evidence_revision=3,
                   created_by="pytest-m1wo")
    db.add(inc)
    db.commit()
    return inc


def _new_rule_set(db) -> int:
    from backend.core.modules.rule_mgmt.models import RuleSet

    rs = RuleSet(name=f"TESTWO-ruleset-{_tag()}", created_by="pytest-m1wo")
    db.add(rs)
    db.commit()
    return rs.rule_set_id


def _body(code: str, metric_name: str, policy: str) -> dict:
    return {
        "code": code, "version": 1, "enabled": True,
        "trigger": {"event_type": "db_connections_high"},
        "conditions": {"all": [{"metric": metric_name, "operator": "gte",
                                "value": 90.0, "duration_s": 300,
                                "min_coverage_ratio": 0.8, "max_sample_gap_s": 90}]},
        "time": {"basis": "occurred_at", "min_delay_s": 0, "max_delay_s": 300},
        "exclusions": [],
        "evidence": {"required": ["anchor_alert"], "supporting": []},
        "conclusion": {"code": "TESTWO_PRESSURE", "severity": "high"},
        "actions": [{"type": "create_ticket", "policy": policy}],
    }


def _metric_def(db, name: str):
    from backend.core.modules.metric.models import MetricDefinition

    md = MetricDefinition(name=name, unit="percent", sample_period_s=60,
                          source_type="CONNECTOR", aggregation="AVG",
                          missing_policy="UNKNOWN", created_by="pytest-m1wo")
    db.add(md)
    db.commit()
    return md


def _ingest_metric(db, metric_id: int, count: int) -> datetime:
    from backend.core.modules.metric.service import MetricService

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=count)
    samples = [{
        "metric_id": metric_id, "asset_id": ASSET_ID,
        "ts": base + timedelta(minutes=i), "value": 95.0,
        "source_batch": f"TESTWO-b-{uuid.uuid4().hex[:8]}",
    } for i in range(count)]
    assert MetricService().ingest_samples(db, samples) == count
    db.commit()
    return base


def _run_diagnosis(db, incident: Incident, policy: str) -> dict:
    """提交并执行一次诊断（成功路径）。policy 指向有效目标时主单随之自动创建。"""
    tag = _tag()
    metric_name = f"TESTWO.metric.{tag}"
    md = _metric_def(db, metric_name)
    base = _ingest_metric(db, md.metric_id, 12)
    rv = RuleVersion(rule_set_id=_new_rule_set(db), version=1,
                     code=f"TESTWO_RULE_{tag}", status="PUBLISHED",
                     body_json=_body(f"TESTWO_RULE_{tag}", metric_name, policy),
                     created_by="pytest-m1wo")
    db.add(rv)
    db.commit()
    win = {"start": base.isoformat(), "end": (base + timedelta(minutes=12)).isoformat(),
           "asset_id": ASSET_ID}
    r = DiagnosisService().submit_diagnosis(
        db, incident_id=incident.incident_id,
        rule_version_id=rv.rule_version_id, window=win, trigger="MANUAL")
    assert execute_job(db, r["job_id"], worker_id="TESTWO-worker") == "SUCCEEDED"
    run = DiagnosisService().get_run(db, r["run_id"])
    intent = run["result"]["intents"][0]
    assert intent["type"] == "create_ticket"
    return {"run_id": r["run_id"], "version": run["version"], "intent": intent}


def _intent_for(run: dict, policy: str) -> dict:
    return {"type": "create_ticket", "policy": policy,
            "conclusion_code": "TESTWO_PRESSURE", "run_id": run["run_id"],
            "asset_id": ASSET_ID}


def _dispatch(db, outbox_id: int) -> str:
    return OutboxEngine(db).dispatch(outbox_id, worker_id="TESTWO-dispatch")


def _order_count(db, incident_id: int) -> int:
    return int(db.execute(
        text("SELECT count(*) FROM public.work_order "
             "WHERE incident_id = :iid AND purpose = 'CREATE'"),
        {"iid": incident_id}).scalar())


def _create_key(db, incident: Incident, target_code: str) -> str:
    return f"CREATE:{incident.biz_no}:{target_code}:CREATE"


def _outbox_id_by_key(db, key: str) -> int:
    return int(db.execute(text("SELECT outbox_id FROM outbox WHERE operation_key = :k"),
                          {"k": key}).scalar_one())


def _main_order(db, incident_id: int) -> dict:
    row = db.execute(
        text("SELECT work_order_id, public_id, biz_no, status, revision, "
             "analysis_version, payload_json, title, severity "
             "FROM public.work_order WHERE incident_id = :iid AND purpose = 'CREATE'"),
        {"iid": incident_id},
    ).mappings().one()
    return dict(row)


# ---------------------------------------------------------------- WO-02 建单

def test_diagnosis_creates_main_order_and_dispatch(db, incident, ticket_target) -> None:
    """诊断成功自动建单（编排接线）：主单+CREATE 流水+outbox；dispatch 回写 PENDING_ASSIGN。"""
    run = _run_diagnosis(db, incident, ticket_target.target_code)
    assert run["intent"].get("ticket", {}).get("created") is True
    db.commit()
    assert _order_count(db, incident.incident_id) == 1

    order = _main_order(db, incident.incident_id)
    assert order["status"] == ST_CREATED
    assert order["biz_no"].startswith("TCK-")
    assert order["analysis_version"] == run["version"]
    assert order["payload_json"]["review_entry"]["incident_id"] == incident.incident_id

    upd = db.execute(text("SELECT operation, operation_key FROM public.work_order_update "
                          "WHERE work_order_id = :oid"),
                     {"oid": order["work_order_id"]}).first()
    assert upd[0] == "CREATE"
    assert upd[1] == _create_key(db, incident, ticket_target.target_code)

    # BUILTIN dispatch 确认 → 主单回写 PENDING_ASSIGN（WO-03）
    oid = _outbox_id_by_key(db, _create_key(db, incident, ticket_target.target_code))
    assert _dispatch(db, oid) == "CONFIRMED"
    st = db.execute(text("SELECT status FROM public.work_order "
                         "WHERE work_order_id = :oid"),
                    {"oid": order["work_order_id"]}).scalar()
    assert st == ST_PENDING_ASSIGN

    # 同键重复 dispatch：无 PENDING 可领（幂等空操作）
    assert _dispatch(db, oid) == "NOT_CLAIMED"


def test_concurrent_execute_intent_single_main_order(db, incident, ticket_target) -> None:
    """并发 execute_intent 两线程：主单唯一键裁决，只建一张主单（冲突方转 APPEND）。

    诊断期 policy 指向不存在目标（dispatch_error 留痕、不建单），再由两线程携带
    有效 policy 并发执行 → 真正竞争主单唯一键。
    """
    run = _run_diagnosis(db, incident, f"TESTWO-NONE-{_tag()}")
    assert "dispatch_error" in run["intent"]  # 建单失败留痕，诊断终态不受影响
    intent = _intent_for(run, ticket_target.target_code)

    def _worker(_: int) -> dict:
        from backend.shared.persistence import base as pbase

        s = pbase._default_sessionmaker()
        try:
            result = execute_intent(intent, s)
            s.commit()  # 真实竞争：提交后唯一键裁决才生效（未提交互等会被回滚解阻塞）
            return result
        finally:
            s.rollback()
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_worker, [0, 1]))
    db.commit()

    created = [r for r in results if r["created"]]
    assert len(created) == 1
    assert any(r["created"] is False and r.get("appended") for r in results)
    assert _order_count(db, incident.incident_id) == 1
    appends = db.execute(text(
        "SELECT count(*) FROM public.work_order_update WHERE operation = 'APPEND' "
        "AND operation_key = :k"),
        {"k": (f"APPEND:{incident.biz_no}:{ticket_target.target_code}:CREATE:"
               f"analysis_v{run['version']}")}).scalar()
    assert int(appends) == 1


def test_append_once_per_analysis_version(db, incident, ticket_target) -> None:
    """第 N 版只追加一次：同 analysis_version 重试幂等，新版本新增 APPEND。"""
    run1 = _run_diagnosis(db, incident, ticket_target.target_code)  # 主单已建
    r1 = execute_intent(_intent_for(run1, ticket_target.target_code), db)
    r1b = execute_intent(_intent_for(run1, ticket_target.target_code), db)
    assert r1["created"] is False and r1["appended"] is True
    assert r1b["created"] is False and r1b["appended"] is False  # analysis_v1 已追加

    run2 = _run_diagnosis(db, incident, ticket_target.target_code)  # v2 指纹不同
    # 编排自动追加 analysis_v2（主单已存在 → 复用追加）
    assert run2["intent"].get("ticket", {}).get("appended") is True
    r2 = execute_intent(_intent_for(run2, ticket_target.target_code), db)
    assert r2["created"] is False and r2["appended"] is False  # v2 已追加过（幂等）
    db.commit()
    assert _order_count(db, incident.incident_id) == 1
    n = db.execute(text("SELECT count(*) FROM public.work_order_update "
                        "WHERE work_order_id = :oid AND operation = 'APPEND'"),
                   {"oid": r1["work_order_id"]}).scalar()
    assert int(n) == 2  # analysis_v1 + analysis_v2 各一次

    # APPEND 同键重复 enqueue 是空操作
    key = f"APPEND:{incident.biz_no}:{ticket_target.target_code}:CREATE:analysis_v{run2['version']}"
    again = OutboxEngine(db).enqueue("TICKET", key, r1["biz_no"], {}, session=db)
    assert again is None


# ---------------------------------------------------------------- WO-03 投递

def test_close_flow(db, incident, ticket_target) -> None:
    _run_diagnosis(db, incident, ticket_target.target_code)
    db.commit()
    order = _main_order(db, incident.incident_id)
    oid = order["work_order_id"]
    svc = WorkOrderService()
    o = svc.apply_transition(db, oid, ST_PENDING_ASSIGN, actor="TESTWO")
    o = svc.apply_transition(db, oid, ST_PROCESSING, actor="TESTWO")
    o = svc.apply_transition(db, oid, ST_RESOLVED, actor="TESTWO")
    rev = o.revision
    o = svc.apply_transition(db, oid, ST_CLOSED, expected_revision=rev, actor="TESTWO")
    db.commit()
    assert o.status == ST_CLOSED and o.closed_at is not None
    # CLOSE outbox 键 + dispatch 幂等回写
    close_rows = db.execute(text(
        "SELECT outbox_id, operation_key FROM outbox WHERE operation_key LIKE "
        "'CLOSE:%' AND destination = :biz"), {"biz": order["biz_no"]}).fetchall()
    assert len(close_rows) == 1
    assert close_rows[0][1].endswith(f"rev{o.revision}")
    assert _dispatch(db, close_rows[0][0]) == "CONFIRMED"
    # 重复 dispatch（无行可领）不改变终态
    assert _dispatch(db, close_rows[0][0]) == "NOT_CLAIMED"
    assert db.execute(text("SELECT status FROM public.work_order "
                           "WHERE work_order_id = :oid"), {"oid": oid}).scalar() == ST_CLOSED


# ---------------------------------------------------------------- WO-04 状态机

def test_state_machine_all_edges_and_invalid(db, incident, ticket_target) -> None:
    _run_diagnosis(db, incident, ticket_target.target_code)
    db.commit()
    order = _main_order(db, incident.incident_id)
    oid = order["work_order_id"]
    svc = WorkOrderService()

    # 全边：CREATED→PENDING_ASSIGN→PROCESSING→RESOLVED→CLOSED→PROCESSING(复开)
    chain = [ST_PENDING_ASSIGN, ST_PROCESSING, ST_RESOLVED, ST_CLOSED, ST_PROCESSING]
    rev = None
    for target in chain:
        o = svc.apply_transition(db, oid, target, expected_revision=rev, actor="TESTWO")
        rev = o.revision
    assert o.status == ST_PROCESSING

    # CAS 冲突
    with pytest.raises(ApiError) as ei:
        svc.apply_transition(db, oid, ST_RESOLVED, expected_revision=rev - 1,
                             actor="TESTWO")
    assert ei.value.code == "COMMON-1409"

    # 任意→CANCELED 守卫（无外部受理）放行
    o = svc.apply_transition(db, oid, ST_CANCELED, expected_revision=rev, actor="TESTWO")
    assert o.status == ST_CANCELED

    # CANCELED 终态：任何迁移 WO-1004
    with pytest.raises(ApiError) as ei3:
        svc.apply_transition(db, oid, ST_PROCESSING, actor="TESTWO")
    assert ei3.value.code == "WO-1004"


def test_state_machine_invalid_transitions(db, incident, ticket_target) -> None:
    """非法迁移：CREATED 直达 RESOLVED / CLOSED / CANCELED 以外终态均 WO-1004。"""
    _run_diagnosis(db, incident, ticket_target.target_code)
    db.commit()
    svc = WorkOrderService()
    oid = _main_order(db, incident.incident_id)["work_order_id"]
    for to in (ST_RESOLVED, ST_CLOSED):
        with pytest.raises(ApiError) as ei:
            svc.apply_transition(db, oid, to, actor="TESTWO")
        assert ei.value.code == "WO-1004"


# ---------------------------------------------------------------- 端点与联动

READ_CODES = frozenset({"ticket:read"})
WRITE_CODES = frozenset({"ticket:read", "ticket:write", "ticket:close"})
NO_CODES = frozenset()


def _client(monkeypatch, codes: frozenset) -> TestClient:
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990301, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990301, username="TESTWO-op", permission_codes=codes),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


def test_ticket_endpoints(db, incident, ticket_target, monkeypatch) -> None:
    _run_diagnosis(db, incident, ticket_target.target_code)
    db.commit()
    order = _main_order(db, incident.incident_id)
    oid = order["work_order_id"]
    headers = {"Authorization": "Bearer t"}
    ok = _client(monkeypatch, WRITE_CODES)

    lst = ok.get("/api/v1/tickets", params={"incident_id": incident.incident_id},
                 headers=headers)
    assert lst.status_code == 200
    assert any(i["work_order_id"] == oid for i in lst.json()["data"])

    detail = ok.get(f"/api/v1/tickets/{oid}", headers=headers)
    assert detail.status_code == 200
    d = detail.json()["data"]
    assert d["status"] == ST_CREATED and d["target_code"] == ticket_target.target_code
    assert d["updates"][0]["operation"] == "CREATE"

    rev = d["revision"]
    st = ok.post(f"/api/v1/tickets/{oid}/status",
                 json={"to": ST_PENDING_ASSIGN, "expected_revision": rev},
                 headers=headers)
    assert st.status_code == 200 and st.json()["data"]["status"] == ST_PENDING_ASSIGN

    # CAS 冲突 409
    st2 = ok.post(f"/api/v1/tickets/{oid}/status",
                  json={"to": ST_PROCESSING, "expected_revision": rev},
                  headers=headers)
    assert st2.status_code == 409

    ap = ok.post(f"/api/v1/tickets/{oid}/append",
                 json={"analysis_version": 99, "payload": {"note": "TESTWO"}},
                 headers=headers)
    assert ap.status_code == 200 and ap.json()["data"]["appended"] is True

    # 无 ticket:write → 403；无 ticket:read → 403
    ro = _client(monkeypatch, READ_CODES)
    assert ro.post(f"/api/v1/tickets/{oid}/status",
                   json={"to": ST_PROCESSING, "expected_revision": rev + 1},
                   headers=headers).status_code == 403
    denied = _client(monkeypatch, NO_CODES)
    assert denied.get(f"/api/v1/tickets/{oid}", headers=headers).status_code == 403


def test_close_endpoint_and_review_linkage(db, incident, ticket_target, monkeypatch) -> None:
    """reviews→工单联动冒烟：诊断建单 → 流转到 RESOLVED → ticket:close 关单；事实卡带工单。"""
    _run_diagnosis(db, incident, ticket_target.target_code)
    db.commit()
    order = _main_order(db, incident.incident_id)
    oid = order["work_order_id"]
    headers = {"Authorization": "Bearer t"}
    ok = _client(monkeypatch, WRITE_CODES)

    rev = order["revision"]
    for to in (ST_PENDING_ASSIGN, ST_PROCESSING, ST_RESOLVED):
        rev = ok.post(f"/api/v1/tickets/{oid}/status",
                      json={"to": to, "expected_revision": rev},
                      headers=headers).json()["data"]["revision"]

    # 人工复核（事件域）留痕后关单冒烟
    @transactional()
    def _review() -> None:
        from backend.shared.persistence.base import current_session

        IncidentService().submit_review(
            current_session(), incident.incident_id, reviewer="TESTWO-op",
            actual_root_cause="TESTWO_PRESSURE", basis="fact-card",
            disposal_result="ticket-created", expected_revision=1)

    _review()
    closed = ok.post(f"/api/v1/tickets/{oid}/close",
                     json={"to": "CLOSED", "expected_revision": rev}, headers=headers)
    assert closed.status_code == 200
    assert closed.json()["data"]["status"] == ST_CLOSED
    db.commit()

    # 事实卡 tickets 区出现本单
    runs = DiagnosisService().list_incident_runs(db, incident.incident_id)
    card = DiagnosisService().build_fact_card(db, runs[0]["run_id"])["fact_card"]
    assert any(t["biz_no"] == order["biz_no"] for t in card["tickets"])
