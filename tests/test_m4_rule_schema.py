"""M4-15 规则可视化字段目录（DSL → Schema）。

覆盖：字段目录由草稿 Schema/注册表派生（条件类型、枚举、必填、范围、实现子集）、
默认草稿可直接通过发布校验、REST `/rules/dsl-schema`（401/403/200）。
"""

from __future__ import annotations

import time
import uuid

import jwt
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.rules import router as rules_router
from backend.core.engines.rule.validator import (
    ASSET_OPERATORS,
    EVIDENCE_IMPLEMENTED,
    OPERATORS,
    RELATIONSHIPS,
    RuleValidator,
    dsl_catalog,
)
from backend.shared.common.errors import ApiError
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver


def test_catalog_derived_from_dsl():
    catalog = dsl_catalog()
    assert catalog["schema_version"].startswith("diagnostic-rule/")
    assert catalog["combinators"] == ["all", "any", "not"]
    assert catalog["limits"]["topology_max_depth"] == 3
    assert catalog["limits"]["condition_min_items"] == 1

    kinds = {item["kind"]: item for item in catalog["condition_kinds"]}
    assert set(kinds) == {"metric", "alert_type", "asset_attr"}

    metric_fields = {f["key"]: f for f in kinds["metric"]["fields"]}
    assert metric_fields["operator"]["type"] == "enum"
    assert set(metric_fields["operator"]["options"]) == OPERATORS
    assert metric_fields["value"]["type"] == "number_or_range"
    assert metric_fields["value"]["required"] is True
    assert metric_fields["min_coverage_ratio"]["min"] == 0
    assert metric_fields["min_coverage_ratio"]["max"] == 1

    asset_fields = {f["key"]: f for f in kinds["asset_attr"]["fields"]}
    assert set(asset_fields["operator"]["options"]) == ASSET_OPERATORS
    assert asset_fields["asset_attr"]["required"] is True

    sections = {item["section"]: item for item in catalog["sections"]}
    assert {"basic", "scope", "trigger", "time", "topology",
            "conclusion", "evidence", "exclusions", "actions"} <= set(sections)
    trigger = {f["key"]: f for f in sections["trigger"]["fields"]}
    assert trigger["event_type"]["required"] is True
    evidence = {f["key"]: f for f in sections["evidence"]["fields"]}
    assert "change_event" in evidence["required"]["options"]
    assert evidence["required"]["required"] is True
    topology = {f["key"]: f for f in sections["topology"]["fields"]}
    assert topology["relationship"]["options"] == sorted(RELATIONSHIPS)
    assert topology["max_depth"]["max"] == 3

    assert set(catalog["implemented"]["evidence_required"]) == EVIDENCE_IMPLEMENTED
    assert "change_event" not in catalog["implemented"]["evidence_required"]


def test_default_draft_passes_publish_validation():
    catalog = dsl_catalog()
    draft = catalog["default_draft"]
    validator = RuleValidator()
    assert validator.draft_validate(draft) == []
    assert validator.publish_validate(draft) == []
    validator.compile(draft)


# ---- REST ---------------------------------------------------------------
def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": "pytest-rdsl",
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _client(permissions: frozenset[str]) -> TestClient:
    app = FastAPI()
    app.include_router(rules_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=permissions,
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_rule_schema_rest():
    api = _client(frozenset({"rule:read"}))
    try:
        response = api.get("/api/v1/rules/dsl-schema",
                           headers={"Authorization": f"Bearer {_token()}"})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["limits"]["topology_max_depth"] == 3
        assert data["default_draft"]["trigger"]["event_type"]

        no_auth = api.get("/api/v1/rules/dsl-schema")
        assert no_auth.status_code == 401
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def test_rule_schema_forbidden():
    api = _client(frozenset())
    try:
        response = api.get("/api/v1/rules/dsl-schema",
                           headers={"Authorization": f"Bearer {_token()}"})
        assert response.status_code == 403
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
