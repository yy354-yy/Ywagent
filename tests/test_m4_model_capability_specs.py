"""M4-43 模型能力规格：按模型类型区分字段（前缀 TESTCAP / pytest-caps）。

覆盖：
1. 规格清单覆盖 5 类能力，CHAT 有 max_tokens/temperature 列、OCR 有专属参数；
2. `validate_params` 按能力校验：未知字段、枚举、范围、类型、非对象一律拒绝；
3. `create_config/update_config` 落库 params，换能力时清空旧能力参数；
4. REST：`GET /model-capability-specs` 需 model:read，`POST /model-configs` 带 params。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.model import router as model_router
from backend.core.modules.model.capability_specs import (
    allowed_param_keys,
    specs_payload,
    validate_params,
)
from backend.core.modules.model.catalog_service import ModelCatalogService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

OPERATOR = "pytest-caps"


def _run(fn):
    @transactional()
    def _inner():
        return fn(current_session())

    return _inner()


def _name(prefix: str = "TESTCAP") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


# ---- 1. 规格清单 -------------------------------------------------------------
def test_specs_payload_shapes() -> None:
    specs = {s["capability"]: s for s in specs_payload()}
    assert list(specs) == ["CHAT", "EMBEDDING", "RERANK", "OCR", "OTHER"]

    chat = specs["CHAT"]
    assert set(chat["columns"]) == {"max_tokens", "temperature"}
    assert chat["params"] == []

    assert specs["EMBEDDING"]["params"] == []
    assert allowed_param_keys("EMBEDDING") == []

    assert [f["key"] for f in specs["RERANK"]["params"]] == ["top_n"]

    ocr = specs["OCR"]
    assert [f["key"] for f in ocr["params"]] == [
        "model_version", "enable_formula", "enable_table", "parse_method"]
    version = next(f for f in ocr["params"] if f["key"] == "model_version")
    assert [o["value"] for o in version["options"]] == ["vlm", "pipeline"]
    assert version["default"] == "vlm"

    # 非 CHAT 能力不再暴露 max_tokens/temperature
    for cap in ("EMBEDDING", "RERANK", "OCR", "OTHER"):
        assert specs[cap]["columns"] == []


def test_validate_params_accepts_only_declared_fields() -> None:
    assert validate_params("OCR", None) == {}
    assert validate_params("OCR", {}) == {}
    cleaned = validate_params("OCR", {
        "model_version": "pipeline",
        "enable_formula": False,
        "enable_table": True,
        "parse_method": "ocr",
    })
    assert cleaned == {
        "model_version": "pipeline",
        "enable_formula": False,
        "enable_table": True,
        "parse_method": "ocr",
    }
    # 显式 null 视为「使用默认」，不落库
    assert validate_params("RERANK", {"top_n": None}) == {}
    assert validate_params("RERANK", {"top_n": 5}) == {"top_n": 5}


@pytest.mark.parametrize("capability, params, reason, field", [
    ("OCR", {"model_versions": "vlm"}, "unsupported_param", "params"),
    ("CHAT", {"top_n": 5}, "unsupported_param", "params"),
    ("OCR", {"model_version": "v9"}, "unsupported_value", "params.model_version"),
    ("OCR", {"enable_table": "yes"}, "expected_boolean", "params.enable_table"),
    ("OCR", {"parse_method": "pdf"}, "unsupported_value", "params.parse_method"),
    ("RERANK", {"top_n": 0}, "out_of_range", "params.top_n"),
    ("RERANK", {"top_n": 1001}, "out_of_range", "params.top_n"),
    ("RERANK", {"top_n": True}, "expected_integer", "params.top_n"),
])
def test_validate_params_rejects_invalid(
    capability: str, params: dict, reason: str, field: str,
) -> None:
    with pytest.raises(ApiError) as exc:
        validate_params(capability, params)
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["reason"] == reason
    assert exc.value.details["field"] == field


def test_validate_params_rejects_non_object() -> None:
    with pytest.raises(ApiError) as exc:
        validate_params("OCR", ["model_version"])
    assert exc.value.details["reason"] == "expected_object"


# ---- 2. 目录服务：落库与能力切换 ---------------------------------------------
@pytest.mark.usefixtures("kingbase_engine")
def test_config_params_persist_and_clear_on_capability_change() -> None:
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://ocr.example.com", operator=OPERATOR))
    created = _run(lambda s: svc.create_config(
        s, provider_id=provider["provider_id"], capability="OCR",
        model_name=_name("TESTCAP-model"),
        params={"model_version": "pipeline", "enable_table": False},
        make_default_route=False, operator=OPERATOR))
    config = created["config"]
    config_id = int(config["config_id"])
    assert config["params"] == {"model_version": "pipeline", "enable_table": False}
    assert config["max_tokens"] is None

    catalog = _run(lambda s: svc.list_providers(s))
    row = next(p for p in catalog if p["provider_id"] == provider["provider_id"])
    assert row["config_count"] == 1

    # 整体替换（不是合并）
    updated = _run(lambda s: svc.update_config(
        s, config_id, patch={"params": {"model_version": "vlm", "parse_method": "txt"}},
        operator=OPERATOR))
    assert updated["params"] == {"model_version": "vlm", "parse_method": "txt"}

    # 换成没有专属参数的能力：旧参数清空，避免脏数据
    moved = _run(lambda s: svc.update_config(
        s, config_id, patch={"capability": "EMBEDDING"}, operator=OPERATOR))
    assert moved["capability"] == "EMBEDDING"
    assert moved["params"] == {}

    # 新能力不接受旧能力字段
    with pytest.raises(ApiError) as exc:
        _run(lambda s: svc.update_config(
            s, config_id, patch={"params": {"model_version": "vlm"}}, operator=OPERATOR))
    assert exc.value.details["reason"] == "unsupported_param"


@pytest.mark.usefixtures("kingbase_engine")
def test_create_config_rejects_invalid_params() -> None:
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://ocr.example.com", operator=OPERATOR))
    with pytest.raises(ApiError) as exc:
        _run(lambda s: svc.create_config(
            s, provider_id=provider["provider_id"], capability="OCR",
            model_name=_name("TESTCAP-bad"),
            params={"ocr_model": "vlm"}, make_default_route=False, operator=OPERATOR))
    assert exc.value.details["reason"] == "unsupported_param"


# ---- 3. REST ---------------------------------------------------------------
def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


@pytest.mark.usefixtures("kingbase_engine")
def test_capability_specs_and_params_rest() -> None:
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://ocr.example.com", operator=OPERATOR))

    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"model:read", "model:manage"}),
        )

    app = FastAPI()
    app.include_router(model_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        client = TestClient(app, raise_server_exceptions=True)
        hdr = {"Authorization": f"Bearer {_token()}"}

        specs = client.get("/api/v1/model-capability-specs", headers=hdr)
        assert specs.status_code == 200, specs.text
        body = specs.json()["data"]
        assert [s["capability"] for s in body] == [
            "CHAT", "EMBEDDING", "RERANK", "OCR", "OTHER"]

        created = client.post("/api/v1/model-configs", headers=hdr, json={
            "provider_id": provider["provider_id"],
            "capability": "OCR",
            "model_name": _name("TESTCAP-rest"),
            "params": {"model_version": "vlm", "enable_formula": False},
            "make_default_route": False,
        })
        assert created.status_code == 200, created.text
        config = created.json()["data"]["config"]
        assert config["params"] == {"model_version": "vlm", "enable_formula": False}
        assert config["max_tokens"] is None

        bad = client.post("/api/v1/model-configs", headers=hdr, json={
            "provider_id": provider["provider_id"],
            "capability": "OCR",
            "model_name": _name("TESTCAP-rest-bad"),
            "params": {"model_version": "v9"},
            "make_default_route": False,
        })
        assert bad.status_code == 422
        assert bad.json()["details"]["reason"] == "unsupported_value"
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
