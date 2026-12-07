"""服务授权管理面（M4-12）：用户/角色 × 知识集/资产范围/工具集/智能体。

设计口径（03 §20 四维授权）：
- 主体：USER / ROLE；资源：DATA(KNOWLEDGE_SET/ASSET)、TOOL(TOOL_SET)、ASSISTANT(ASSISTANT)。
- 资产范围在写入时展开为逐资产 ASSET 授权（现有事件/拓扑取数按 ASSET 裁剪），
  并在 `scope_json.asset_scope_id` 留痕，页面按范围聚合展示。
- 全量替换语义：缺失项置 REVOKED（保留历史），只递增受影响的 perm_version。
- 生效状态：知识集与资产已接入运行期裁剪；工具集与智能体授权当前为登记态，
  catalog 的 `dimensions[].enforced` 会明确标注，避免页面误报“已生效”。

权限码：authorization:manage（与角色/权限管理一致）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import bindparam, text

from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/service-authorizations", tags=["authorization"])

DIMENSIONS: list[dict[str, Any]] = [
    {"grant_dim": "DATA", "resource_type": "KNOWLEDGE_SET", "label": "知识集",
     "enforced": True, "note": "检索按用户有效知识集裁剪（resource_grant）"},
    {"grant_dim": "DATA", "resource_type": "ASSET", "label": "资产范围",
     "enforced": True,
     "note": "写入时展开为逐资产授权，事件/拓扑证据按 ASSET 裁剪"},
    {"grant_dim": "TOOL", "resource_type": "TOOL_SET", "label": "工具集",
     "enforced": False,
     "note": "当前运行期按工具权限码校验；工具集授权为登记态，待执行器接入"},
    {"grant_dim": "ASSISTANT", "resource_type": "ASSISTANT", "label": "智能体",
     "enforced": False,
     "note": "当前按 assistant:* 权限码与发布指针控制；智能体授权为登记态"},
]


class SubjectGrantsIn(BaseModel):
    """主体服务授权的全量替换请求（空数组即清空该维度）。"""

    knowledge_set_ids: list[int] = Field(default_factory=list)
    asset_scope_ids: list[int] = Field(default_factory=list)
    tool_set_ids: list[int] = Field(default_factory=list)
    assistant_ids: list[int] = Field(default_factory=list)


def _operator(user: AuthContext) -> str:
    return user.username or "api"


def _authorization():
    from backend.core.modules.authorization.service import AuthorizationService

    return AuthorizationService


def _subject(subject_type: str, subject_id: int) -> tuple[str, int]:
    st = str(subject_type or "").upper()
    if st not in ("USER", "ROLE"):
        raise ApiError("COMMON-0422", details={
            "field": "subject_type", "allowed": ["USER", "ROLE"]})
    return st, int(subject_id)


@router.get("/catalog")
def service_authorization_catalog(
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    """主体与资源目录（用户/角色、知识集、资产范围、工具集、智能体、维度说明）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        from backend.core.modules.assistant.service import AssistantService
        from backend.core.modules.identity.service import IdentityService
        from backend.core.modules.knowledge.service import KnowledgeService

        session = current_session()
        authz = _authorization()
        users = IdentityService().list_users(page=1, page_size=500)["items"]
        roles = authz.list_roles(session)
        knowledge_sets = KnowledgeService().list_knowledge_sets(
            session, include_disabled=True)
        scopes = AssistantService().list_asset_scopes()
        tool_sets = AssistantService().list_tool_sets()
        assistants = AssistantService().list_configs()
        return {
            "subjects": {
                "users": [{
                    "user_id": int(u["user_id"]), "username": u["username"],
                    "display_name": u.get("display_name"), "status": u["status"],
                    "roles": list(u.get("roles") or []),
                } for u in users],
                "roles": [{
                    "role_id": int(r["role_id"]), "code": r["code"],
                    "name": r["name"], "status": r["status"],
                } for r in roles],
            },
            "resources": {
                "knowledge_sets": [{
                    "ks_id": int(k["ks_id"]), "name": k["name"],
                    "status": k["status"], "category": k.get("category"),
                    "grade": k.get("grade"),
                } for k in knowledge_sets],
                "asset_scopes": [{
                    "scope_id": int(s["scope_id"]), "name": s["name"],
                    "status": s["status"], "business": s.get("business"),
                    "environments": list(s.get("environments") or []),
                    "asset_count": len(s.get("asset_ids") or []),
                } for s in scopes],
                "tool_sets": [{
                    "tool_set_id": int(t["tool_set_id"]), "name": t["name"],
                    "status": t["status"], "tools": list(t.get("tools") or []),
                } for t in tool_sets],
                "assistants": [{
                    "config_id": int(c["config_id"]), "name": c["name"],
                    "status": c["status"],
                } for c in assistants],
            },
            "dimensions": DIMENSIONS,
        }

    return {"data": _run()}


@router.get("")
def list_service_authorizations(
    subject_type: str | None = None,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    """有 ACTIVE 服务授权的主体汇总（矩阵左栏）。"""

    @transactional()
    def _run() -> list:
        from backend.shared.persistence.base import current_session

        session = current_session()
        authz = _authorization()
        st = str(subject_type).upper() if subject_type else None
        rows = [r for r in authz.list_grant_subjects(session)
                if st is None or r["subject_type"] == st]
        labels_user = authz.subject_labels(
            session, "USER", [r["subject_id"] for r in rows if r["subject_type"] == "USER"])
        labels_role = authz.subject_labels(
            session, "ROLE", [r["subject_id"] for r in rows if r["subject_type"] == "ROLE"])
        for row in rows:
            labels = labels_user if row["subject_type"] == "USER" else labels_role
            row["subject_name"] = labels.get(row["subject_id"], f"#{row['subject_id']}")
        return rows

    return {"data": _run()}


def _build_detail(session: Any, subject_type: str, subject_id: int) -> dict:
    """主体当前授权（按资源类型分组，资产按范围聚合）。"""
    from backend.core.modules.assistant.service import AssistantService
    from backend.core.modules.knowledge.service import KnowledgeService

    authz = _authorization()
    grants = authz.list_grants(
        session, subject_type=subject_type, subject_id=subject_id,
        status="ACTIVE", page=1, page_size=2000)["items"]

    ks_ids: set[int] = set()
    tool_ids: set[int] = set()
    assistant_ids: set[int] = set()
    scopes: dict[int, int] = {}      # scope_id -> asset count
    loose_assets: set[int] = set()
    for g in grants:
        rid = g["resource_id"]
        if rid is None:
            continue
        if g["resource_type"] == "KNOWLEDGE_SET":
            ks_ids.add(int(rid))
        elif g["resource_type"] == "TOOL_SET":
            tool_ids.add(int(rid))
        elif g["resource_type"] == "ASSISTANT":
            assistant_ids.add(int(rid))
        elif g["resource_type"] == "ASSET":
            scope_id = int((g["scope_json"] or {}).get("asset_scope_id") or 0)
            if scope_id:
                scopes[scope_id] = scopes.get(scope_id, 0) + 1
            else:
                loose_assets.add(int(rid))

    ks_map = {int(k["ks_id"]): k for k in KnowledgeService().list_knowledge_sets(
        session, include_disabled=True)}
    scope_map = {int(s["scope_id"]): s for s in AssistantService().list_asset_scopes()}
    tool_map = {int(t["tool_set_id"]): t for t in AssistantService().list_tool_sets()}
    assistant_map = {int(c["config_id"]): c for c in AssistantService().list_configs()}
    labels = authz.subject_labels(session, subject_type, [subject_id])

    loose_names: dict[int, str] = {}
    if loose_assets:
        stmt = text(
            "SELECT asset_id, name FROM asset WHERE asset_id IN :ids"
        ).bindparams(bindparam("ids", expanding=True))
        rows = session.execute(stmt, {"ids": sorted(loose_assets)}).all()
        loose_names = {int(r[0]): str(r[1]) for r in rows}

    knowledge_sets: list[dict[str, Any]] = []
    for ks_id in sorted(ks_ids):
        item = ks_map.get(ks_id)
        if item is not None:
            knowledge_sets.append({
                "ks_id": ks_id, "name": item["name"], "status": item["status"],
                "category": item.get("category"), "grade": item.get("grade")})
    asset_scopes: list[dict[str, Any]] = []
    for scope_id, count in sorted(scopes.items()):
        item = scope_map.get(scope_id)
        if item is not None:
            asset_scopes.append({
                "scope_id": scope_id, "name": item["name"], "asset_count": count})
    tool_sets: list[dict[str, Any]] = []
    for tool_id in sorted(tool_ids):
        item = tool_map.get(tool_id)
        if item is not None:
            tool_sets.append({
                "tool_set_id": tool_id, "name": item["name"],
                "status": item["status"]})
    assistants: list[dict[str, Any]] = []
    for config_id in sorted(assistant_ids):
        item = assistant_map.get(config_id)
        if item is not None:
            assistants.append({
                "config_id": config_id, "name": item["name"],
                "status": item["status"]})

    return {
        "subject_type": subject_type, "subject_id": subject_id,
        "subject_name": labels.get(subject_id, f"#{subject_id}"),
        "knowledge_sets": knowledge_sets,
        "asset_scopes": asset_scopes,
        "tool_sets": tool_sets,
        "assistants": assistants,
        "ungrouped_assets": [{
            "asset_id": aid,
            "name": loose_names.get(aid, f"资产 #{aid}"),
        } for aid in sorted(loose_assets)],
        "grant_count": len(grants),
    }


@router.get("/{subject_type}/{subject_id}")
def get_service_authorization(
    subject_type: str,
    subject_id: int,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    """某主体当前服务授权（知识集/资产范围/工具集/智能体）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        st, sid = _subject(subject_type, subject_id)
        return _build_detail(session, st, sid)

    return {"data": _run()}


@router.put("/{subject_type}/{subject_id}")
def put_service_authorization(
    subject_type: str,
    subject_id: int,
    body: SubjectGrantsIn,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    """全量替换主体服务授权：校验资源存在 → 资产范围展开 → 差异替换 → 审计。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        from backend.core.modules.assistant.service import AssistantService
        from backend.core.modules.asset.service import AssetService
        from backend.core.modules.knowledge.service import KnowledgeService

        session = current_session()
        authz = _authorization()
        st, sid = _subject(subject_type, subject_id)

        ks_ids = sorted({int(i) for i in body.knowledge_set_ids if int(i) > 0})
        scope_ids = sorted({int(i) for i in body.asset_scope_ids if int(i) > 0})
        tool_ids = sorted({int(i) for i in body.tool_set_ids if int(i) > 0})
        assistant_ids = sorted({int(i) for i in body.assistant_ids if int(i) > 0})

        ks_map = {int(k["ks_id"]): k for k in KnowledgeService().list_knowledge_sets(
            session, include_disabled=True)}
        tool_map = {int(t["tool_set_id"]): t for t in AssistantService().list_tool_sets()}
        assistant_map = {int(c["config_id"]): c for c in AssistantService().list_configs()}
        scope_map = {int(s["scope_id"]): s for s in AssistantService().list_asset_scopes()}

        for ks in ks_ids:
            item = ks_map.get(ks)
            if item is None:
                raise ApiError("COMMON-0404", details={
                    "resource": "knowledge_set", "ks_id": ks})
            if item["status"] != "ACTIVE":
                raise ApiError("COMMON-0422", details={
                    "field": "knowledge_set_ids", "reason": "not_active", "ks_id": ks})
        for tid in tool_ids:
            item = tool_map.get(tid)
            if item is None:
                raise ApiError("COMMON-0404", details={
                    "resource": "tool_set", "tool_set_id": tid})
            if item["status"] != "ACTIVE":
                raise ApiError("COMMON-0422", details={
                    "field": "tool_set_ids", "reason": "not_active", "tool_set_id": tid})
        for cid in assistant_ids:
            if cid not in assistant_map:
                raise ApiError("COMMON-0404", details={
                    "resource": "assistant_config", "config_id": cid})

        entries: list[dict[str, Any]] = [
            {"grant_dim": "DATA", "resource_type": "KNOWLEDGE_SET",
             "resource_id": ks, "scope_json": {}}
            for ks in ks_ids
        ]
        entries += [
            {"grant_dim": "TOOL", "resource_type": "TOOL_SET",
             "resource_id": tid, "scope_json": {}}
            for tid in tool_ids
        ]
        entries += [
            {"grant_dim": "ASSISTANT", "resource_type": "ASSISTANT",
             "resource_id": cid, "scope_json": {}}
            for cid in assistant_ids
        ]

        # 资产范围 → 逐资产 ASSET 授权（运行期按 ASSET 裁剪，范围 id 留痕）。
        asset_svc = AssetService()
        for scope_id in scope_ids:
            scope = scope_map.get(scope_id)
            if scope is None:
                raise ApiError("COMMON-0404", details={
                    "resource": "asset_scope", "scope_id": scope_id})
            if scope["status"] != "ACTIVE":
                raise ApiError("COMMON-0422", details={
                    "field": "asset_scope_ids", "reason": "not_active",
                    "scope_id": scope_id})
            asset_ids: set[int] = set(scope.get("asset_ids") or [])
            if scope.get("business"):
                asset_ids.update(asset_svc.list_ids_by_scope(
                    session, business=scope["business"]))
            for env in scope.get("environments") or []:
                asset_ids.update(asset_svc.list_ids_by_scope(
                    session, environment=str(env)))
            active_ids = asset_svc.filter_active_ids(session, sorted(asset_ids))
            if not active_ids:
                raise ApiError("COMMON-0422", details={
                    "field": "asset_scope_ids", "reason": "empty_scope",
                    "scope_id": scope_id, "name": scope["name"]})
            for asset_id in active_ids:
                entries.append({
                    "grant_dim": "DATA", "resource_type": "ASSET",
                    "resource_id": int(asset_id),
                    "scope_json": {"asset_scope_id": scope_id,
                                   "asset_scope_name": scope["name"]},
                })

        result = authz.apply_grants(
            session, st, sid, entries, operator=_operator(user))
        return {**result, "authorization": _build_detail(session, st, sid)}

    return {"data": _run()}


@router.delete("/{subject_type}/{subject_id}/grants/{grant_id}")
def revoke_service_authorization(
    subject_type: str,
    subject_id: int,
    grant_id: int,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    """撤销单条授权（status=REVOKED + perm_version 递增 + 审计）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        st, sid = _subject(subject_type, subject_id)
        grant = next(
            (g for g in _authorization().list_grants(
                session, subject_type=st, subject_id=sid,
                status="ACTIVE", page=1, page_size=2000)["items"]
             if g["grant_id"] == int(grant_id)),
            None,
        )
        if grant is None:
            raise ApiError("COMMON-0404", details={"grant_id": grant_id})
        _authorization()().revoke_grant(int(grant_id), operator=_operator(user))
        return {"grant_id": int(grant_id), "status": "REVOKED"}

    return {"data": _run()}
