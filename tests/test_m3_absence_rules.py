"""M3-06 缺席规则四态判定（连真金仓；前缀 TESTABS / pytest-m3abs）。

覆盖 02 §5.6 四态：有样本 / 健康采集但窗口无样本 / 查询失败置 UNKNOWN /
迟到补数进同一缺席期历史重算；另含重复评估幂等、scope 资产解析、
REST 全链路、迁移结构与 beat 登记。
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

from backend.core.api.v1.rules import router as rules_router
from backend.core.engines.rule.absence import (
    ST_ABSENT,
    ST_LATE_SAMPLE,
    ST_SAMPLES_PRESENT,
    ST_UNKNOWN,
    AbsenceJudge,
)
from backend.core.modules.rule_mgmt.service import RuleService
from backend.core.modules.metric.models import MetricDefinition
from backend.core.modules.metric.service import MetricService
from backend.shared.common.errors import ApiError
from backend.shared.identity.object_key import object_id
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m3abs"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


class FakePort:
    """确定性证据端口：按区间返回样本数；可指定第 N 次查询失败（模拟查询超时）。"""

    def __init__(self, samples=(), fail_calls: set[int] | None = None):
        self.samples = sorted(samples)
        self.calls = 0
        self.fail_calls = set(fail_calls or ())

    def get_episode(self, *, alert_type: str, asset_id: int | None,
                    start: datetime, end: datetime, severity_min: str | None = None):
        self.calls += 1
        if self.calls in self.fail_calls:
            return None
        pts = [s for s in self.samples if start <= s <= end]
        return {"count": len(pts), "max_severity": None,
                "last_triggered_at": max(pts) if pts else None}


ABSENCE = {"expect_event_type": "heartbeat_missing", "window_s": 60, "grace_s": 0}


def _mk_rule(session, *, environment: str = "TESTABS-env",
             business: str | None = None) -> int:
    code = f"TESTABS_{_suffix().upper()}"
    body = {
        "code": code, "version": 1, "enabled": True,
        "scope": ({"environment": environment} if not business
                  else {"business": business}),
        "trigger": {
            "event_type": "heartbeat_missing",
            "absence": {"expect_event_type": "heartbeat_missing",
                        "window_s": 60, "grace_s": 0},
        },
        "conditions": {"all": [{"alert_type": "heartbeat_missing", "min_count": 1}]},
        "conclusion": {"code": "heartbeat_absent", "severity": "high"},
        "evidence": {"required": ["anchor_alert"]},
    }
    svc = RuleService()
    draft = svc.save_draft(session, body, user=OPERATOR)
    svc.publish(session, draft["rule_version_id"], user=OPERATOR, expected_revision=1)
    return int(draft["rule_version_id"])


def _mk_asset(session, *, environment: str = "TESTABS-env") -> int:
    """M4-56：资产表已下线，对象标识按外部键哈希生成。"""
    return object_id(f"TESTABS-{_suffix()}", source_type="TESTABS")


def _sess():
    from backend.shared.persistence.base import current_session

    session = current_session()
    assert session is not None
    return session


def _eval(rule_version_id: int, port, *, now: datetime, asset_ids=None,
          period=30) -> dict:
    return _run(lambda: RuleService().evaluate_absence(
        _sess(), rule_version_id, asset_ids=asset_ids, now=now,
        expected_period_s=period, port=port, actor=OPERATOR))


# ---- 1. ① 有样本 → 不触发 -----------------------------------------------------
def test_samples_present_is_false(sessionmaker_) -> None:
    with sessionmaker_() as db:
        rule_id = _mk_rule(db)
        asset_id = _mk_asset(db)
        db.commit()
    now = datetime.now(UTC)
    port = FakePort([now - timedelta(seconds=10)])
    out = _eval(rule_id, port, now=now, asset_ids=[asset_id])
    assert out["evaluated"] == 1 and out["triggered"] == 0
    row = out["results"][0]
    assert row["state"] == ST_SAMPLES_PRESENT and row["triggered"] is False
    assert row["absence_episode_seq"] == 1
    assert row["last_sample_at"] is not None
    assert row["opened_at"] is None


# ---- 2. ② 健康采集但窗口无样本 → 触发（新开缺席期） ---------------------------
def test_healthy_collection_without_samples_triggers_absence(sessionmaker_) -> None:
    with sessionmaker_() as db:
        rule_id = _mk_rule(db)
        asset_id = _mk_asset(db)
        db.commit()
    now = datetime.now(UTC)
    # 窗口 60s 内无样本；水位（窗口开始前 30×3=90s 内）有样本 → 健康采集
    port = FakePort([now - timedelta(seconds=100)])
    out = _eval(rule_id, port, now=now, asset_ids=[asset_id], period=30)
    assert out["triggered"] == 1
    row = out["results"][0]
    assert row["state"] == ST_ABSENT and row["triggered"] is True
    assert row["absence_episode_seq"] == 1
    assert row["opened_at"] and row["closed_at"] is None
    assert row["idempotency_key"] == (
        f"rule_version:{rule_id}:asset:{asset_id}:absence:1")

    # 重复评估同一期：不新开期、不重复触发
    again = _eval(rule_id, FakePort([now - timedelta(seconds=100)]), now=now,
                  asset_ids=[asset_id], period=30)
    assert again["triggered"] == 0
    assert again["results"][0]["absence_episode_seq"] == 1
    count = _run(lambda: _sess().execute(text(
        "SELECT count(*) FROM absence_state WHERE rule_version_id = :r"), {"r": rule_id}
    ).scalar_one())
    assert count == 1


# ---- 3. ③ 查询失败 → UNKNOWN 不触发，且已有缺席期保持不动 ---------------------
def test_query_failure_is_unknown_and_keeps_episode(sessionmaker_) -> None:
    with sessionmaker_() as db:
        rule_id = _mk_rule(db)
        asset_id = _mk_asset(db)
        db.commit()
    now = datetime.now(UTC)

    # 先触发一个缺席期
    _eval(rule_id, FakePort([now - timedelta(seconds=100)]), now=now,
          asset_ids=[asset_id])
    # 窗口查询失败（第 1 次调用）→ UNKNOWN
    failed = _eval(rule_id, FakePort([], fail_calls={1}), now=now,
                   asset_ids=[asset_id])
    row = failed["results"][0]
    assert row["state"] == ST_UNKNOWN and row["triggered"] is False
    assert row["reason"] == "window_query_failed"
    # 已开缺席期保持原状（仍 ABSENT、未关闭）
    kept = _run(lambda: _sess().execute(text(
        "SELECT state, closed_at FROM absence_state WHERE rule_version_id = :r "
        "AND asset_id = :a ORDER BY absence_episode_seq DESC LIMIT 1"),
        {"r": rule_id, "a": asset_id}).mappings().one())
    assert kept["state"] == ST_ABSENT and kept["closed_at"] is None

    # 水位查询失败（第 2 次调用）→ 同样 UNKNOWN
    stale = _eval(rule_id, FakePort([], fail_calls={2}), now=now, asset_ids=[asset_id])
    assert stale["results"][0]["state"] == ST_UNKNOWN
    assert stale["results"][0]["reason"] == "watermark_query_failed"

    # 采集失联（健康基准内无任何样本）→ UNKNOWN(stale_watermark)，不误判缺席
    lost = _eval(rule_id, FakePort([now - timedelta(seconds=3600)]), now=now,
                 asset_ids=[asset_id])
    assert lost["results"][0]["state"] == ST_UNKNOWN
    assert lost["results"][0]["reason"] == "stale_watermark"
    assert lost["triggered"] == 0


# ---- 4. ④ 迟到补数进同一缺席期（历史重算，不重复触发） -----------------------
def test_late_sample_recomputes_same_episode(sessionmaker_) -> None:
    with sessionmaker_() as db:
        rule_id = _mk_rule(db)
        asset_id = _mk_asset(db)
        db.commit()
    now = datetime.now(UTC)
    _eval(rule_id, FakePort([now - timedelta(seconds=100)]), now=now,
          asset_ids=[asset_id])

    # 迟到样本落在窗口内 → 同一期 LATE_SAMPLE，关闭该期
    late = _eval(rule_id, FakePort([now - timedelta(seconds=5)]), now=now,
                 asset_ids=[asset_id])
    row = late["results"][0]
    assert row["state"] == ST_LATE_SAMPLE and row["recomputed"] is True
    assert row["absence_episode_seq"] == 1 and row["triggered"] is False
    assert row["closed_at"] is not None

    # 之后再次无样本 → 新缺席期 seq=2（幂等键变化）
    now2 = now + timedelta(minutes=5)
    again = _eval(rule_id, FakePort([now2 - timedelta(seconds=100)]),
                  now=now2, asset_ids=[asset_id])
    assert again["triggered"] == 1
    assert again["results"][0]["absence_episode_seq"] == 2
    assert again["results"][0]["idempotency_key"].endswith("absence:2")
    rows = _run(lambda: _sess().execute(text(
        "SELECT absence_episode_seq, state FROM absence_state "
        "WHERE rule_version_id = :r AND asset_id = :a "
        "ORDER BY absence_episode_seq"), {"r": rule_id, "a": asset_id}).all())
    assert [tuple(r) for r in rows] == [(1, ST_LATE_SAMPLE), (2, ST_ABSENT)]


# ---- 5. scope 资产解析 + 非缺席规则拒绝 ---------------------------------------
def test_scope_assets_and_rejects_non_absence_rule(sessionmaker_) -> None:
    with sessionmaker_() as db:
        env = f"TESTABS-env-{_suffix()}"
        rule_id = _mk_rule(db, environment=env)
        asset_a = _mk_asset(db, environment=env)
        asset_b = _mk_asset(db, environment=env)
        db.commit()
    now = datetime.now(UTC)
    out = _eval(rule_id, FakePort([now - timedelta(seconds=100)]), now=now,
                asset_ids=[asset_a, asset_b])
    assert out["evaluated"] == 2
    assert out["triggered"] == 2
    assert {r["asset_id"] for r in out["results"]} == {asset_a, asset_b}

    # 非缺席规则 → RULE-1001
    with sessionmaker_() as db:
        body = {
            "code": f"TESTABS_{_suffix().upper()}", "version": 1, "enabled": True,
            "scope": {"environment": "production"},
            "trigger": {"event_type": "cpu_high"},
            "conditions": {"all": [{"alert_type": "cpu_high", "min_count": 1}]},
            "conclusion": {"code": "cpu_pressure", "severity": "high"},
            "evidence": {"required": ["anchor_alert"]},
        }
        draft = RuleService().save_draft(db, body, user=OPERATOR)
        RuleService().publish(db, draft["rule_version_id"], user=OPERATOR,
                              expected_revision=1)
        normal_id = int(draft["rule_version_id"])
        db.commit()
    with pytest.raises(ApiError) as exc:
        _eval(normal_id, FakePort([]), now=now, asset_ids=[asset_a])
    assert exc.value.code == "RULE-1001"
    assert exc.value.details["reason"] == "not_absence_rule"


# ---- 6. 纯函数判定表（不经数据库） --------------------------------------------
def test_judge_four_states_pure() -> None:
    judge = AbsenceJudge()
    now = datetime.now(UTC)

    ok = judge.judge(FakePort([now - timedelta(seconds=3)]),
                     asset_id=1, absence=ABSENCE, now=now, expected_period_s=30)
    assert (ok.state, ok.verdict, ok.triggered) == (ST_SAMPLES_PRESENT, "FALSE", False)

    absent = judge.judge(FakePort([now - timedelta(seconds=100)]),
                         asset_id=1, absence=ABSENCE, now=now, expected_period_s=30)
    assert (absent.state, absent.verdict, absent.triggered) == (ST_ABSENT, "TRUE", True)

    late = judge.judge(FakePort([now - timedelta(seconds=3)]),
                       asset_id=1, absence=ABSENCE, now=now,
                       expected_period_s=30, episode_open=True)
    assert late.state == ST_LATE_SAMPLE and late.verdict == "FALSE"

    unknown = judge.judge(FakePort([], fail_calls={1}),
                          asset_id=1, absence=ABSENCE, now=now, expected_period_s=30)
    assert unknown.state == ST_UNKNOWN and unknown.verdict == "UNKNOWN"


# ---- 7. REST 全链路 -----------------------------------------------------------
def _admin_token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(rules_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"rule:read", "rule:draft", "rule:publish"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_absence_rest_endpoints(sessionmaker_) -> None:
    with sessionmaker_() as db:
        rule_id = _mk_rule(db)
        asset_id = _mk_asset(db)
        # M4-56：环境范围不再查资产表，按“见过的对象”推出；先给该对象写一条指标样本
        md = MetricDefinition(
            name=f"TESTABS-M-{_suffix()}", unit="count", sample_period_s=60,
            source_type="PROBE", aggregation="AVG", missing_policy="UNKNOWN",
            created_by=OPERATOR)
        db.add(md)
        db.flush()
        MetricService().ingest_samples(db, [{
            "metric_id": int(md.metric_id), "asset_id": asset_id,
            "ts": datetime.now(UTC), "value": 1.0,
            "source_batch": f"TESTABS-{_suffix()}",
        }])
        db.commit()
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        # 缺省端口走真实 adapter（无告警数据 → 水位失联 → UNKNOWN），只校验可调用
        evaluated = api.post(f"/api/v1/rules/{rule_id}/absence-evaluate",
                             headers=hdr, json={"asset_ids": [asset_id]})
        assert evaluated.status_code == 200, evaluated.text
        body = evaluated.json()["data"]
        assert body["evaluated"] == 1 and body["rule_version_id"] == rule_id

        listed = api.get(f"/api/v1/rules/absence-states?rule_version_id={rule_id}",
                         headers=hdr)
        assert listed.status_code == 200
        rows = listed.json()["data"]
        assert rows and rows[0]["rule_version_id"] == rule_id
        assert rows[0]["idempotency_key"].startswith(f"rule_version:{rule_id}:")

        filtered = api.get("/api/v1/rules/absence-states?state=UNKNOWN", headers=hdr)
        assert filtered.status_code == 200
        assert all(r["state"] == ST_UNKNOWN for r in filtered.json()["data"])

        run_all = api.post("/api/v1/rules/absence-evaluate", headers=hdr)
        assert run_all.status_code == 200, run_all.text
        throttle = run_all.json()["data"]
        # 评估周期节流：刚评估过的资产本轮跳过
        assert throttle["skipped_assets"] >= 1
        assert throttle["evaluated_rules"] >= 0
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 8. 迁移结构 + beat 登记 --------------------------------------------------
def test_absence_migration_and_beat_registry(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    cols = {c["name"] for c in insp.get_columns("absence_state")}
    assert {"absence_id", "public_id", "rule_version_id", "asset_id",
            "absence_episode_seq", "state", "last_sample_at", "window_start",
            "window_end", "opened_at", "closed_at", "detail_json"} <= cols
    uniques = {u["name"]: tuple(u["column_names"])
               for u in insp.get_unique_constraints("absence_state")}
    assert uniques["ux_absence_state_episode"] == (
        "rule_version_id", "asset_id", "absence_episode_seq")

    from backend.core.workers.schedules import BEAT_BY_CODE, build_beat_schedule

    entry = BEAT_BY_CODE["absence_rule_evaluator"]
    assert entry.stage == "M3" and entry.concurrency == "同规则同资产单活"
    assert entry.idempotency_key == (
        "rule_version:{id}:asset:{id}:absence:{seq}")
    # 动态周期（按规则登记），不进入静态 beat_schedule
    assert "absence_rule_evaluator" not in build_beat_schedule("M3")

    from backend.core.workers.tasks import absence_rule_evaluator

    assert absence_rule_evaluator.name == "absence_rule_evaluator"
