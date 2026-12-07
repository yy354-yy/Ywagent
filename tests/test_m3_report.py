"""M3-09 六项报表口径（连真金仓；前缀 TESTRPT / pytest-m3rpt）。

覆盖 03 §18 六项口径：根因分布、规则命中频次（重算不放大）、
已复核判准率（覆盖率/分母为零）、漏判（场景×版本）、MTTR（均值/P95/未恢复）、
通知降噪率（重试不计分母）；另含时间窗/停用/未知口径错误、Redis 缓存接线、
REST 全链路、迁移结构与六项种子。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from backend.core.api.v1.report import router as report_router
from backend.core.modules.report import cache as report_cache
from backend.core.modules.report.service import REPORT_CODES, ReportService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m3rpt"
BIZ = f"TESTRPT-biz-{uuid.uuid4().hex[:8]}"
ENV = f"TESTRPT-env-{uuid.uuid4().hex[:8]}"


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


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


def _mk_rule(session, label: str) -> tuple[int, str]:
    code = f"TESTRPT_{label}_{_suffix().upper()}"
    rs = session.execute(text(
        "INSERT INTO rule_set (name, description, created_by, updated_by) "
        "VALUES (:n, 'TESTRPT', :by, :by) RETURNING rule_set_id"
    ), {"n": f"TESTRPT-SET-{_suffix()}", "by": OPERATOR}).scalar_one()
    rv = session.execute(text(
        "INSERT INTO rule_version (rule_set_id, version, code, body_json, status, "
        "created_by, updated_by) VALUES (:rs, 1, :c, '{}'::json, 'PUBLISHED', :by, :by) "
        "RETURNING rule_version_id"
    ), {"rs": rs, "c": code, "by": OPERATOR}).scalar_one()
    return int(rv), code


def _mk_incident(session, *, created_at: datetime, review_status: str = "PENDING",
                 business: str = BIZ, environment: str = ENV,
                 first_alert_at: datetime | None = None,
                 recovered_at: datetime | None = None) -> int:
    return int(session.execute(text(
        "INSERT INTO incident (public_id, biz_no, status, review_status, business, "
        "environment, title, first_alert_at, recovered_at, created_at, created_by, updated_by) "
        "VALUES (:p, :b, 'ACTIVE', :rs, :biz, :env, 'TESTRPT incident', :fa, :ra, :ca, :by, :by) "
        "RETURNING incident_id"
    ), {
        "p": f"TESTRPT{uuid.uuid4().hex[:16]}",
        "b": f"TESTRPT-{uuid.uuid4().hex[:12]}",
        "rs": review_status, "biz": business, "env": environment,
        "fa": first_alert_at, "ra": recovered_at, "ca": created_at, "by": OPERATOR,
    }).scalar_one())


def _mk_review(session, incident_id: int, cause_code: str | None) -> None:
    session.execute(text(
        "INSERT INTO review_record (incident_id, reviewer, actual_root_cause, cause_code, "
        "expected_revision, created_at, created_by) "
        "VALUES (:iid, :rv, 'TESTRPT root cause', :cc, 1, :ca, :by)"
    ), {"iid": incident_id, "rv": OPERATOR, "cc": cause_code,
        "ca": datetime.now(UTC), "by": OPERATOR})


def _mk_run(session, *, incident_id: int, rule_version_id: int, version: int,
            conclusion_code: str | None, status: str = "SUCCEEDED",
            created_at: datetime | None = None) -> int:
    result = "{}" if conclusion_code is None else \
        '{"conclusion_code": "%s"}' % conclusion_code
    return int(session.execute(text(
        "INSERT INTO analysis_run (public_id, incident_id, rule_version_id, version, "
        "trigger, status, input_fingerprint, result_json, created_at, created_by, updated_by) "
        "VALUES (:p, :iid, :rv, :v, 'MANUAL', :st, :fp, CAST(:res AS JSON), :ca, :by, :by) "
        "RETURNING run_id"
    ), {
        "p": f"TESTRPT{uuid.uuid4().hex[:16]}", "iid": incident_id,
        "rv": rule_version_id, "v": version, "st": status,
        "fp": uuid.uuid4().hex, "res": result,
        "ca": created_at or datetime.now(UTC), "by": OPERATOR,
    }).scalar_one())


def _mk_episode(session, *, first: datetime, triggers: int, business: str = BIZ,
                environment: str = ENV) -> int:
    asset_id = session.execute(text(
        "INSERT INTO asset (public_id, asset_type, name, environment, business, "
        "source_type, external_key, status, created_by, updated_by) "
        "VALUES (:p, 'Host', :n, :e, :b, 'TESTRPT', :k, 'ACTIVE', :by, :by) "
        "RETURNING asset_id"
    ), {"p": f"TESTRPT{uuid.uuid4().hex[:16]}", "n": f"TESTRPT-host-{_suffix()}",
        "e": environment, "b": business, "k": f"TESTRPT-{_suffix()}",
        "by": OPERATOR}).scalar_one()
    return int(session.execute(text(
        "INSERT INTO alert_episode (public_id, source_id, fingerprint, asset_id, alert_type, "
        "environment, first_triggered_at, last_triggered_at, trigger_count, created_by, updated_by) "
        "VALUES (:p, 1, :fp, :aid, 'cpu_high', :env, :f, :f, :tc, :by, :by) "
        "RETURNING episode_id"
    ), {"p": f"TESTRPT{uuid.uuid4().hex[:16]}", "fp": uuid.uuid4().hex, "aid": asset_id,
        "env": environment, "f": first, "tc": triggers, "by": OPERATOR}).scalar_one())


def _seed(session) -> dict:
    """构造一份可手工验算的样本（窗口 = 2026-01-01T00:00Z ± ）。"""
    t0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    r1, c1 = _mk_rule(session, "R1")
    r2, c2 = _mk_rule(session, "R2")

    i1 = _mk_incident(session, created_at=t0, review_status="REVIEWED",
                      first_alert_at=t0, recovered_at=t0 + timedelta(seconds=100))
    _mk_review(session, i1, "rc_a")
    _mk_run(session, incident_id=i1, rule_version_id=r1, version=1, conclusion_code="rc_a",
            created_at=t0)
    _mk_run(session, incident_id=i1, rule_version_id=r1, version=2, conclusion_code="rc_a",
            created_at=t0)
    _mk_run(session, incident_id=i1, rule_version_id=r2, version=3, conclusion_code="rc_a",
            created_at=t0)

    i2 = _mk_incident(session, created_at=t0 + timedelta(minutes=1),
                      review_status="REVIEWED", first_alert_at=t0 + timedelta(minutes=1))
    _mk_review(session, i2, "rc_b")
    _mk_run(session, incident_id=i2, rule_version_id=r1, version=1, conclusion_code="rc_a",
            created_at=t0 + timedelta(minutes=1))
    _mk_run(session, incident_id=i2, rule_version_id=r2, version=2, conclusion_code="rc_b",
            status="FAILED", created_at=t0 + timedelta(minutes=1))

    i3 = _mk_incident(session, created_at=t0 + timedelta(minutes=2),
                      review_status="REVIEWED", first_alert_at=t0 + timedelta(minutes=2))
    _mk_review(session, i3, "rc_c")

    i4 = _mk_incident(session, created_at=t0 + timedelta(minutes=3), review_status="PENDING")

    i5 = _mk_incident(session, created_at=t0 + timedelta(minutes=4),
                      review_status="REVIEWED", first_alert_at=t0 + timedelta(minutes=4))
    _mk_review(session, i5, "rc_a")
    _mk_run(session, incident_id=i5, rule_version_id=r1, version=1, conclusion_code="NORMAL",
            created_at=t0 + timedelta(minutes=4))

    i6 = _mk_incident(session, created_at=t0 + timedelta(minutes=5),
                      review_status="REVIEWED", first_alert_at=t0 + timedelta(minutes=5),
                      recovered_at=t0 + timedelta(minutes=5, seconds=200))
    _mk_review(session, i6, "rc_a")
    _mk_run(session, incident_id=i6, rule_version_id=r1, version=1, conclusion_code="rc_a",
            created_at=t0 + timedelta(minutes=5))

    i7 = _mk_incident(session, created_at=t0 + timedelta(minutes=6),
                      review_status="REVIEWED")
    _mk_review(session, i7, "net+cpu")

    # 窗口外事件（不应计入）
    _mk_incident(session, created_at=t0 - timedelta(days=2), review_status="REVIEWED")
    # 其它业务（scope 过滤用）
    _mk_incident(session, created_at=t0 + timedelta(minutes=7), review_status="REVIEWED",
                 business="TESTRPT-other")

    _mk_episode(session, first=t0, triggers=5)
    _mk_episode(session, first=t0 + timedelta(minutes=1), triggers=1)
    _mk_episode(session, first=t0 + timedelta(minutes=2), triggers=1)
    _mk_episode(session, first=t0 - timedelta(days=2), triggers=9)
    _mk_episode(session, first=t0 + timedelta(minutes=3), triggers=4, business="TESTRPT-other")

    session.commit()
    return {"t0": t0, "r1": r1, "c1": c1, "r2": r2, "c2": c2,
            "incidents": [i1, i2, i3, i4, i5, i6, i7]}


def _compute(code: str, *, t0: datetime, business: str | None = BIZ,
             use_cache: bool = False, perm_version: int = 901) -> dict:
    start = t0 - timedelta(hours=1)
    end = t0 + timedelta(hours=1)
    return _run(lambda: ReportService().compute(
        _sess(), code, start=start, end=end, business=business,
        environment=None, perm_version=perm_version, use_cache=use_cache))


@pytest.fixture()
def seeded(sessionmaker_):
    with sessionmaker_() as db:
        data = _seed(db)
    return data


# ---- 1. 口径登记：六项 + formula_json -----------------------------------------
def test_metrics_registered(seeded) -> None:
    rows = _run(lambda: ReportService().list_metrics(_sess()))
    codes = [r["code"] for r in rows]
    assert set(REPORT_CODES) <= set(codes)
    for row in rows:
        if row["code"] in REPORT_CODES:
            assert row["status"] == "ACTIVE"
            assert row["formula"].get("basis")
            assert row["formula"].get("denom")


# ---- 2. 根因分布 ---------------------------------------------------------------
def test_root_cause_distribution(seeded) -> None:
    data = _compute("root_cause_distribution", t0=seeded["t0"])
    assert data["value"] == 6
    assert data["samples"] == 6
    assert data["unreviewed"] == 1          # i4
    assert data["denominator"] == 7         # 6 reviewed + 1 pending（窗口内本业务）
    buckets = {r["cause_code"]: r["count"] for r in data["rows"]}
    assert buckets["rc_a"] == 3
    assert buckets["rc_b"] == 1
    assert buckets["rc_c"] == 1
    assert buckets["net+cpu"] == 1
    assert next(r for r in data["rows"] if r["cause_code"] == "net+cpu")["composite"] is True
    assert data["composite_count"] == 1

    other = _compute("root_cause_distribution", t0=seeded["t0"], business="TESTRPT-other")
    assert other["value"] == 1 and other["unreviewed"] == 0


# ---- 3. 规则命中频次：事件×版本去重、重算不放大 ---------------------------------
def test_rule_hit_frequency_dedup(seeded) -> None:
    data = _compute("rule_hit_frequency", t0=seeded["t0"])
    assert data["value"] == 5                # r1 命中 4 + r2 命中 1
    assert data["denominator"] == 6          # r1 执行 5 次（i1 重算 2）+ r2 1 次成功执行
    rows = {r["rule_version_id"]: r for r in data["rows"]}
    assert rows[seeded["r1"]]["hits"] == 4
    assert rows[seeded["r1"]]["runs"] == 5
    assert rows[seeded["r2"]]["hits"] == 1
    assert rows[seeded["r2"]]["runs"] == 1   # FAILED 不计


# ---- 4. 判准率 + 漏判 ----------------------------------------------------------
def test_review_accuracy_and_missed(seeded) -> None:
    acc = _compute("review_accuracy", t0=seeded["t0"])
    assert acc["reviewed"] == 6
    assert acc["samples"] == 3               # i1/i2/i6 有结论
    assert acc["correct"] == 2               # i1/i6
    assert acc["value"] == pytest.approx(0.6667, abs=1e-4)
    assert acc["coverage"] == pytest.approx(0.5, abs=1e-4)

    missed = _compute("missed_detection", t0=seeded["t0"])
    assert missed["samples"] == 6
    assert missed["value"] == 4              # i2 误判 + i3/i7 无结论 + i5 NORMAL
    by_key = {(r["business"], r["rule_version_id"]): r for r in missed["rows"]}
    assert by_key[(BIZ, seeded["r1"])]["samples"] == 3
    assert by_key[(BIZ, seeded["r1"])]["missed"] == 2
    assert by_key[(BIZ, seeded["r2"])]["samples"] == 1
    assert by_key[(BIZ, seeded["r2"])]["missed"] == 0
    assert by_key[(BIZ, None)]["missed"] == 2


# ---- 5. MTTR + 通知降噪率 ------------------------------------------------------
def test_mttr_and_dedup_rate(seeded) -> None:
    mttr = _compute("mttr", t0=seeded["t0"])
    assert mttr["samples"] == 2              # i1=100s, i6=200s
    assert mttr["value"] == pytest.approx(150.0)
    assert mttr["p95_seconds"] == pytest.approx(200.0)
    assert mttr["unresolved"] == 3           # i2/i3/i5 无 recovered_at（i4/i7 无首次告警）
    assert mttr["denominator"] == 5
    assert "unresolved_incidents" in mttr["notes"]

    dedup = _compute("notification_dedup_rate", t0=seeded["t0"])
    assert dedup["samples"] == 3
    assert dedup["denominator"] == 7         # 5+1+1
    assert dedup["suppressed"] == 4
    assert dedup["value"] == pytest.approx(0.5714, abs=1e-4)


# ---- 6. 空样本 / 非法窗口 / 未知 / 停用口径 -------------------------------------
def test_empty_and_errors(seeded, sessionmaker_) -> None:
    empty = _compute("mttr", t0=seeded["t0"], business="TESTRPT-none")
    assert empty["value"] is None and empty["samples"] == 0
    assert "no_samples" in empty["notes"]

    start = seeded["t0"]
    with pytest.raises(ApiError) as exc:
        _run(lambda: ReportService().compute(
            _sess(), "mttr", start=start, end=start, use_cache=False))
    assert exc.value.code == "COMMON-0422"

    with pytest.raises(ApiError) as exc:
        _run(lambda: ReportService().compute(
            _sess(), "no_such_metric", start=start,
            end=start + timedelta(days=1), use_cache=False))
    assert exc.value.code == "COMMON-0404"

    with sessionmaker_() as db:
        db.execute(text(
            "UPDATE public.report_metric SET status='DISABLED', updated_by=:by "
            "WHERE code='mttr'"), {"by": OPERATOR})
        db.commit()
    try:
        with pytest.raises(ApiError) as exc:
            _compute("mttr", t0=seeded["t0"])
        assert exc.value.code == "COMMON-0409"
    finally:
        with sessionmaker_() as db:
            db.execute(text(
                "UPDATE public.report_metric SET status='ACTIVE', updated_by='migration' "
                "WHERE code='mttr'"))
            db.commit()


# ---- 7. Redis 缓存接线（键含 perm_version；命中不再计算） ------------------------
def test_cache_wiring(monkeypatch, seeded) -> None:
    key = report_cache.make_key(
        "mttr", scope=report_cache.scope_hash(business=BIZ, environment=None),
        perm_version=77, start="2026-01-01T09:00:00Z", end="2026-01-01T11:00:00Z")
    assert ":77:" in key and key.startswith("report:cache:mttr:")
    assert report_cache.make_key(
        "mttr", scope="s", perm_version=78, start="a", end="b") != key

    monkeypatch.setattr(report_cache, "get_json", lambda _k: {"value": 123, "cached": False})
    monkeypatch.setattr(report_cache, "set_json", lambda *a, **k: None)
    data = _compute("mttr", t0=seeded["t0"], use_cache=True, perm_version=77)
    assert data["value"] == 123 and data["cached"] is True


# ---- 8. REST 全链路 ------------------------------------------------------------
def _admin_token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 7, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(report_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"report:read"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_report_rest(seeded) -> None:
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        metrics = api.get("/api/v1/reports/metrics", headers=hdr)
        assert metrics.status_code == 200, metrics.text
        assert len(metrics.json()["data"]) >= 6

        start = (seeded["t0"] - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end = (seeded["t0"] + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        one = api.get(f"/api/v1/reports/mttr?start={start}&end={end}&business={BIZ}",
                      headers=hdr)
        assert one.status_code == 200, one.text
        assert one.json()["data"]["value"] == pytest.approx(150.0)

        allr = api.get(f"/api/v1/reports?start={start}&end={end}&business={BIZ}",
                       headers=hdr)
        assert allr.status_code == 200, allr.text
        assert len(allr.json()["data"]) >= 6

        bad = api.get(f"/api/v1/reports/mttr?start={end}&end={start}", headers=hdr)
        assert bad.status_code == 422

        unauth = api.get(f"/api/v1/reports/mttr?start={start}&end={end}")
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 9. 迁移结构 + 六项种子 ----------------------------------------------------
def test_report_migration_and_seeds(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    cols = {c["name"] for c in insp.get_columns("report_metric")}
    assert {"metric_id", "public_id", "code", "name", "description", "unit",
            "formula_json", "status", "revision"} <= cols
    uniques = {u["name"]: tuple(u["column_names"])
               for u in insp.get_unique_constraints("report_metric")}
    assert any(cols == ("code",) for cols in uniques.values())
    with kingbase_engine.connect() as conn:
        in_clause = ", ".join(f"'{c}'" for c in REPORT_CODES)
        rows = conn.execute(text(
            "SELECT code, status, formula_json FROM public.report_metric "
            f"WHERE code IN ({in_clause})"
        )).fetchall()
    assert len(rows) == len(REPORT_CODES)
    assert all(r[1] == "ACTIVE" for r in rows)
    assert all((r[2] or {}).get("basis") for r in rows)
