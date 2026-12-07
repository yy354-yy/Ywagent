"""M4-05 风险预测（连真金仓；前缀 TESTRSK / pytest-m4rsk）。

覆盖：指标配置 CRUD（名称唯一/指标校验/窗口校验/CAS）、线性外推与预计触线时间、
六类降级原因（样本不足/跨度过短/波动过大/无正趋势/拟合过弱/超时限）、
同指标×资产刷新不堆积、HIT 提前量 / MISSED / EXPIRED 回判、REST 全链路、
迁移结构、beat 登记与 q.risk 路由。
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

from backend.core.api.v1.risk import router as risk_router
from backend.core.modules.metric.models import MetricDefinition
from backend.core.modules.metric.service import MetricService
from backend.core.modules.risk.models import RiskForecast
from backend.core.modules.risk.service import RiskService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4rsk"
ENV = f"TESTRSK-env-{uuid.uuid4().hex[:8]}"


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


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _mk_metric(session) -> int:
    md = MetricDefinition(
        name=f"TESTRSK-M-{uuid.uuid4().hex[:10]}", unit="percent",
        sample_period_s=60, source_type="PROBE", aggregation="AVG",
        missing_policy="UNKNOWN", created_by=OPERATOR)
    session.add(md)
    session.flush()
    return int(md.metric_id)


def _mk_asset(session) -> int:
    return int(session.execute(text(
        "INSERT INTO asset (public_id, asset_type, name, environment, business, "
        "source_type, external_key, status, created_by, updated_by) "
        "VALUES (:p, 'Host', :n, :e, NULL, 'TESTRSK', :k, 'ACTIVE', :by, :by) "
        "RETURNING asset_id"
    ), {"p": f"TESTRSK{uuid.uuid4().hex[:16]}",
        "n": f"TESTRSK-host-{uuid.uuid4().hex[:8]}", "e": ENV,
        "k": f"TESTRSK-{uuid.uuid4().hex[:10]}", "by": OPERATOR}).scalar_one())


def _ingest(session, metric_id: int, asset_id: int, base: datetime,
            values: list[float], period: int = 60) -> datetime:
    samples = [{
        "metric_id": metric_id, "asset_id": asset_id,
        "ts": base + timedelta(seconds=period * i), "value": v,
        "source_batch": f"TESTRSK-b-{uuid.uuid4().hex[:8]}",
    } for i, v in enumerate(values)]
    assert MetricService().ingest_samples(session, samples) == len(values)
    return base + timedelta(seconds=period * (len(values) - 1))


def _make_indicator(session, metric_id: int, asset_id: int, *,
                    threshold: float = 100, trend: int = 3600,
                    horizon: int = 86400, enabled: bool = True) -> int:
    row = RiskService().create_indicator(
        session, name=f"TESTRSK-IND-{uuid.uuid4().hex[:10]}",
        metric_def_id=metric_id, asset_scope={"asset_ids": [asset_id]},
        trend_window_s=trend, forecast_horizon_s=horizon,
        recover_threshold=threshold, enabled=enabled, operator=OPERATOR)
    return int(row["indicator_id"])


# ---- 1. 指标配置 CRUD / 校验 / CAS ---------------------------------------------
def test_indicator_crud_and_validation() -> None:
    metric_id = _run(lambda: _mk_metric(_sess()))
    asset_id = _run(lambda: _mk_asset(_sess()))
    name = f"TESTRSK-IND-{uuid.uuid4().hex[:10]}"

    created = _run(lambda: RiskService().create_indicator(
        _sess(), name=name, metric_def_id=metric_id,
        asset_scope={"asset_ids": [asset_id]}, trend_window_s=3600,
        forecast_horizon_s=86400, recover_threshold=90, operator=OPERATOR))
    assert created["name"] == name and created["revision"] == 1
    assert created["asset_scope"]["asset_ids"] == [asset_id]

    with pytest.raises(ApiError) as exc:
        _run(lambda: RiskService().create_indicator(
            _sess(), name=name, metric_def_id=metric_id, operator=OPERATOR))
    assert exc.value.code == "COMMON-0409"

    with pytest.raises(ApiError) as exc:
        _run(lambda: RiskService().create_indicator(
            _sess(), name=f"TESTRSK-IND-{uuid.uuid4().hex[:10]}",
            metric_def_id=99999999, operator=OPERATOR))
    assert exc.value.code == "MT-1001"

    with pytest.raises(ApiError) as exc:
        _run(lambda: RiskService().create_indicator(
            _sess(), name=f"TESTRSK-IND-{uuid.uuid4().hex[:10]}",
            metric_def_id=metric_id, trend_window_s=100,
            sampling_period_s=60, operator=OPERATOR))
    assert exc.value.code == "COMMON-0422"

    updated = _run(lambda: RiskService().update_indicator(
        _sess(), created["indicator_id"], expected_revision=1,
        patch={"recover_threshold": 95, "asset_scope_json": {"asset_ids": [asset_id]}},
        operator=OPERATOR))
    assert updated["recover_threshold"] == 95 and updated["revision"] == 2

    with pytest.raises(ApiError) as exc:
        _run(lambda: RiskService().update_indicator(
            _sess(), created["indicator_id"], expected_revision=1,
            patch={"unit": "GB"}, operator=OPERATOR))
    assert exc.value.code == "COMMON-1409"

    listed = _run(lambda: RiskService().list_indicators(_sess()))
    assert any(r["indicator_id"] == created["indicator_id"] for r in listed)


# ---- 2. 线性外推与预计触线时间 -------------------------------------------------
def test_linear_forecast() -> None:
    metric_id = _run(lambda: _mk_metric(_sess()))

    def _go():
        session = _sess()
        asset_id = _mk_asset(session)
        base = _now() - timedelta(seconds=300)
        last = _ingest(session, metric_id, asset_id, base,
                       [70, 72, 74, 76, 78, 80])
        indicator_id = _make_indicator(session, metric_id, asset_id,
                                       threshold=100)
        result = RiskService().run_indicator(
            session, indicator_id, now=last, operator=OPERATOR)
        rows = RiskService().list_forecasts(session, indicator_id=indicator_id)
        return last, result, rows

    last, result, rows = _run(_go)
    assert result["assets"] == 1 and result["created"] == 1 and not result["skipped"]
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "ACTIVE"
    predicted = datetime.fromisoformat(row["predicted_touch_at"])
    assert abs((predicted - (last + timedelta(seconds=600))).total_seconds()) <= 2
    assert row["basis"]["reason"] == "linear_extrapolation"
    assert row["basis"]["samples"] == 6
    assert row["basis"]["r2"] == 1.0
    assert abs(row["basis"]["slope_per_hour"] - 120.0) < 1e-6
    assert row["window"]["last_sample_at"]


# ---- 3. 六类降级原因 -----------------------------------------------------------
def test_forecast_degradations() -> None:
    metric_id = _run(lambda: _mk_metric(_sess()))

    cases = {
        "insufficient_samples": ([70, 72], 60),
        "insufficient_span": ([70, 80, 90], 50),
        "noisy_samples": ([10, 100, 20, 95], 60),
        "no_positive_trend": ([90, 88, 86, 84], 60),
        "weak_fit": ([42, 58, 45, 52, 55, 50], 60),
    }
    reasons: dict[str, str] = {}
    base = _now() - timedelta(seconds=600)

    def _go():
        session = _sess()
        for label, (values, period) in cases.items():
            asset_id = _mk_asset(session)
            last = _ingest(session, metric_id, asset_id, base, values, period)
            indicator_id = _make_indicator(session, metric_id, asset_id,
                                           threshold=100)
            result = RiskService().run_indicator(
                session, indicator_id, now=last, operator=OPERATOR)
            reasons[label] = result["skipped"][0]["reason"]

        # 超时限：完美线性但阈值太远
        asset_id = _mk_asset(session)
        last = _ingest(session, metric_id, asset_id, base,
                       [10, 11, 12, 13, 14, 15])
        indicator_id = _make_indicator(session, metric_id, asset_id,
                                       threshold=100, horizon=3600)
        result = RiskService().run_indicator(
            session, indicator_id, now=last, operator=OPERATOR)
        reasons["beyond_horizon"] = result["skipped"][0]["reason"]
        assert not RiskService().list_forecasts(
            session, indicator_id=indicator_id)

    _run(_go)
    assert reasons == {
        "insufficient_samples": "insufficient_samples",
        "insufficient_span": "insufficient_span",
        "noisy_samples": "noisy_samples",
        "no_positive_trend": "no_positive_trend",
        "weak_fit": "weak_fit",
        "beyond_horizon": "beyond_horizon",
    }


# ---- 4. 刷新不堆积 + run_all ---------------------------------------------------
def test_refresh_does_not_accumulate() -> None:
    metric_id = _run(lambda: _mk_metric(_sess()))

    def _go():
        session = _sess()
        asset_id = _mk_asset(session)
        base = _now() - timedelta(seconds=300)
        last = _ingest(session, metric_id, asset_id, base, [70, 72, 74, 76, 78, 80])
        indicator_id = _make_indicator(session, metric_id, asset_id, threshold=100)
        first = RiskService().run_indicator(
            session, indicator_id, now=last, operator=OPERATOR)
        second = RiskService().run_indicator(
            session, indicator_id, now=last, operator=OPERATOR)
        allr = RiskService().run_all(session, now=last, operator=OPERATOR)
        rows = RiskService().list_forecasts(
            session, status="ACTIVE", indicator_id=indicator_id)
        return first, second, allr, rows

    first, second, allr, rows = _run(_go)
    assert first["created"] == 1
    assert second["created"] == 0 and second["updated"] == 1
    assert len(rows) == 1
    assert allr["indicators"] >= 1
    assert allr["created"] == 0 and allr["updated"] >= 1


# ---- 5. 回判 HIT / MISSED / EXPIRED --------------------------------------------
def test_evaluate_hit_missed_expired() -> None:
    def _go():
        session = _sess()
        metric_id = _mk_metric(session)
        asset_hit = _mk_asset(session)
        asset_miss = _mk_asset(session)
        now = _now()
        # HIT：预测时点前已跌破 -> 记录提前量
        hit_ind = _make_indicator(session, metric_id, asset_hit, threshold=90)
        session.execute(text(
            "INSERT INTO metric_sample (metric_id, asset_id, ts, value_num, "
            "source_batch, quality, created_by) VALUES (:m, :a, :ts, 95, "
            "'TESTRSK-hit', 'OK', :by)"
        ), {"m": metric_id, "a": asset_hit, "ts": now - timedelta(seconds=300),
            "by": OPERATOR})
        hit = RiskForecast(
            public_id=f"TESTRSK{uuid.uuid4().hex[:16]}",
            indicator_config_id=hit_ind, asset_id=asset_hit,
            forecast_created_at=now - timedelta(seconds=1200),
            predicted_touch_at=now - timedelta(seconds=600),
            basis_json={}, window_json={}, status="ACTIVE",
            created_by=OPERATOR, updated_by=OPERATOR)
        # MISSED：预测时点已过、宽限期后仍无样本
        miss_ind = _make_indicator(session, metric_id, asset_miss, threshold=90)
        miss = RiskForecast(
            public_id=f"TESTRSK{uuid.uuid4().hex[:16]}",
            indicator_config_id=miss_ind, asset_id=asset_miss,
            forecast_created_at=now - timedelta(seconds=7200),
            predicted_touch_at=now - timedelta(seconds=3600),
            basis_json={}, window_json={}, status="ACTIVE",
            created_by=OPERATOR, updated_by=OPERATOR)
        # EXPIRED：没有预计触线时间（指标停采/人工停用）
        expired = RiskForecast(
            public_id=f"TESTRSK{uuid.uuid4().hex[:16]}",
            indicator_config_id=miss_ind, asset_id=_mk_asset(session),
            forecast_created_at=now - timedelta(seconds=7200),
            predicted_touch_at=None, basis_json={}, window_json={},
            status="ACTIVE", created_by=OPERATOR, updated_by=OPERATOR)
        session.add_all([hit, miss, expired])
        session.flush()
        ids = (int(hit.forecast_id), int(miss.forecast_id), int(expired.forecast_id))
        result = RiskService().evaluate_forecasts(session, now=now)
        rows = {int(r.forecast_id): r for r in session.execute(
            text("SELECT forecast_id, status, lead_time_s, hit_at FROM risk_forecast "
                 "WHERE forecast_id IN (:a, :b, :c)"),
            {"a": ids[0], "b": ids[1], "c": ids[2]}).mappings().all()}
        return result, ids, {k: dict(v) for k, v in rows.items()}, now

    result, ids, rows, now = _run(_go)
    assert result["hit"] >= 1 and result["missed"] >= 1 and result["expired"] >= 1
    assert rows[ids[0]]["status"] == "HIT"
    assert 890 <= int(rows[ids[0]]["lead_time_s"]) <= 910
    assert rows[ids[1]]["status"] == "MISSED"
    assert rows[ids[2]]["status"] == "EXPIRED"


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
    app.include_router(risk_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"risk:read", "risk:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_risk_rest() -> None:
    metric_id = _run(lambda: _mk_metric(_sess()))
    asset_id = _run(lambda: _mk_asset(_sess()))
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        body = {"name": f"TESTRSK-REST-{uuid.uuid4().hex[:8]}",
                "metric_def_id": metric_id,
                "asset_scope": {"asset_ids": [asset_id]},
                "recover_threshold": 100}
        created = api.post("/api/v1/risk-indicators", headers=hdr, json=body)
        assert created.status_code == 200, created.text
        indicator = created.json()["data"]
        indicator_id = indicator["indicator_id"]
        assert indicator["revision"] == 1

        listed = api.get("/api/v1/risk-indicators", headers=hdr)
        assert listed.status_code == 200
        assert any(r["indicator_id"] == indicator_id for r in listed.json()["data"])

        patched = api.patch(f"/api/v1/risk-indicators/{indicator_id}",
                            headers=hdr, json={"unit": "GB", "expected_revision": 1})
        assert patched.status_code == 200, patched.text
        assert patched.json()["data"]["unit"] == "GB"
        assert patched.json()["data"]["revision"] == 2

        conflict = api.patch(f"/api/v1/risk-indicators/{indicator_id}",
                             headers=hdr, json={"unit": "%", "expected_revision": 1})
        assert conflict.status_code == 409

        ran = api.post(f"/api/v1/risk-indicators/{indicator_id}/run", headers=hdr)
        assert ran.status_code == 200, ran.text
        assert ran.json()["data"]["skipped"][0]["reason"] == "insufficient_samples"

        forecasts = api.get("/api/v1/risk-forecasts", headers=hdr)
        assert forecasts.status_code == 200

        evaluated = api.post("/api/v1/risk-forecasts/evaluate", headers=hdr)
        assert evaluated.status_code == 200, evaluated.text
        assert "evaluated" in evaluated.json()["data"]

        unauth = api.get("/api/v1/risk-indicators")
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 7. 指标口径目录（风险指标配置下拉） ---------------------------------------
def test_metric_definitions_catalog() -> None:
    metric_id = _run(lambda: _mk_metric(_sess()))
    from backend.core.api.v1.metrics import router as metric_router

    app = FastAPI()
    app.include_router(metric_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"metric:read"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    api = TestClient(app, raise_server_exceptions=True)
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        resp = api.get("/api/v1/metrics/definitions", headers=hdr)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["data"]
        hit = [r for r in rows if r["metric_id"] == metric_id]
        assert hit and hit[0]["name"] and "query_template" not in hit[0]
        unauth = api.get("/api/v1/metrics/definitions")
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 8. 迁移结构 + beat 登记 ---------------------------------------------------
def test_risk_migration_and_beat(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    cfg_cols = {c["name"] for c in insp.get_columns("risk_indicator_config")}
    assert {"indicator_id", "public_id", "name", "metric_def_id",
            "asset_scope_json", "trend_window_s", "forecast_horizon_s",
            "recover_threshold", "unit", "sampling_period_s", "enabled",
            "revision"} <= cfg_cols
    fc_cols = {c["name"] for c in insp.get_columns("risk_forecast")}
    assert {"forecast_id", "public_id", "indicator_config_id", "asset_id",
            "forecast_created_at", "predicted_touch_at", "basis_json",
            "window_json", "status", "hit_at", "lead_time_s",
            "potential_impact_json"} <= fc_cols
    ix = {i["name"] for i in insp.get_indexes("risk_forecast")}
    assert {"ix_risk_forecast_status", "ix_risk_forecast_indicator_asset"} <= ix

    from backend.core.workers.queues import QUEUE_RISK, TASK_ROUTES
    from backend.core.workers.schedules import BEAT_BY_CODE

    assert BEAT_BY_CODE["risk.forecast"].schedule_s == 3600
    assert BEAT_BY_CODE["risk.missed_scan"].schedule_s == 3600
    assert TASK_ROUTES["risk.forecast"]["queue"] == QUEUE_RISK
    assert TASK_ROUTES["risk.missed_scan"]["queue"] == QUEUE_RISK
    from backend.core.workers.tasks import risk_forecast, risk_missed_scan  # noqa: F401
