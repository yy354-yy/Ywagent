"""M1-DG 单测（真金仓，前缀 TESTDG 清理；metric 数据自造 TESTDG 真实行）。

覆盖任务卡：指纹稳定与七要素变化、复用三分支、编排成功事实卡 DTO、
PARTIAL（缺证据）、FAILED+崩溃置 FAILED（DG-07）、回放差异、大对象 MinIO、
端点权限（diagnosis:read）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.core.api.v1.router import api_v1_router
from backend.core.modules.diagnosis.fingerprint import (
    compute_fingerprint,
    evidence_snapshot_hash,
)
from backend.core.modules.diagnosis.models import AnalysisRun, Evidence
from backend.core.modules.diagnosis.orchestrator import execute_job, mark_failed_for_job
from backend.core.modules.diagnosis.service import DiagnosisService
from backend.core.modules.incident.models import Incident
from backend.core.modules.rule_mgmt.models import RuleVersion
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext

pytestmark = pytest.mark.usefixtures("kingbase_engine")

ASSET_ID = 990_001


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
def incident(db) -> Incident:
    tag = _tag()
    inc = Incident(
        public_id=f"TESTDG{tag}", biz_no=f"TESTDG-{tag}",
        title="TESTDG 诊断事件", status="ACTIVE", evidence_revision=3,
        created_by="pytest-m1dg",
    )
    db.add(inc)
    db.commit()
    return inc


@pytest.fixture
def rule_version(db):
    tag = _tag()
    rv = RuleVersion(
        rule_set_id=_new_rule_set(db), version=1,
        code=f"TESTDG_RULE_{tag}", status="PUBLISHED",
        body_json=_body(f"TESTDG_RULE_{tag}", f"TESTDG.metric.{tag}"),
        created_by="pytest-m1dg",
    )
    db.add(rv)
    db.commit()
    return rv


def _new_rule_set(db) -> int:
    """每个规则版本独立 rule_set（UX(rule_set_id, version) 约束）。"""
    from backend.core.modules.rule_mgmt.models import RuleSet

    rs = RuleSet(name=f"TESTDG-ruleset-{_tag()}", created_by="pytest-m1dg")
    db.add(rs)
    db.commit()
    return rs.rule_set_id


def _body(code: str, metric_name: str, *, extra_metric: str | None = None,
          threshold: float = 90.0) -> dict:
    conds = [{"metric": metric_name, "operator": "gte", "value": threshold,
              "duration_s": 300, "min_coverage_ratio": 0.8, "max_sample_gap_s": 90}]
    if extra_metric:
        conds.append({"metric": extra_metric, "operator": "gte", "value": 1.0,
                      "duration_s": 0, "min_coverage_ratio": 0.0,
                      "max_sample_gap_s": 3600})
    return {
        "code": code, "version": 1, "enabled": True,
        "trigger": {"event_type": "db_connections_high"},
        "conditions": {"all": conds},
        "time": {"basis": "occurred_at", "min_delay_s": 0, "max_delay_s": 300},
        "exclusions": ["maintenance_window", "asset_disabled"],
        "evidence": {"required": ["anchor_alert", "symptom_alert"],
                     "supporting": ["connection_pool_wait"]},
        "conclusion": {"code": "TESTDG_CONNECTION_PRESSURE", "severity": "high"},
        "actions": [{"type": "create_ticket", "policy": "TESTDG_policy"}],
    }


def _metric_def(db, name: str):
    from backend.core.modules.metric.models import MetricDefinition

    md = MetricDefinition(
        name=name, unit="percent", sample_period_s=60,
        source_type="CONNECTOR", aggregation="AVG", missing_policy="UNKNOWN",
        created_by="pytest-m1dg",
    )
    db.add(md)
    db.commit()
    return md


def _retarget_rule(db, rule_version, metric_name: str, extra_metric: str | None = None) -> None:
    """测试辅助：把规则体条件指到实际造数的指标名（版本不可变性仅约束生产路径）。"""
    conds = rule_version.body_json["conditions"]["all"]
    conds[0]["metric"] = metric_name
    if extra_metric:
        conds[1]["metric"] = extra_metric
    rule_version.body_json = dict(rule_version.body_json)
    from sqlalchemy.orm.attributes import flag_modified

    flag_modified(rule_version, "body_json")
    db.commit()


def _ingest_metric(db, metric_id: int, count: int, value: float = 95.0) -> datetime:
    """自造真实 metric_sample 行（TESTDG 真实行，conftest 按 TESTDG 清理）。"""
    from backend.core.modules.metric.service import MetricService

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=count)
    samples = [{
        "metric_id": metric_id, "asset_id": ASSET_ID,
        "ts": base + timedelta(minutes=i),
        "value": value, "source_batch": f"TESTDG-b-{uuid.uuid4().hex[:8]}",
    } for i in range(count)]
    n = MetricService().ingest_samples(db, samples)
    db.commit()
    assert n == count
    return base


def _window(base: datetime, minutes: int) -> dict:
    return {"start": base.isoformat(), "end": (base + timedelta(minutes=minutes)).isoformat(),
            "asset_id": ASSET_ID}


def _submit(db, incident, rule_version_id, window, trigger="MANUAL") -> dict:
    svc = DiagnosisService()

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return svc.submit_diagnosis(current_session(), incident_id=incident.incident_id,
                                    rule_version_id=rule_version_id, window=window,
                                    trigger=trigger)

    return _run()


def _execute(db, job_id: int) -> str:
    return execute_job(db, job_id, worker_id="TESTDG-worker")


# ---------------------------------------------------------------- DG-02 指纹

def test_fingerprint_stable_and_sensitive() -> None:
    kw = {"incident_id": 1, "incident_revision": 3, "rule_version_id": 7,
          "rule_set_version": 2, "evidence_snapshot_hash": "abc",
          "metric_window": {"start": "2026-01-01T00:00:00+00:00",
                            "end": "2026-01-01T01:00:00+00:00", "asset_id": 1},
          "executor_version": "diag-exec-1.0.0"}
    fp1 = compute_fingerprint(**kw)
    fp2 = compute_fingerprint(**kw)
    assert fp1 == fp2 and len(fp1) == 64
    # 七要素任一变化 → 指纹必变
    for key, val in (
        ("incident_id", 2), ("incident_revision", 4), ("rule_version_id", 8),
        ("rule_set_version", 3), ("evidence_snapshot_hash", "xyz"),
        ("metric_window", {**kw["metric_window"], "asset_id": 2}),
        ("executor_version", "diag-exec-2.0.0"),
    ):
        assert compute_fingerprint(**{**kw, key: val}) != fp1, key
    assert evidence_snapshot_hash({"a": 1, "b": 2}) == evidence_snapshot_hash(
        {"b": 2, "a": 1})  # 规范化：键序无关


# ---------------------------------------------------------------- DG-02 复用三分支

def test_reuse_branch_running_returns_original(db, incident, rule_version) -> None:
    base = datetime.now(UTC) - timedelta(hours=1)
    md = _metric_def(db, f"TESTDG.metric.{_tag()}")
    _retarget_rule(db, rule_version, md.name)
    win = _window(base, 30)
    r1 = _submit(db, incident, rule_version.rule_version_id, win)
    assert r1["reused"] is False and r1["branch"] == "NEW"
    r2 = _submit(db, incident, rule_version.rule_version_id, win)
    assert r2["reused"] is True and r2["branch"] == "RUNNING"
    assert r2["run_id"] == r1["run_id"] and r2["job_id"] == r1["job_id"]


def test_reuse_branch_succeeded(db, incident, rule_version) -> None:
    md = _metric_def(db, f"TESTDG.metric.{_tag()}")
    _retarget_rule(db, rule_version, md.name)
    base = _ingest_metric(db, md.metric_id, 12)
    win = _window(base, 12)
    r1 = _submit(db, incident, rule_version.rule_version_id, win)
    assert _execute(db, r1["job_id"]) == "SUCCEEDED"
    r2 = _submit(db, incident, rule_version.rule_version_id, win)
    assert r2["reused"] is True and r2["branch"] == "SUCCEEDED"
    assert r2["run_id"] == r1["run_id"]


def test_reuse_branch_failed_creates_new(db, incident, rule_version) -> None:
    base = datetime.now(UTC) - timedelta(hours=1)
    win = _window(base, 30)
    r1 = _submit(db, incident, rule_version.rule_version_id, win)

    @transactional()
    def _fail() -> None:
        from backend.shared.persistence.base import current_session

        mark_failed_for_job(current_session(), r1["job_id"], "TESTDG crash")
        current_session().execute(
            text("UPDATE public.job SET status = 'FAILED', idempotency_key = NULL "
                 "WHERE job_id = :jid"), {"jid": r1["job_id"]})

    _fail()
    r2 = _submit(db, incident, rule_version.rule_version_id, win)
    assert r2["reused"] is False and r2["branch"] == "NEW"
    assert r2["run_id"] != r1["run_id"] and r2["version"] == r1["version"] + 1


# ---------------------------------------------------------------- DG-03 编排成功

def test_orchestration_success_and_factcard(db, incident, rule_version) -> None:
    md = _metric_def(db, f"TESTDG.metric.{_tag()}")
    _retarget_rule(db, rule_version, md.name)
    base = _ingest_metric(db, md.metric_id, 12)
    r = _submit(db, incident, rule_version.rule_version_id, _window(base, 12))
    assert _execute(db, r["job_id"]) == "SUCCEEDED"

    svc = DiagnosisService()
    run = svc.get_run(db, r["run_id"])
    assert run["status"] == "SUCCEEDED"
    assert run["status_verdict"] == "SUSPECTED"          # TRUE + HIGH → SUSPECTED
    assert run["evidence_completeness"] == "COMPLETE"
    assert run["active_key"] == run["input_fingerprint"]  # 成功保留激活键
    assert run["result"]["intents"][0]["type"] == "create_ticket"
    # M4-55 起工单域下线：历史 create_ticket 动作跳过并留痕，诊断主链路不受影响
    intent = run["result"]["intents"][0]
    assert intent.get("run_id") == r["run_id"]
    assert intent["result"]["status"] == "SKIPPED"
    assert intent["result"]["reason"] == "TICKET_DOMAIN_DISABLED"

    card = svc.build_fact_card(db, r["run_id"])["fact_card"]
    assert card["incident"]["id"] == incident.public_id
    assert card["root_cause_status"]["conclusion"] == "SUSPECTED"
    assert card["impact"]["observed"] == ["TESTDG_CONNECTION_PRESSURE"]
    assert card["metrics"][0]["metric_code"] == md.name
    assert card["metrics"][0]["value"] is not None

    # 证据行 + 规则引用证据
    evs = svc.list_evidence(db, r["run_id"])
    kinds = {e["kind"] for e in evs}
    assert {"METRIC", "RULE"} <= kinds
    assert [e["evidence_code"] for e in evs] == [f"E{i + 1:02d}" for i in range(len(evs))]


def test_partial_missing_evidence(db, incident, rule_version_factory=None) -> None:
    """缺 pool_wait_time 类证据：未登记指标 → PARTIAL + DATASOURCE_NOT_CONFIGURED。"""
    tag = _tag()
    metric_name = f"TESTDG.metric.{tag}"
    missing_metric = f"TESTDG.metric.missing_{tag}"  # 不造样本 → 未登记
    rv = RuleVersion(
        rule_set_id=_new_rule_set(db), version=1,
        code=f"TESTDG_RULE_{tag}", status="PUBLISHED",
        body_json=_body(f"TESTDG_RULE_{tag}", metric_name, extra_metric=missing_metric),
        created_by="pytest-m1dg",
    )
    db.add(rv)
    db.commit()
    inc = Incident(public_id=f"TESTDG{tag}x", biz_no=f"TESTDG-{tag}x",
                   title="TESTDG PARTIAL", status="ACTIVE", evidence_revision=1,
                   created_by="pytest-m1dg")
    db.add(inc)
    db.commit()
    md = _metric_def(db, metric_name)
    base = _ingest_metric(db, md.metric_id, 12)

    r = _submit(db, inc, rv.rule_version_id, _window(base, 12))
    assert _execute(db, r["job_id"]) == "PARTIAL"

    run = DiagnosisService().get_run(db, r["run_id"])
    assert run["status"] == "PARTIAL"
    assert run["partial_reusable"] is True  # 未登记 = 持久性缺失 → 可复用
    srcs = {u["source"]: u["reason"] for u in run["unavailable_sources"]}
    assert srcs[f"metric:{missing_metric}"] == "DATASOURCE_NOT_CONFIGURED"
    assert run["evidence_completeness"] == "PARTIAL"
    assert run["active_key"] == run["input_fingerprint"]  # 可复用 PARTIAL 保留激活键
    # 复用分支：可复用 PARTIAL 命中原 run
    r2 = _submit(db, inc, rv.rule_version_id, _window(base, 12))
    assert r2["reused"] is True and r2["branch"] == "PARTIAL_REUSABLE"


# ---------------------------------------------------------------- DG-07 FAILED/崩溃

def test_engine_failure_marks_run_failed(db, incident, rule_version, monkeypatch) -> None:
    base = datetime.now(UTC) - timedelta(hours=1)
    r = _submit(db, incident, rule_version.rule_version_id, _window(base, 30))

    from backend.core.modules.diagnosis import orchestrator as orch

    def _boom(session, run):
        raise RuntimeError("TESTDG engine boom")

    monkeypatch.setattr(orch, "_run_diagnosis", _boom)
    assert _execute(db, r["job_id"]) == "FAILED"

    run = db.get(AnalysisRun, r["run_id"])
    job = db.execute(text("SELECT status, error_summary FROM job WHERE job_id = :j"),
                     {"j": r["job_id"]}).first()
    assert run.status == "FAILED" and run.active_key is None
    assert "TESTDG engine boom" in (run.error_summary or "")
    assert job.status == "FAILED"


def test_dg07_same_transaction_run_failed_with_job(db, incident, rule_version) -> None:
    """DG-07：job 失租终态与 run FAILED 同事务（worker fail 路径实现口径）。"""
    from backend.core.engines.task.engine import TaskEngine

    base = datetime.now(UTC) - timedelta(hours=1)
    r = _submit(db, incident, rule_version.rule_version_id, _window(base, 30))

    @transactional()
    def _crash() -> None:
        from backend.shared.persistence.base import current_session

        session = current_session()
        # 模拟 worker 崩溃后失租：job 已 RUNNING 且租约过期
        session.execute(
            text("UPDATE job SET status = 'RUNNING', execution_token = 7, "
                 "lease_until = now() - interval '1 hour', attempts = max_attempts "
                 "WHERE job_id = :jid"), {"jid": r["job_id"]})
        engine = TaskEngine(session)
        engine.fail(r["job_id"], 7, "lease_lost_budget_exhausted", retryable=False)
        mark_failed_for_job(session, r["job_id"], "lease_lost_budget_exhausted")

    _crash()
    run = db.get(AnalysisRun, r["run_id"])
    assert run.status == "FAILED" and run.active_key is None
    job_status = db.execute(text("SELECT status FROM job WHERE job_id = :j"),
                            {"j": r["job_id"]}).scalar()
    assert job_status == "FAILED"


# ---------------------------------------------------------------- DG-05 回放

def test_replay_historical_diff(db, incident, rule_version) -> None:
    md = _metric_def(db, f"TESTDG.metric.{_tag()}")
    _retarget_rule(db, rule_version, md.name)
    base = _ingest_metric(db, md.metric_id, 12)
    r = _submit(db, incident, rule_version.rule_version_id, _window(base, 12))
    _execute(db, r["job_id"])
    svc = DiagnosisService()

    rep = svc.replay_historical(db, r["run_id"])
    assert rep["mode"] == "historical"
    assert rep["replay_verdict"] == "TRUE"
    assert rep["verdict_changed"] is False
    assert rep["replay_status_verdict"] == "SUSPECTED"

    # 指标历史被清理（快照缺 points）→ UNKNOWN + 缺失标注 + 差异
    from sqlalchemy.orm.attributes import flag_modified

    for ev in db.execute(
        select(Evidence).where(Evidence.run_id == r["run_id"], Evidence.kind == "METRIC")
    ).scalars():
        content = dict(ev.content_json or {})
        content.pop("points", None)
        ev.content_json = content
        flag_modified(ev, "content_json")
    db.commit()
    rep2 = svc.replay_historical(db, r["run_id"])
    assert rep2["replay_verdict"] == "UNKNOWN"
    assert rep2["verdict_changed"] is True
    assert rep2["missing_in_replay"]


def test_replay_requires_saved_evidence(db, incident, rule_version) -> None:
    base = datetime.now(UTC) - timedelta(hours=1)
    r = _submit(db, incident, rule_version.rule_version_id, _window(base, 30))
    with pytest.raises(ApiError) as ei:
        DiagnosisService().replay_historical(db, r["run_id"])
    assert ei.value.code == "DG-1004"


# ---------------------------------------------------------------- 大对象 MinIO

def test_big_object_to_minio(db, incident, monkeypatch) -> None:
    monkeypatch.setenv("OPS_MINIO_ENDPOINT", "192.168.27.129:19000")
    monkeypatch.setenv("OPS_MINIO_ACCESS_KEY", "ywops")
    monkeypatch.setenv("OPS_MINIO_SECRET_KEY", "ywops-minio-2026")
    monkeypatch.setenv("OPS_MINIO_BUCKET", "ops-artifacts")
    try:
        from backend.core.infrastructure.minio.client import ArtifactStore

        store = ArtifactStore()
        store.ensure_bucket()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"MinIO 不可达，跳过大对象用例: {exc}")

    tag = _tag()
    metric_name = f"TESTDG.metric.{tag}"
    md = _metric_def(db, metric_name)
    base = _ingest_metric(db, md.metric_id, 300, value=95.0)  # ~5h，>8KB
    rv = RuleVersion(
        rule_set_id=_new_rule_set(db), version=1,
        code=f"TESTDG_RULE_{tag}", status="PUBLISHED",
        body_json=_body(f"TESTDG_RULE_{tag}", metric_name),
        created_by="pytest-m1dg",
    )
    db.add(rv)
    db.commit()
    inc = Incident(public_id=f"TESTDG{tag}b", biz_no=f"TESTDG-{tag}b",
                   title="TESTDG big object", status="ACTIVE", evidence_revision=1,
                   created_by="pytest-m1dg")
    db.add(inc)
    db.commit()
    r = _submit(db, inc, rv.rule_version_id, _window(base, 300))
    assert _execute(db, r["job_id"]) == "SUCCEEDED"

    ev = db.execute(text("SELECT evidence_code, blob_key, content_json FROM public.evidence "
                         "WHERE run_id = :r AND kind = 'METRIC'"),
                    {"r": r["run_id"]}).first()
    assert ev.blob_key, "超 8KB 指标序列应入 MinIO"
    assert ev.content_json.get("truncated") is True
    raw = store.get_bytes(ev.blob_key)
    assert len(raw) > 8 * 1024
    assert b'"points"' in raw


# ---------------------------------------------------------------- DG-06 端点

READ_CODES = frozenset({"diagnosis:read"})
NO_CODES = frozenset()


def _client(monkeypatch, codes: frozenset) -> TestClient:
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990201, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990201, username="TESTDG-op", permission_codes=codes),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


def test_endpoints_and_permission(db, incident, rule_version, monkeypatch) -> None:
    md = _metric_def(db, f"TESTDG.metric.{_tag()}")
    _retarget_rule(db, rule_version, md.name)
    base = _ingest_metric(db, md.metric_id, 12)
    r = _submit(db, incident, rule_version.rule_version_id, _window(base, 12))
    _execute(db, r["job_id"])

    headers = {"Authorization": "Bearer t"}
    ok = _client(monkeypatch, READ_CODES)
    lst = ok.get(f"/api/v1/incidents/{incident.incident_id}/analyses", headers=headers)
    assert lst.status_code == 200
    items = lst.json()["data"]["items"]
    assert any(i["run_id"] == r["run_id"] for i in items)
    assert any("reused_of_run_id" in i and "superseded_by_run_id" in i for i in items)

    detail = ok.get(f"/api/v1/analyses/{r['run_id']}", headers=headers)
    assert detail.status_code == 200 and detail.json()["data"]["status"] == "SUCCEEDED"

    ev = ok.get(f"/api/v1/analyses/{r['run_id']}/evidence", headers=headers)
    assert ev.status_code == 200 and ev.json()["data"]["items"]

    card = ok.get(f"/api/v1/analyses/{r['run_id']}/factcard", headers=headers)
    assert card.status_code == 200
    fc = card.json()["fact_card"]
    assert fc["incident"]["id"] == incident.public_id
    assert fc["root_cause_status"]["conclusion"] == "SUSPECTED"
    assert "metrics" in fc and "intents" in fc and "impact" in fc

    replay = ok.post(f"/api/v1/analyses/{r['run_id']}/replays", json={}, headers=headers)
    assert replay.status_code == 200 and replay.json()["data"]["mode"] == "historical"

    # 无 diagnosis:read → AUTH-1403（403）
    denied = _client(monkeypatch, NO_CODES)
    for path in (f"/api/v1/analyses/{r['run_id']}",
                 f"/api/v1/analyses/{r['run_id']}/evidence",
                 f"/api/v1/analyses/{r['run_id']}/factcard"):
        resp = denied.get(path, headers=headers)
        assert resp.status_code == 403, path
    assert denied.get(f"/api/v1/incidents/{incident.incident_id}/analyses",
                      headers=headers).status_code == 403
