"""规则域 REST 端点（M1-RU；03 §4、07 §2.0）——Router 只做参数校验与 Service 调用。

端点（任务卡 RU-03）：
- POST /api/v1/rules/drafts                     保存草稿（返回 validation_issues + 版本）
- POST /api/v1/rules/{rule_version_id}/publish  发布（严格校验 + DAG）
- POST /api/v1/rules/{rule_version_id}/disable  停用（CAS）
- POST /api/v1/rules/{rule_version_id}/enable   重新启用（CAS）
- POST /api/v1/rules/{id}/replays               回放（YAML 回放：单规则单窗口）
- POST /api/v1/rules/import-yaml                YAML 导入草稿（RU-05）
- GET  /api/v1/rules/{rule_version_id}          读回草稿/版本（透传 x_extensions）

权限码：rule:read / rule:draft / rule:publish（shared/security/permissions.py 已登记）。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from backend.core.modules.rule_mgmt.service import RuleService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/rules", tags=["rule"])

_svc = RuleService()


class DraftBody(BaseModel):
    body: dict
    rule_deps: list[str] | None = None  # 规则间依赖（规则编码），DAG 发布期检测


class PublishBody(BaseModel):
    expected_revision: int


class DisableBody(BaseModel):
    expected_revision: int


class ReplayBody(BaseModel):
    start: str
    end: str
    asset_id: int | None = None


class ImportYamlBody(BaseModel):
    yaml: str


class DraftUpdateBody(BaseModel):
    body: dict
    expected_revision: int | None = None


def _operator(user: AuthContext) -> str:
    """操作者标识：username 缺失（老令牌/异常 claims）时退化为 user:<id>。

    KingbaseES 兼容模式下空串等价 NULL，会撞 created_by NOT NULL，
    因此这里不允许返回空串。
    """
    return (getattr(user, "username", "") or "").strip() or f"user:{user.user_id}"


def _parse_ts(value: str, field: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        from backend.shared.common.errors import ApiError

        raise ApiError("COMMON-0422", details={"field": field, "reason": "bad_iso8601"}) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@router.post("/drafts")
def save_draft(payload: DraftBody,
               user: AuthContext = Depends(require_permission("rule:draft"))) -> dict:
    """保存草稿（宽松校验；违规返回 validation_issues，不阻断保存）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.save_draft(current_session(), payload.body, user=_operator(user),
                               rule_deps=payload.rule_deps)

    return {"data": _run()}


@router.get("/rule-sets")
def list_rule_sets(
    user: AuthContext = Depends(require_permission("rule:read")),
) -> dict:
    """规则集列表（智能体配置页下拉选择用）。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_rule_sets(current_session())

    return {"data": _run()}


@router.get("")
def list_rules(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    code: str | None = None,
    status: str | None = None,
    user: AuthContext = Depends(require_permission("rule:read")),
) -> dict:
    """规则版本列表（M3-02 构建页）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.list_versions(current_session(), code=code, status=status,
                                  page=page, page_size=page_size)

    data = _run()
    return {
        "data": [{
            "rule_version_id": rv.rule_version_id, "code": rv.code,
            "version": rv.version, "status": rv.status, "priority": rv.priority,
            "revision": rv.revision,
            "published_at": rv.published_at.isoformat() if rv.published_at else None,
            "created_at": rv.created_at.isoformat() if rv.created_at else None,
        } for rv in data["items"]],
        "page": data["page"], "page_size": data["page_size"], "total": data["total"],
    }


@router.post("/import-yaml")
def import_yaml(payload: ImportYamlBody,
                user: AuthContext = Depends(require_permission("rule:draft"))) -> dict:
    """YAML 导入草稿（RU-05）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.import_yaml(current_session(), payload.yaml, user=_operator(user))

    return {"data": _run()}


@router.post("/{rule_version_id}/publish")
def publish(rule_version_id: int, payload: PublishBody,
            user: AuthContext = Depends(require_permission("rule:publish"))) -> dict:
    """发布（DRAFT → PUBLISHED；严格校验 + 语义 + DAG 循环检测）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.publish(current_session(), rule_version_id,
                            user=_operator(user), expected_revision=payload.expected_revision)

    return {"data": _run()}


@router.post("/{rule_version_id}/disable")
def disable(rule_version_id: int, payload: DisableBody,
            user: AuthContext = Depends(require_permission("rule:publish"))) -> dict:
    """停用（PUBLISHED → DISABLED，CAS）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.disable(current_session(), rule_version_id,
                            user=_operator(user), expected_revision=payload.expected_revision)

    return {"data": _run()}


@router.post("/{rule_version_id}/enable")
def enable(rule_version_id: int, payload: DisableBody,
           user: AuthContext = Depends(require_permission("rule:publish"))) -> dict:
    """重新启用（DISABLED → PUBLISHED，CAS）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.disable(current_session(), rule_version_id,
                            user=_operator(user), expected_revision=payload.expected_revision,
                            enable=True)

    return {"data": _run()}


@router.post("/{rule_version_id}/replays", status_code=200)
def replay(rule_version_id: int, payload: ReplayBody,
           user: AuthContext = Depends(require_permission("rule:read"))) -> dict:
    """回放（M1 简版：对指定时间窗证据重跑 evaluate，返回与基线差异）。"""
    start, end = _parse_ts(payload.start, "start"), _parse_ts(payload.end, "end")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.replay(current_session(), rule_version_id,
                           start=start, end=end, asset_id=payload.asset_id)

    return {"data": _run()}


@router.put("/{rule_version_id}/draft")
def update_draft(rule_version_id: int, payload: DraftUpdateBody,
                 user: AuthContext = Depends(require_permission("rule:draft"))) -> dict:
    """更新草稿体（仅 DRAFT；expected_revision 提供时做 CAS）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.update_body(current_session(), rule_version_id, payload.body,
                                user=_operator(user),
                                expected_revision=payload.expected_revision)

    return {"data": _run()}


@router.patch("/{rule_version_id}/draft")
def patch_draft(rule_version_id: int, payload: DraftUpdateBody,
                user: AuthContext = Depends(require_permission("rule:draft"))) -> dict:
    """PATCH 语义：与 PUT 等价（前端统一调用 PATCH 时可用）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.update_body(current_session(), rule_version_id, payload.body,
                                user=_operator(user),
                                expected_revision=payload.expected_revision)

    return {"data": _run()}


@router.get("/absence-states")
def list_absence_states(
    rule_version_id: int | None = None,
    state: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    user: AuthContext = Depends(require_permission("rule:read")),
) -> dict:
    """缺席判定状态（M3-06；四态与缺席期幂等键）。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_absence_states(
            current_session(), rule_version_id=rule_version_id, state=state, limit=limit)

    return {"data": _run()}


class AbsenceEvaluateBody(BaseModel):
    asset_ids: list[int] | None = None


@router.post("/{rule_version_id}/absence-evaluate")
def evaluate_absence(
    rule_version_id: int, payload: AbsenceEvaluateBody,
    user: AuthContext = Depends(require_permission("rule:read")),
) -> dict:
    """立即评估缺席规则（周期任务外的补判入口；asset_ids 缺省取规则 scope）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.evaluate_absence(
            current_session(), rule_version_id, asset_ids=payload.asset_ids,
            actor=user.username or "api")

    return {"data": _run()}


@router.post("/absence-evaluate")
def evaluate_all_absences(
    user: AuthContext = Depends(require_permission("rule:read")),
) -> dict:
    """全量评估启用中的缺席规则（周期任务 absence_rule_evaluator 的手动触发）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.evaluate_due_absences(
            current_session(), actor=user.username or "api")

    return {"data": _run()}


@router.get("/dsl-schema")
def rule_dsl_schema(
    user: AuthContext = Depends(require_permission("rule:read")),
) -> dict:
    """规则可视化字段目录（M4-15；枚举/必填/范围由后端 DSL 派生）。"""
    return {"data": _svc.dsl_schema()}


@router.delete("/{rule_version_id}")
def delete_rule_version(
    rule_version_id: int,
    expected_revision: int | None = Query(default=None, ge=1),
    user: AuthContext = Depends(require_permission("rule:draft")),
) -> dict:
    """删除规则版本（发布中需先停用；被诊断引用时拒绝）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.delete_version(
            current_session(), rule_version_id,
            user=_operator(user), expected_revision=expected_revision)

    return {"data": _run()}


@router.get("/{rule_version_id}")
def get_rule_version(rule_version_id: int,
                     user: AuthContext = Depends(require_permission("rule:read"))) -> dict:
    """读回版本（草稿 x_extensions 原样透传，07 §7 验收链第 2 条）。"""

    @transactional()
    def _run() -> dict:
        from backend.core.modules.rule_mgmt.models import RuleVersion
        from backend.shared.persistence.base import current_session

        rv = current_session().get(RuleVersion, rule_version_id)
        if rv is None:
            from backend.shared.common.errors import ApiError

            raise ApiError("COMMON-0404", details={"rule_version_id": rule_version_id})
        return {
            "rule_version_id": rv.rule_version_id, "code": rv.code,
            "version": rv.version, "status": rv.status,
            "body": rv.body_json, "revision": rv.revision,
        }

    return {"data": _run()}
