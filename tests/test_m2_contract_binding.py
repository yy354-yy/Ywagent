"""M2-AG-01 真实领域契约绑定测试（真金仓）。

覆盖：
- 组合根 `_bind_agent_contracts` 绑定 incident / metric / rule 真实现；
- IncidentContract.search_incidents / get_incident 返回授权裁剪后的 DTO；
- MetricContract.query_metric 走归一口径（metric_definition + metric_sample）；
- RuleContract.list_published 只返回 PUBLISHED；
- 函数权限缺失 → AUTH-1403（deny-only）；
- ToolExecutor 进程内调用与契约直调结果一致（薄封装无逻辑双写）。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text

from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
from backend.agent.tools.registry import ToolRegistry
from backend.bootstrap.composition import _bind_agent_contracts
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow
from backend.shared.contracts import contracts
from tests import m2ac_common

pytestmark = pytest.mark.usefixtures("kingbase_engine")

PERMS = [
    "incident:read", "tool:incident:read", "diagnosis:read", "ticket:read",
    "metric:read", "tool:metric:read", "rule:read", "tool:rule:read",
]


def _uid() -> str:
    return uuid.uuid4().hex[:8]


@pytest.fixture()
def db(sessionmaker_):
    session = sessionmaker_()
    yield session
    session.rollback()
    session.close()


@pytest.fixture()
def bound():
    from backend.bootstrap.composition import bind_security

    bind_security()
    _bind_agent_contracts()
    return contracts


@pytest.fixture()
def user(kingbase_engine):
    name = "TESTIDCT" + _uid()
    uid, jti = m2ac_common.make_user(kingbase_engine, name, PERMS)
    return uid, m2ac_common.mint_token(uid, jti)


@pytest.fixture()
def incident(db):
    pid = "TESTINCT" + _uid()[:8] + _uid()[:9]
    biz = "TESTIN-CT-" + _uid()
    iid = db.execute(text(
        "INSERT INTO incident (public_id, biz_no, status, revision, evidence_revision,"
        " review_status, title, environment, first_alert_at, created_at, created_by,"
        " updated_at, updated_by) VALUES (:p, :b, 'ACTIVE', 1, 1, 'PENDING',"
        " :t, 'prod', now(), now(), 'pytest-m1in', now(), 'pytest-m1in') RETURNING incident_id"),
        {"p": pid, "b": biz, "t": "TESTIDCT 连接池耗尽"},
    ).scalar_one()
    db.commit()
    return {"public_id": pid, "biz_no": biz, "incident_id": int(iid)}


@pytest.fixture()
def metric(db):
    name = "TESTMTCT" + _uid()
    mid = db.execute(text(
        "INSERT INTO metric_definition (name, display_name, unit, sample_period_s,"
        " source_type, aggregation, missing_policy, enabled, created_at, created_by,"
        " updated_at, updated_by) VALUES (:n, :n, 'percent', 60, 'PROBE', 'AVG',"
        " 'UNKNOWN', true, now(), 'pytest-m1mt', now(), 'pytest-m1mt') RETURNING metric_id"),
        {"n": name},
    ).scalar_one()
    base = utcnow() - timedelta(minutes=5)
    for i in range(3):
        db.execute(text(
            "INSERT INTO metric_sample (metric_id, asset_id, ts, value_num, source_batch,"
            " quality, ingested_at, created_at, created_by) VALUES"
            " (:m, 101, :t, :v, :b, 'OK', now(), now(), 'pytest-m1mt')"),
            {"m": mid, "t": base + timedelta(seconds=60 * i), "v": 80.0 + i,
             "b": "TESTMT-batch"},
        )
    db.commit()
    return {"name": name, "metric_id": int(mid)}


@pytest.fixture()
def rule(db):
    code = "TESTRU-CT-" + _uid()
    rs_id = db.execute(text(
        "INSERT INTO rule_set (name, revision, created_at, created_by, updated_at, updated_by)"
        " VALUES (:n, 1, now(), 'pytest-m1ru', now(), 'pytest-m1ru') RETURNING rule_set_id"),
        {"n": "TESTRU-SET-" + _uid()},
    ).scalar_one()
    rv_id = db.execute(text(
        "INSERT INTO rule_version (rule_set_id, version, code, body_json, status, priority,"
        " published_at, published_by, revision, created_at, created_by, updated_at, updated_by)"
        " VALUES (:s, 1, :c, CAST(:b AS json), 'PUBLISHED', 10, now(), 'pytest-m1ru', 1, now(),"
        " 'pytest-m1ru', now(), 'pytest-m1ru') RETURNING rule_version_id"),
        {"s": rs_id, "c": code, "b": f'{{"code": "{code}"}}'},
    ).scalar_one()
    db.commit()
    return {"code": code, "rule_version_id": int(rv_id)}


def test_contracts_are_bound_to_core(bound):
    from backend.core.modules.incident.contracts import IncidentContractAdapter
    from backend.core.modules.metric.contracts import MetricContractAdapter
    from backend.core.modules.rule_mgmt.contracts import RuleContractAdapter

    assert isinstance(contracts.contract_impl("incident"), IncidentContractAdapter)
    assert isinstance(contracts.contract_impl("metric"), MetricContractAdapter)
    assert isinstance(contracts.contract_impl("rule"), RuleContractAdapter)


def test_incident_contract_search_and_get(db, user, incident, bound):
    _, token = user
    adapter = contracts.contract_impl("incident")
    found = adapter.search_incidents({"status": "ACTIVE", "text": "连接池"}, token)
    hits = [i for i in found["incidents"] if i["incident_id"] == incident["public_id"]]
    assert hits and hits[0]["biz_no"] == incident["biz_no"]
    assert hits[0]["status"] == "ACTIVE"

    detail = adapter.get_incident(incident["public_id"], token)["incident"]
    assert detail["biz_no"] == incident["biz_no"]
    assert detail["episodes"] == [] and detail["tickets"] == []
    # 子表可追溯字段存在
    assert "parent_incident_id" in detail and "split_children" in detail


def test_contract_permission_denied(kingbase_engine, incident):
    name = "TESTIDCT" + _uid()
    uid, jti = m2ac_common.make_user(kingbase_engine, name, ["metric:read"])
    token = m2ac_common.mint_token(uid, jti)
    with pytest.raises(ApiError) as exc:
        contracts.contract_impl("incident").search_incidents({}, token)
    assert exc.value.code == "AUTH-1403"


def test_metric_contract_normalized_query(user, metric, bound):
    _, token = user
    end = utcnow()
    start = end - timedelta(minutes=10)
    result = contracts.contract_impl("metric").query_metric({
        "metrics": metric["name"], "asset_id": 101,
        "window": {"from": start.isoformat(), "to": end.isoformat()},
    }, token)
    assert result["data"][0]["metric_code"] == metric["name"]
    assert result["data"][0]["unit"] == "percent"
    assert result["total"] >= 3
    assert result["truncated"] is False


def test_rule_contract_only_published(user, rule, bound):
    _, token = user
    rules = contracts.contract_impl("rule").list_published(token)
    assert any(r["code"] == rule["code"] for r in rules)
    got = contracts.contract_impl("rule").get_published(rule["code"], token)
    assert got["code"] == rule["code"] and got["version"] == 1


def test_tool_executor_matches_contract(db, sessionmaker_, user, incident, rule, bound):
    _, token = user
    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    assert registry.unbound() == []
    executor = ToolExecutor(registry, sessionmaker_)

    import anyio

    direct = contracts.contract_impl("incident").search_incidents({"status": "ACTIVE"}, token)
    via_tool = anyio.run(
        executor.execute, "incident.search", {"q": {"status": "ACTIVE"}}, token, None,
    )
    assert via_tool["status"] == "OK"
    assert via_tool["result"] == direct
    assert via_tool["summary"].startswith("事件查询命中")

    rules = anyio.run(executor.execute, "rule.list", {}, token, None)
    assert rules["status"] == "OK" and rules["result"]["total"] >= 1
