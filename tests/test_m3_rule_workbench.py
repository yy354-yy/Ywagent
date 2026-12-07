"""M3-02 规则构建/发布/回放（规则工作台后端）测试（真金仓；前缀 TESTRW）。

覆盖：版本列表过滤/分页/倒序、草稿体更新与 CAS、发布→回放→停用→启用链路、
REST 端点（列表 / 更新草稿 / 详情 / 回放）。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
import yaml
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.rules import router as rules_router
from backend.core.modules.metric.models import MetricDefinition
from backend.core.modules.metric.service import MetricService
from backend.core.modules.rule_mgmt.models import RuleVersion
from backend.core.modules.rule_mgmt.service import RuleService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

FIXTURE = Path(__file__).parent / "fixtures" / "db_connection_pressure.yaml"
_svc = RuleService()
OPERATOR = "pytest-m3rw"


def _code() -> str:
    return f"TESTRW_{uuid.uuid4().hex[:8].upper()}"


def _run(fn):
    @transactional()
    def _inner():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _inner()


def _body(code: str) -> dict:
    body = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    body["code"] = code
    return body


def _draft(code: str | None = None) -> dict:
    c = code or _code()
    return _run(lambda s: _svc.save_draft(s, _body(c), user=OPERATOR))


# ---------------------------------------------------------------- 列表

def test_list_versions_filter_and_paging() -> None:
    code = _code()
    ids = [_draft(code)["rule_version_id"] for _ in range(3)]
    other = _draft()["rule_version_id"]

    out = _run(lambda s: _svc.list_versions(s, code=code, page=1, page_size=2))
    assert out["total"] == 3 and len(out["items"]) == 2
    # 新版本在前
    assert out["items"][0].rule_version_id == ids[-1]
    page2 = _run(lambda s: _svc.list_versions(s, code=code, page=2, page_size=2))
    assert [rv.rule_version_id for rv in page2["items"]] == [ids[0]]

    drafts = _run(lambda s: _svc.list_versions(s, code=code, status="DRAFT"))
    assert {rv.code for rv in drafts["items"]} == {code}
    published = _run(lambda s: _svc.list_versions(s, code=code, status="PUBLISHED"))
    assert published["items"] == []

    all_ids = {other, *ids}
    assert _run(lambda s: _svc.list_versions(s, page=1, page_size=500))["total"] >= 4
    assert other in all_ids


# ---------------------------------------------------------------- 草稿更新

def test_update_body_cas_and_draft_only() -> None:
    draft = _draft()
    rv_id = draft["rule_version_id"]
    code = _run(lambda s: s.get(RuleVersion, rv_id).code)
    body = _body(code)
    body["conclusion"]["code"] = "test_pressure_edited"
    out = _run(lambda s: _svc.update_body(
        s, rv_id, body, user=OPERATOR, expected_revision=1))
    assert out["status"] == "DRAFT" and out["revision"] == 2
    assert _run(
        lambda s: s.get(RuleVersion, rv_id).body_json["conclusion"]["code"]
    ) == "test_pressure_edited"

    with pytest.raises(ApiError) as stale:
        _run(lambda s: _svc.update_body(
            s, rv_id, body, user=OPERATOR, expected_revision=1))
    assert stale.value.code == "COMMON-1409"
    assert stale.value.details["actual_revision"] == 2

    # 不带 expected_revision 时不做 CAS，仅递增修订号
    out2 = _run(lambda s: _svc.update_body(s, rv_id, body, user=OPERATOR))
    assert out2["revision"] == 3

    _run(lambda s: _svc.publish(s, rv_id, user=OPERATOR, expected_revision=3))
    with pytest.raises(ApiError) as immut:
        _run(lambda s: _svc.update_body(s, rv_id, body, user=OPERATOR))
    assert immut.value.code == "RULE-1004"


# ---------------------------------------------------------------- 发布/回放链路

def test_publish_replay_disable_enable_chain() -> None:
    metric_name = f"testrw.{uuid.uuid4().hex[:10]}"
    code = _code()
    body = {
        "code": code, "version": 1, "enabled": True,
        "scope": {"environment": "production"},
        "trigger": {"event_type": "test_anchor"},
        "conditions": {"all": [
            {"metric": None, "operator": "gte", "value": 90, "duration_s": 300,
             "min_coverage_ratio": 0.8, "max_sample_gap_s": 90},
        ]},
        "conclusion": {"code": "test_pressure", "severity": "high"},
        "evidence": {"required": ["anchor_alert", "symptom_alert"]},
    }

    def _flow(s):
        md = MetricDefinition(
            name=metric_name, unit="percent", sample_period_s=60,
            source_type="CONNECTOR", aggregation="AVG", missing_policy="UNKNOWN",
            created_by=OPERATOR,
        )
        s.add(md)
        s.flush()
        body["conditions"]["all"][0]["metric"] = metric_name
        draft = _svc.save_draft(s, body, user=OPERATOR)
        _svc.publish(s, draft["rule_version_id"], user=OPERATOR, expected_revision=1)
        base = datetime.now(UTC).replace(second=0, microsecond=0)
        MetricService().ingest_samples(s, [
            {"metric_id": md.metric_id, "asset_id": 991001,
             "ts": base + timedelta(seconds=60 * i), "value": 95.0,
             "source_batch": f"TESTRW-{uuid.uuid4().hex[:6]}"}
            for i in range(6)
        ])
        return draft["rule_version_id"], base

    rv_id, base = _run(_flow)

    listed = _run(lambda s: _svc.list_versions(s, code=code, status="PUBLISHED"))
    assert [rv.rule_version_id for rv in listed["items"]] == [rv_id]

    out = _run(lambda s: _svc.replay(
        s, rv_id, start=base, end=base + timedelta(seconds=360), asset_id=991001))
    assert out["verdict"] == "TRUE"
    assert out["conclusion"] == "SUSPECTED"
    assert out["create_ticket_intent"] is True
    assert out["differs_from_baseline"] is False
    assert out["condition_details"]

    disabled = _run(lambda s: _svc.disable(
        s, rv_id, user=OPERATOR, expected_revision=2))
    assert disabled["status"] == "DISABLED"
    assert _run(lambda s: _svc.list_versions(
        s, code=code, status="DISABLED"))["total"] == 1
    replayed = _run(lambda s: _svc.replay(
        s, rv_id, start=base, end=base + timedelta(seconds=360), asset_id=991001))
    assert replayed["verdict"] == "TRUE"  # 停用不阻断历史回放

    enabled = _run(lambda s: _svc.disable(
        s, rv_id, user=OPERATOR, expected_revision=3, enable=True))
    assert enabled["status"] == "PUBLISHED"


# ---------------------------------------------------------------- 回滚（发布新版→停用新版→启用旧版）

def test_version_rollback_by_disable_enable() -> None:
    code = _code()
    v1 = _draft(code)["rule_version_id"]
    _run(lambda s: _svc.publish(s, v1, user=OPERATOR, expected_revision=1))
    v2 = _draft(code)["rule_version_id"]
    _run(lambda s: _svc.publish(s, v2, user=OPERATOR, expected_revision=1))

    published = _run(lambda s: _svc.list_versions(s, code=code, status="PUBLISHED"))
    assert {rv.rule_version_id for rv in published["items"]} == {v1, v2}

    # 回滚：停用新版，旧版保持 PUBLISHED 即为生效版本
    _run(lambda s: _svc.disable(s, v2, user=OPERATOR, expected_revision=2))
    active = _run(lambda s: _svc.list_versions(s, code=code, status="PUBLISHED"))
    assert [rv.rule_version_id for rv in active["items"]] == [v1]
    assert _run(lambda s: s.get(RuleVersion, v2).status) == "DISABLED"
    assert _run(lambda s: s.get(RuleVersion, v1).status) == "PUBLISHED"


# ---------------------------------------------------------------- REST

def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "jti": f"t-{uuid.uuid4().hex[:8]}",
         "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def test_rules_rest_workbench() -> None:
    code = _code()
    created = _run(lambda s: _svc.save_draft(s, _body(code), user=OPERATOR))
    rv_id = created["rule_version_id"]

    app = FastAPI()
    app.include_router(rules_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"rule:read", "rule:draft", "rule:publish"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        client = TestClient(app, raise_server_exceptions=True)
        hdr = {"Authorization": f"Bearer {_token()}"}

        lst = client.get("/api/v1/rules", headers=hdr,
                         params={"code": code, "page": 1, "page_size": 10})
        assert lst.status_code == 200
        payload = lst.json()
        assert payload["total"] == 1
        row = payload["data"][0]
        assert row["rule_version_id"] == rv_id and row["revision"] == 1
        assert row["status"] == "DRAFT"

        body = _body(code)
        body["conclusion"]["code"] = "test_pressure_rest"
        put = client.put(f"/api/v1/rules/{rv_id}/draft", headers=hdr,
                         json={"body": body, "expected_revision": 1})
        assert put.status_code == 200
        assert put.json()["data"]["revision"] == 2

        conflict = client.put(f"/api/v1/rules/{rv_id}/draft", headers=hdr,
                              json={"body": body, "expected_revision": 1})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "COMMON-1409"

        detail = client.get(f"/api/v1/rules/{rv_id}", headers=hdr)
        assert detail.status_code == 200
        assert detail.json()["data"]["body"]["conclusion"]["code"] == "test_pressure_rest"

        pub = client.post(f"/api/v1/rules/{rv_id}/publish", headers=hdr,
                          json={"expected_revision": 2})
        assert pub.status_code == 200 and pub.json()["data"]["status"] == "PUBLISHED"

        start = datetime.now(UTC) - timedelta(hours=1)
        rep = client.post(f"/api/v1/rules/{rv_id}/replays", headers=hdr,
                          json={"start": start.isoformat(),
                                "end": (start + timedelta(minutes=10)).isoformat()})
        assert rep.status_code == 200
        rep_body = rep.json()["data"]
        assert rep_body["verdict"] in {"TRUE", "FALSE", "UNKNOWN"}
        assert "condition_details" in rep_body and "missing_evidence" in rep_body
        assert "differs_from_baseline" in rep_body

        dis = client.post(f"/api/v1/rules/{rv_id}/disable", headers=hdr,
                          json={"expected_revision": 3})
        assert dis.status_code == 200 and dis.json()["data"]["status"] == "DISABLED"

        en = client.post(f"/api/v1/rules/{rv_id}/enable", headers=hdr,
                         json={"expected_revision": 4})
        assert en.status_code == 200 and en.json()["data"]["status"] == "PUBLISHED"
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
