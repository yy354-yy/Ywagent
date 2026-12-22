"""模型配额与高级路由 REST（M4-04；07 §2 model；06 §12.3/12.5/12.6）。

- GET/POST /api/v1/model-quotas            配额列表/登记（主体 USER/APP）
- GET      /api/v1/model-quotas/{id}       详情
- PATCH    /api/v1/model-quotas/{id}       更新（CAS expected_revision）
- POST     /api/v1/model-quotas/check      调用前配额检查（日 token/QPS）
- GET      /api/v1/model-usage             按主体/时间窗汇总用量
- GET      /api/v1/model-routes            路由列表（含主/回退模型名与供应方）
- GET      /api/v1/model-configs           模型配置清单（只读，供回退选择）
- PATCH    /api/v1/model-routes/{id}       更新回退配置/配额引用/优先级/启停（同能力、不得与主模型相同）
- GET      /api/v1/model-providers/{id}/models  读取供应商 /models 可用模型清单（只读探测）
- POST     /api/v1/model-configs/test      存前试连单个模型（按能力发一次最小真实调用）

能力（capability）：CHAT / EMBEDDING / RERANK / OCR（M4-41 新增 OCR）。

权限码：model:read（读）/ model:manage（维护）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.model.catalog_service import ModelCatalogService
from backend.core.modules.model.service import SUBJECT_APP, SUBJECT_USER, ModelQuotaService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(tags=["model"])

_svc = ModelQuotaService()
_catalog = ModelCatalogService()

_SUBJECT_PATTERN = f"^({SUBJECT_USER}|{SUBJECT_APP})$"


class QuotaIn(BaseModel):
    subject_type: str = Field(pattern=_SUBJECT_PATTERN)
    subject_ref: str = Field(min_length=1, max_length=128)
    max_concurrency: int = Field(default=2, ge=1, le=1000)
    daily_token_limit: int | None = Field(default=None, ge=0)
    qps_limit: int | None = Field(default=None, ge=1, le=100000)
    alert_threshold_pct: int = Field(default=80, ge=1, le=100)
    enabled: bool = True


class QuotaPatchIn(BaseModel):
    max_concurrency: int | None = Field(default=None, ge=1, le=1000)
    daily_token_limit: int | None = Field(default=None, ge=0)
    qps_limit: int | None = Field(default=None, ge=1, le=100000)
    alert_threshold_pct: int | None = Field(default=None, ge=1, le=100)
    enabled: bool | None = None
    expected_revision: int = Field(ge=1)


class QuotaCheckIn(BaseModel):
    subject_type: str = Field(pattern=_SUBJECT_PATTERN)
    subject_ref: str = Field(min_length=1, max_length=128)
    estimated_tokens: int = Field(default=0, ge=0)


class RoutePatchIn(BaseModel):
    fallback_config_id: int | None = Field(default=None, ge=1)
    quota_ref: str | None = Field(default=None, max_length=128)
    priority: int | None = Field(default=None, ge=0)
    enabled: bool | None = None


# ---- M4-19 模型接入：供应商 / 模型 / 路由 ------------------------------------
_CAPABILITY_PATTERN = "^(CHAT|EMBEDDING|RERANK|OCR|OTHER)$"


class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=2048)
    enabled: bool = True


class ProviderPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=2048)
    clear_api_key: bool = False
    enabled: bool | None = None


class ProviderTestIn(BaseModel):
    base_url: str = Field(min_length=1, max_length=512)
    api_key: str | None = Field(default=None, max_length=2048)


class ConfigIn(BaseModel):
    provider_id: int = Field(ge=1)
    capability: str = Field(pattern=_CAPABILITY_PATTERN)
    model_name: str = Field(min_length=1, max_length=256)
    max_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    params: dict[str, Any] | None = None
    enabled: bool = True
    make_default_route: bool = True
    route_key: str | None = Field(default=None, max_length=64)
    priority: int = Field(default=100, ge=0)


class ConfigPatchIn(BaseModel):
    provider_id: int | None = Field(default=None, ge=1)
    capability: str | None = Field(default=None, pattern=_CAPABILITY_PATTERN)
    model_name: str | None = Field(default=None, min_length=1, max_length=256)
    max_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    params: dict[str, Any] | None = None
    enabled: bool | None = None


class ConfigTestIn(BaseModel):
    provider_id: int = Field(ge=1)
    capability: str = Field(pattern=_CAPABILITY_PATTERN)
    model_name: str = Field(min_length=1, max_length=256)
    max_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    params: dict[str, Any] | None = None


class RouteIn(BaseModel):
    capability: str = Field(pattern=_CAPABILITY_PATTERN)
    config_id: int = Field(ge=1)
    route_key: str | None = Field(default=None, max_length=64)
    priority: int = Field(default=100, ge=0)
    fallback_config_id: int | None = Field(default=None, ge=1)
    quota_ref: str | None = Field(default=None, max_length=128)
    enabled: bool = True


def _parse_ts(value: str, field: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "bad_iso8601"}) from exc
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


@router.get("/model-quotas")
def list_quotas(
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_quotas(current_session())

    return {"data": _run()}


@router.post("/model-quotas")
def create_quota(
    body: QuotaIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_quota(
            current_session(), subject_type=body.subject_type,
            subject_ref=body.subject_ref,
            max_concurrency=body.max_concurrency,
            daily_token_limit=body.daily_token_limit,
            qps_limit=body.qps_limit,
            alert_threshold_pct=body.alert_threshold_pct,
            enabled=body.enabled, operator=user.username or "api")

    return {"data": _run()}


@router.post("/model-quotas/check")
def check_quota(
    body: QuotaCheckIn,
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.check(
            current_session(), subject_type=body.subject_type,
            subject_ref=body.subject_ref,
            estimated_tokens=body.estimated_tokens)

    return {"data": _run()}


@router.get("/model-quotas/{quota_id}")
def get_quota(
    quota_id: int,
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_quota(current_session(), quota_id)

    return {"data": _run()}


@router.patch("/model-quotas/{quota_id}")
def update_quota(
    quota_id: int,
    body: QuotaPatchIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude={"expected_revision"}, exclude_none=True)
        return _svc.update_quota(
            current_session(), quota_id,
            expected_revision=body.expected_revision, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}


@router.get("/model-usage")
def model_usage(
    subject_type: str = Query(pattern=_SUBJECT_PATTERN),
    subject_ref: str = Query(min_length=1, max_length=128),
    start: str = Query(...),
    end: str = Query(...),
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    start_dt, end_dt = _parse_ts(start, "start"), _parse_ts(end, "end")
    if start_dt >= end_dt:
        raise ApiError("COMMON-0422", details={"reason": "start_not_before_end"})

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.usage_summary(
            current_session(), subject_type=subject_type,
            subject_ref=subject_ref, start=start_dt, end=end_dt)

    return {"data": _run()}


@router.get("/model-routes")
def list_routes(
    capability: str | None = Query(default=None, max_length=16),
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_routes(current_session(), capability=capability)

    return {"data": _run()}


@router.get("/model-configs")
def list_configs(
    capability: str | None = Query(default=None, max_length=16),
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    """模型配置清单（只读）：路由页选择主/回退模型时使用，不暴露密钥。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_configs(current_session(), capability=capability)

    return {"data": _run()}


@router.get("/model-capability-specs")
def capability_specs(
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    """按能力返回模型配置字段规格（M4-43）。

    前端用它渲染「先选模型类型、再显示该类型专属字段」的表单；
    后端 create/update 用同一份定义校验，避免前后端两套字段。
    """
    from backend.core.modules.model.capability_specs import specs_payload

    return {"data": specs_payload()}


@router.patch("/model-routes/{route_id}")
def update_route(
    route_id: int,
    body: RoutePatchIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude_none=True)
        return _svc.update_route(
            current_session(), route_id, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}


# ---- M4-19 模型接入：供应商 / 模型配置 / 路由 --------------------------------
@router.get("/model-providers")
def list_providers(
    _user: AuthContext = Depends(require_permission("model:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _catalog.list_providers(current_session())

    return {"data": _run()}


@router.post("/model-providers")
def create_provider(
    body: ProviderIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.create_provider(
            current_session(), name=body.name, base_url=body.base_url,
            api_key=body.api_key, enabled=body.enabled,
            operator=user.username or "api")

    return {"data": _run()}


@router.post("/model-providers/test")
def test_provider_params(
    body: ProviderTestIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    """存前试连：只读 GET {base_url}/models，不写库、不回显密钥。"""
    return {"data": _catalog.test_params(
        base_url=body.base_url, api_key=body.api_key,
        operator=user.username or "api")}


@router.patch("/model-providers/{provider_id}")
def update_provider(
    provider_id: int,
    body: ProviderPatchIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude_unset=True)
        return _catalog.update_provider(
            current_session(), provider_id, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}


@router.delete("/model-providers/{provider_id}")
def delete_provider(
    provider_id: int,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.delete_provider(
            current_session(), provider_id, operator=user.username or "api")

    return {"data": _run()}


@router.post("/model-providers/{provider_id}/test")
def test_provider(
    provider_id: int,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.test_provider(
            current_session(), provider_id, operator=user.username or "api")

    return {"data": _run()}


@router.get("/model-providers/{provider_id}/models")
def list_provider_models(
    provider_id: int,
    capability: str | None = Query(default=None, description="CHAT/EMBEDDING/RERANK/OCR；留空返回全部"),
    _user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    """读取供应商 /models 的可用模型清单（只读探测，不回显密钥）。

    传 `capability` 时只返回该能力的候选（按模型名推断），
    供前端在「对话 / 向量 / 重排」之间切换时使用不同清单。
    """
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.list_remote_models(
            current_session(), provider_id, capability=capability or None)

    return {"data": _run()}


@router.post("/model-configs/test")
def test_config_params(
    body: ConfigTestIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    """存前试连单个模型：按能力发一次最小真实调用。

    不落库、不写 usage_log、不触发熔断；模型参数（max_tokens/temperature/
    params）与保存时同一套校验，便于先验证再创建/保存。
    """
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.test_config_params(
            current_session(), provider_id=body.provider_id,
            capability=body.capability, model_name=body.model_name,
            max_tokens=body.max_tokens, temperature=body.temperature,
            params=body.params, operator=user.username or "api")

    return {"data": _run()}


@router.post("/model-configs")
def create_config(
    body: ConfigIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.create_config(
            current_session(), provider_id=body.provider_id,
            capability=body.capability, model_name=body.model_name,
            max_tokens=body.max_tokens, temperature=body.temperature,
            params=body.params,
            enabled=body.enabled, make_default_route=body.make_default_route,
            route_key=body.route_key, priority=body.priority,
            operator=user.username or "api")

    return {"data": _run()}


@router.patch("/model-configs/{config_id}")
def update_config(
    config_id: int,
    body: ConfigPatchIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude_unset=True)
        return _catalog.update_config(
            current_session(), config_id, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}


@router.delete("/model-configs/{config_id}")
def delete_config(
    config_id: int,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.delete_config(
            current_session(), config_id, operator=user.username or "api")

    return {"data": _run()}


@router.post("/model-routes")
def create_route(
    body: RouteIn,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.create_route(
            current_session(), capability=body.capability,
            config_id=body.config_id, route_key=body.route_key,
            priority=body.priority, fallback_config_id=body.fallback_config_id,
            quota_ref=body.quota_ref, enabled=body.enabled,
            operator=user.username or "api")

    return {"data": _run()}



@router.post("/model-routes/{route_id}/set-default")
def set_default_model_route(
    route_id: int,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    """把平台默认候选路由（route_key 为空）设为该能力的默认。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.set_default_route(
            current_session(), route_id, operator=user.username)

    return {"data": _run()}

@router.delete("/model-routes/{route_id}")
def delete_route(
    route_id: int,
    user: AuthContext = Depends(require_permission("model:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _catalog.delete_route(
            current_session(), route_id, operator=user.username or "api")

    return {"data": _run()}
