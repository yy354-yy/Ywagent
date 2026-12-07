"""assistant 域 Service（M2-AC-01/02；03 §16、07 §2.0、方案 §6.6）。

- AssistantService.save_draft：PUT /assistant/config 草稿保存（assistant:manage）。
- AssistantService.publish：release 机制发布 —— 同一事务内 create_release(ASSISTANT)
  + activate（指针切换 + 激活历史，方案 §4.3），config 置 PUBLISHED。
- AssistantService.active_snapshot：读活动指针投影 → release_record.snapshot_json。
- assistant_config_contract_impl：shared/contracts.resolve_assistant_config 的
  core 实现（run 启动时装载；无活动发布返回 None → agent 内置默认）。
- RetrievalPort：RetrievalPortContract 的 core 实现（组合根 bind_retrieval 绑定）。
  数据范围（AC-02 数据维度）= assistant_config.knowledge_set_ids ∩ 用户
  resource_grant(KNOWLEDGE_SET) 授权；embedding 未配置时向量通道降级标注
  （degraded），精确/关键词通道仍可命中。
- KnowledgeToolPort：KnowledgeContract.retrieve 的 core 实现（工具 knowledge.search）。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select, text

from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.release.service import ReleaseService
from backend.shared.conversation_policy import normalize_policy
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional

OBJECT_TYPE_ASSISTANT = "ASSISTANT"

logger = logging.getLogger(__name__)

_DEFAULT_ROUTES: dict[str, str] = {}   # 空 = 全部落平台默认路由（ModelGateway 回退）

_EMPTY_ROUTE_VALUES = {"", "null", "none", "undefined"}


def _clean_capability_routes(routes: Any) -> dict[str, str]:
    """清理能力路由：丢掉空键、空值以及字符串 "null"（历史脏数据）。"""
    out: dict[str, str] = {}
    for key, value in dict(routes or {}).items():
        cap = str(key or "").strip()
        route_key = str(value or "").strip()
        if cap and route_key.lower() not in _EMPTY_ROUTE_VALUES:
            out[cap] = route_key
    return out


def _missing_knowledge_sets(session: Any, ids: list[int]) -> list[int]:
    """返回不存在或未启用的知识集 ID（发布/保存时拦截过期引用）。"""
    from backend.core.modules.knowledge.service import KnowledgeSet  # 跨模块唯一合法路径（契约检查规则）

    wanted = sorted({int(k) for k in (ids or [])})
    if not wanted:
        return []
    rows = session.execute(
        select(KnowledgeSet.ks_id, KnowledgeSet.status).where(
            KnowledgeSet.ks_id.in_(wanted))
    ).all()
    active = {int(ks_id) for ks_id, status in rows if status == "ACTIVE"}
    return [k for k in wanted if k not in active]


def _assert_knowledge_sets(session: Any, ids: list[int]) -> None:
    missing = _missing_knowledge_sets(session, ids)
    if missing:
        raise ApiError(
            "COMMON-0422",
            message="引用的知识库不存在或已停用，请重新选择知识库后再保存/发布",
            details={"field": "knowledge_set_ids", "reason": "knowledge_set_not_found",
                     "missing": missing,
                     "hint": "请到知识库页面确认可用的知识库 ID 后重新配置智能体"},
        )


def _assert_capability_routes(session: Any, routes: dict[str, str]) -> None:
    """能力路由引用校验（REL-1001 同口径）：route_key 必须存在于 model_route 且启用。

    空值/历史 "null" 已被 _clean_capability_routes 清理；此处拦下模型/手输的
    不存在或停用路由，避免坏路由发布上线导致对话运行期 MODEL-1003。
    """
    keys = sorted({str(v) for v in (routes or {}).values() if str(v).strip()})
    if not keys:
        return
    rows = session.execute(
        text("SELECT route_key FROM public.model_route "
             "WHERE route_key = ANY(:keys) AND enabled"),
        {"keys": keys},
    ).scalars().all()
    live = {str(r) for r in rows}
    missing = [k for k in keys if k not in live]
    if missing:
        raise ApiError(
            "COMMON-0422",
            message="引用的模型路由不存在或已停用，请重新选择能力路由后再保存/发布",
            details={"field": "capability_routes", "reason": "route_not_found_or_disabled",
                     "missing": missing, "hint": "到「模型配置 · 模型路由」确认路由键与启用状态"},
        )


def _require_name(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        raise ApiError("COMMON-0422", details={"field": "name", "reason": "required"})
    if len(value) > 128:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "too_long", "max": 128})
    return value


def _assert_unique_name(session: Any, model: Any, name: str,
                        *, exclude_id: int | None = None) -> None:
    """配置对象名称唯一（COMMON-0409）：避免 DB 唯一约束错误直出 500。"""
    pk = model.__table__.primary_key.columns.keys()[0]
    pk_col = getattr(model, pk)
    stmt = select(pk_col).where(model.name == name)
    if exclude_id is not None:
        stmt = stmt.where(pk_col != int(exclude_id))
    if session.scalar(stmt) is not None:
        raise ApiError("COMMON-0409", details={
            "field": "name", "value": name, "reason": "duplicate"})


def _str_list(values: Any) -> list[str]:
    if values in (None, ""):
        return []
    if not isinstance(values, (list, tuple)):
        raise ApiError("COMMON-0422", details={"field": "list"})
    return sorted({str(v).strip() for v in values if str(v).strip()})


def _int_list(values: Any) -> list[int]:
    if values in (None, ""):
        return []
    if not isinstance(values, (list, tuple)):
        raise ApiError("COMMON-0422", details={"field": "list"})
    out: set[int] = set()
    for value in values:
        try:
            out.add(int(value))
        except (TypeError, ValueError):
            raise ApiError("COMMON-0422", details={
                "field": "list", "reason": "not_integer"}) from None
    return sorted(out)


def _svc() -> AssistantService:
    return AssistantService()


# ---- assistant_config CRUD + 发布（Router 只调本类） -----------------------------

class AssistantService:
    """assistant_config 编制/发布/活动快照（03 §16）。"""

    @transactional()
    def save_draft(
        self, *, name: str, capability_routes: dict[str, str],
        knowledge_set_ids: list[int], tool_enabled: dict[str, Any],
        prompt_template_ref: str | None = None, config_id: int | None = None,
        asset_scope_id: int | None = None, rule_set_id: int | None = None,
        tool_set_id: int | None = None, expected_revision: int | None = None,
        conversation_policy: dict[str, Any] | None = None,
        operator: str = "api",
    ) -> dict:
        """保存草稿：config_id 缺省新建 DRAFT；存在则全量覆盖 + revision 递增。
        已 PUBLISHED 的配置再保存 = 开新草稿态（下个版本快照以保存内容为准）。
        六类对象引用在此做存在性/状态校验（REL-1001）。"""
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssistantConfig

        self._validate_references(
            session, asset_scope_id=asset_scope_id, rule_set_id=rule_set_id,
            tool_set_id=tool_set_id)
        _assert_knowledge_sets(session, knowledge_set_ids or [])
        routes = _clean_capability_routes(capability_routes)
        _assert_capability_routes(session, routes)
        _assert_unique_name(session, AssistantConfig, name, exclude_id=config_id)

        # None = 旧客户端未提交该字段：更新时保留原策略，新建时取默认值。
        # 提交部分字段时与现有策略合并（不提交的键不回退默认）。
        now = utcnow()
        if config_id is not None:
            cfg = session.get(AssistantConfig, int(config_id))
            if cfg is None:
                raise ApiError("COMMON-0404", details={"resource": "assistant_config",
                                                       "id": config_id})
            if expected_revision is not None and int(cfg.revision) != int(expected_revision):
                raise ApiError("COMMON-1409", details={
                    "resource": "assistant_config", "id": config_id,
                    "expected_revision": int(expected_revision),
                    "current_revision": int(cfg.revision)})
            cfg.name = name
            cfg.capability_routes_json = routes or dict(_DEFAULT_ROUTES)
            cfg.knowledge_set_ids = [int(k) for k in (knowledge_set_ids or [])]
            cfg.asset_scope_id = asset_scope_id
            cfg.rule_set_id = rule_set_id
            cfg.tool_set_id = tool_set_id
            cfg.tool_enabled_json = dict(tool_enabled or {})
            cfg.prompt_template_ref = prompt_template_ref
            if conversation_policy is not None:
                cfg.conversation_policy_json = normalize_policy(
                    conversation_policy, base=cfg.conversation_policy_json or {})
            cfg.revision = int(cfg.revision) + 1
            cfg.updated_at = now
            cfg.updated_by = operator
            session.flush()
            return self._view(cfg)
        cfg = AssistantConfig(
            public_id=new_public_id(), name=name,
            capability_routes_json=routes or dict(_DEFAULT_ROUTES),
            knowledge_set_ids=[int(k) for k in (knowledge_set_ids or [])],
            asset_scope_id=asset_scope_id, rule_set_id=rule_set_id,
            tool_set_id=tool_set_id,
            tool_enabled_json=dict(tool_enabled or {}),
            prompt_template_ref=prompt_template_ref,
            conversation_policy_json=normalize_policy(conversation_policy or {}),
            status="DRAFT", created_by=operator, updated_by=operator,
        )
        session.add(cfg)
        session.flush()
        return self._view(cfg)

    @staticmethod
    def _validate_references(
        session: Any, *, asset_scope_id: int | None, rule_set_id: int | None,
        tool_set_id: int | None,
    ) -> None:
        """六类对象引用校验（REL-1001）：存在且为启用状态。

        knowledge_set_ids 保持 M2 语义（检索层按知识集成员与授权裁剪），
        新增的三类对象在保存草稿与发布时校验。
        """
        from backend.core.modules.assistant.models import AssetScope, ToolSet
        from backend.core.modules.rule_mgmt.service import RuleService

        missing: list[str] = []
        if asset_scope_id is not None:
            scope = session.get(AssetScope, int(asset_scope_id))
            if scope is None or scope.status != "ACTIVE":
                missing.append(f"asset_scope:{asset_scope_id}")
        if rule_set_id is not None and RuleService().get_rule_set(session, rule_set_id) is None:
            missing.append(f"rule_set:{rule_set_id}")
        if tool_set_id is not None:
            tools = session.get(ToolSet, int(tool_set_id))
            if tools is None or tools.status != "ACTIVE":
                missing.append(f"tool_set:{tool_set_id}")
        if missing:
            raise ApiError("REL-1001", details={"missing": missing})

    @transactional()
    def publish(self, config_id: int, operator: str = "api") -> dict:
        """发布（04 §12 口径）：release_record(ASSISTANT) 快照 + 指针切换 +
        激活历史（ReleaseService.activate 同事务）→ config 置 PUBLISHED。"""
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssistantConfig

        cfg = session.get(AssistantConfig, int(config_id))
        if cfg is None:
            raise ApiError("COMMON-0404", details={"resource": "assistant_config",
                                                   "id": config_id})
        self._validate_references(
            session, asset_scope_id=cfg.asset_scope_id, rule_set_id=cfg.rule_set_id,
            tool_set_id=cfg.tool_set_id)
        _assert_knowledge_sets(session, cfg.knowledge_set_ids or [])
        _assert_capability_routes(session, _clean_capability_routes(cfg.capability_routes_json))
        prompt = self._resolve_prompt_template(session, cfg.prompt_template_ref)
        if cfg.prompt_template_ref and prompt is None:
            raise ApiError("COMMON-0422", details={
                "reason": "prompt_template_not_found", "ref": cfg.prompt_template_ref})
        snapshot = {
            "config_id": int(cfg.config_id),
            "public_id": cfg.public_id,
            "name": cfg.name,
            "capability_routes": _clean_capability_routes(cfg.capability_routes_json),
            "knowledge_set_ids": [int(k) for k in (cfg.knowledge_set_ids or [])],
            "asset_scope_id": cfg.asset_scope_id,
            "rule_set_id": cfg.rule_set_id,
            "tool_set_id": cfg.tool_set_id,
            # 六类对象在发布时点展开冻结（引用对象后续改动不影响已发布快照）
            "asset_scope": self._snapshot_asset_scope(session, cfg.asset_scope_id),
            "rule_set": self._snapshot_rule_set(session, cfg.rule_set_id),
            "tool_set": self._snapshot_tool_set(session, cfg.tool_set_id),
            "tool_enabled": dict(cfg.tool_enabled_json or {}),
            "prompt_template_ref": cfg.prompt_template_ref,
            "conversation_policy": normalize_policy(cfg.conversation_policy_json or {}),
            # 模板正文随发布快照冻结（版本不可变；回滚取回同一模板）
            "prompt_template": prompt["template"] if prompt else None,
            "prompt_version": (
                {"name": prompt["name"], "version": prompt["version"]} if prompt else None
            ),
        }
        release = ReleaseService().create_release(
            OBJECT_TYPE_ASSISTANT, str(int(cfg.config_id)), snapshot, operator=operator)
        activated = ReleaseService().activate(
            OBJECT_TYPE_ASSISTANT, str(int(cfg.config_id)),
            int(release["release_id"]), operator=operator)
        cfg.status = "PUBLISHED"
        cfg.revision = int(cfg.revision) + 1
        cfg.updated_at = utcnow()
        cfg.updated_by = operator
        session.flush()
        return {**self._view(cfg), "release": activated}

    @transactional()
    def active_snapshot(self) -> dict | None:
        """活动发布快照（指针投影）：无活动发布返回 None（agent 走内置默认）。"""
        session = current_session()
        assert session is not None
        pointer = ReleaseService().latest_pointer(OBJECT_TYPE_ASSISTANT)
        if pointer is None:
            return None
        rel = ReleaseService().get_release(int(pointer["release_id"]))
        snap = dict(rel.get("snapshot_json") or {})
        # 历史脏数据：能力路由里可能存了字符串 "null"（等于未配置），清掉走平台默认。
        snap["capability_routes"] = _clean_capability_routes(snap.get("capability_routes"))
        configured_sets = [int(k) for k in (snap.get("knowledge_set_ids") or [])]
        if configured_sets:
            missing = _missing_knowledge_sets(session, configured_sets)
            if missing:
                logger.warning(
                    "assistant snapshot release=%s 引用不存在/停用的知识集 %s，运行期已排除",
                    rel.get("release_id"), missing)
                snap["knowledge_set_ids"] = [
                    k for k in configured_sets if k not in set(missing)]
                snap["knowledge_scope_warnings"] = [
                    f"知识库 {', '.join(str(k) for k in missing)} 不存在或已停用，已忽略；"
                    "请重新编辑智能体并发布"
                ]
        # 兼容 M4-13 之前的快照：缺策略时补默认值，不改变已有字段语义。
        snap["conversation_policy"] = normalize_policy(snap.get("conversation_policy") or {})
        # 兼容旧快照（只存 ref）：按当前版本解析模板正文；新快照已冻结正文。
        if not snap.get("prompt_template") and snap.get("prompt_template_ref"):
            prompt = self._resolve_prompt_template(session, snap["prompt_template_ref"])
            if prompt:
                snap["prompt_template"] = prompt["template"]
                snap["prompt_version"] = {"name": prompt["name"], "version": prompt["version"]}
        snap["release_record_id"] = rel.get("public_id")
        snap["release_version"] = rel.get("version")
        return snap

    @staticmethod
    def _resolve_prompt_template(session: Any, ref: str | None) -> dict | None:
        """prompt_template_ref 解析（M2-AC-01）：`name` / `name:version` / `prompt_id`。

        name 形式取启用中的最高版本；未找到返回 None（发布时据此拒绝）。
        """
        if not ref:
            return None
        from backend.core.engines.model_gateway.models import PromptVersion

        token = str(ref).strip()
        name, _, version = token.partition(":")
        stmt = select(PromptVersion)
        if version.isdigit():
            stmt = stmt.where(PromptVersion.name == name,
                              PromptVersion.version == int(version))
        elif token.isdigit():
            stmt = stmt.where(PromptVersion.prompt_id == int(token))
        else:
            stmt = stmt.where(PromptVersion.name == token,
                              PromptVersion.enabled.is_(True))
        row = session.execute(
            stmt.order_by(PromptVersion.version.desc())
        ).scalars().first()
        if row is None:
            return None
        return {
            "prompt_id": int(row.prompt_id), "name": row.name,
            "version": int(row.version), "template": row.template,
        }

    @transactional()
    def get_config(self, config_id: int) -> dict:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssistantConfig

        cfg = session.get(AssistantConfig, int(config_id))
        if cfg is None:
            raise ApiError("COMMON-0404", details={"resource": "assistant_config",
                                                   "id": config_id})
        return self._view(cfg)

    @staticmethod
    def _view(cfg: Any) -> dict:
        return {
            "config_id": int(cfg.config_id), "public_id": cfg.public_id,
            "name": cfg.name,
            "capability_routes": dict(cfg.capability_routes_json or {}),
            "knowledge_set_ids": [int(k) for k in (cfg.knowledge_set_ids or [])],
            "asset_scope_id": cfg.asset_scope_id,
            "rule_set_id": cfg.rule_set_id,
            "tool_set_id": cfg.tool_set_id,
            "tool_enabled": dict(cfg.tool_enabled_json or {}),
            "prompt_template_ref": cfg.prompt_template_ref,
            "conversation_policy": normalize_policy(cfg.conversation_policy_json or {}),
            "status": cfg.status, "revision": int(cfg.revision),
        }

    # ---- 六类对象：配置列表 / 资产范围 / 工具集 / 发布回滚（M3-05） ---------------
    @transactional()
    def list_configs(self) -> list[dict]:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssistantConfig

        rows = session.execute(
            select(AssistantConfig).order_by(AssistantConfig.config_id.desc())
        ).scalars().all()
        return [self._view(cfg) for cfg in rows]

    @transactional()
    def find_config_by_name(self, name: str) -> dict | None:
        """按发布别名（assistant_config.name）查找（M4-03 开放 API model 解析）。

        未找到返回 None（调用方决定错误码语义，避免内部异常跨模块传播）。
        """
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssistantConfig

        cfg = session.execute(
            select(AssistantConfig).where(AssistantConfig.name == str(name).strip())
        ).scalar_one_or_none()
        return self._view(cfg) if cfg is not None else None

    @transactional()
    def list_asset_scopes(self) -> list[dict]:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssetScope

        rows = session.execute(
            select(AssetScope).order_by(AssetScope.scope_id)
        ).scalars().all()
        return [self._asset_scope_view(row) for row in rows]

    @transactional()
    def create_asset_scope(
        self, *, name: str, business: str | None = None,
        environments: list[str] | None = None, asset_ids: list[int] | None = None,
        operator: str = "api",
    ) -> dict:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssetScope

        name = _require_name(name)
        _assert_unique_name(session, AssetScope, name)
        scope = AssetScope(
            public_id=new_public_id(), name=name, business=(business or None),
            environments_json=_str_list(environments),
            asset_ids_json=_int_list(asset_ids), status="ACTIVE",
            created_by=operator, updated_by=operator,
        )
        session.add(scope)
        session.flush()
        return self._asset_scope_view(scope)

    @transactional()
    def update_asset_scope(
        self, scope_id: int, values: dict, *, expected_revision: int | None = None,
        operator: str = "api",
    ) -> dict:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssetScope
        from backend.shared.persistence.base import guarded_update

        scope = session.get(AssetScope, int(scope_id))
        if scope is None:
            raise ApiError("COMMON-0404", details={
                "resource": "asset_scope", "id": int(scope_id)})
        allowed = {k: v for k, v in values.items()
                   if k in ("name", "business", "environments", "asset_ids", "status")}
        if not allowed:
            raise ApiError("COMMON-0422", details={"field": "asset_scope"})
        if "name" in allowed:
            allowed["name"] = _require_name(allowed["name"])
            _assert_unique_name(session, AssetScope, allowed["name"],
                                exclude_id=int(scope_id))
        if "environments" in allowed:
            allowed["environments_json"] = _str_list(allowed.pop("environments"))
        if "asset_ids" in allowed:
            allowed["asset_ids_json"] = _int_list(allowed.pop("asset_ids"))
        if "business" in allowed:
            allowed["business"] = (allowed["business"] or None)
        if "status" in allowed and allowed["status"] not in ("ACTIVE", "DISABLED"):
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": ["ACTIVE", "DISABLED"]})
        allowed["updated_at"] = utcnow()
        allowed["updated_by"] = operator
        if expected_revision is None:
            for key, val in allowed.items():
                setattr(scope, key, val)
            scope.revision = int(scope.revision or 1) + 1
            session.flush()
        else:
            guarded_update(session, AssetScope, int(scope_id),
                           int(expected_revision), allowed)
            session.expire(scope)
        return self._asset_scope_view(session.get(AssetScope, int(scope_id)))

    @transactional()
    def list_tool_sets(self) -> list[dict]:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import ToolSet

        rows = session.execute(
            select(ToolSet).order_by(ToolSet.tool_set_id)
        ).scalars().all()
        from backend.shared.contracts.contracts import DEFAULT_TOOL_NAMES

        if not rows:
            # 懒播种：首次访问且工具集为空 → 生成「内置工具集」（全部内置只读工具），
            # 避免发布页工具集下拉只有「（不引用）」导致智能体无法引用任何工具。
            seed = ToolSet(
                public_id=new_public_id(), name="内置工具集",
                tools_json=list(DEFAULT_TOOL_NAMES),
                status="ACTIVE", created_by="seed", updated_by="seed",
            )
            session.add(seed)
            session.flush()
            rows = [seed]
        else:
            # 内置工具集随平台升级补齐新工具（如 datasource.list_tables/query），
            # 否则旧环境发布页永远看不到新增能力。
            defaults = list(DEFAULT_TOOL_NAMES)
            for row in rows:
                if row.created_by != "seed" or row.name != "内置工具集":
                    continue
                current = [str(x) for x in (row.tools_json or [])]
                missing = [name for name in defaults if name not in current]
                if missing:
                    row.tools_json = [*current, *missing]
                    row.revision = int(row.revision or 1) + 1
                    row.updated_by = "seed"
                    session.flush()
        return [self._tool_set_view(row) for row in rows]

    @transactional()
    def create_tool_set(
        self, *, name: str, tools: list[str] | None = None, operator: str = "api",
    ) -> dict:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import ToolSet

        name = _require_name(name)
        _assert_unique_name(session, ToolSet, name)
        tools_row = ToolSet(
            public_id=new_public_id(), name=name, tools_json=_str_list(tools),
            status="ACTIVE", created_by=operator, updated_by=operator,
        )
        session.add(tools_row)
        session.flush()
        return self._tool_set_view(tools_row)

    @transactional()
    def update_tool_set(
        self, tool_set_id: int, values: dict, *, expected_revision: int | None = None,
        operator: str = "api",
    ) -> dict:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import ToolSet
        from backend.shared.persistence.base import guarded_update

        row = session.get(ToolSet, int(tool_set_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "tool_set", "id": int(tool_set_id)})
        allowed = {k: v for k, v in values.items() if k in ("name", "tools", "status")}
        if not allowed:
            raise ApiError("COMMON-0422", details={"field": "tool_set"})
        if "name" in allowed:
            allowed["name"] = _require_name(allowed["name"])
            _assert_unique_name(session, ToolSet, allowed["name"],
                                exclude_id=int(tool_set_id))
        if "tools" in allowed:
            allowed["tools_json"] = _str_list(allowed.pop("tools"))
        if "status" in allowed and allowed["status"] not in ("ACTIVE", "DISABLED"):
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": ["ACTIVE", "DISABLED"]})
        allowed["updated_at"] = utcnow()
        allowed["updated_by"] = operator
        if expected_revision is None:
            for key, val in allowed.items():
                setattr(row, key, val)
            row.revision = int(row.revision or 1) + 1
            session.flush()
        else:
            guarded_update(session, ToolSet, int(tool_set_id),
                           int(expected_revision), allowed)
            session.expire(row)
        return self._tool_set_view(session.get(ToolSet, int(tool_set_id)))

    @transactional()
    def list_releases(self, config_id: int) -> list[dict]:
        cfg = self.get_config(config_id)   # 404 兜底
        return ReleaseService().list_releases(OBJECT_TYPE_ASSISTANT,
                                              str(int(cfg["config_id"])))

    @transactional()
    def rollback(self, config_id: int, release_id: int, *, operator: str = "api") -> dict:
        """回滚：把指针切回指定历史快照（目标必须是同对象的既往版本）。"""
        cfg = self.get_config(config_id)
        out = ReleaseService().rollback(
            OBJECT_TYPE_ASSISTANT, str(int(cfg["config_id"])), int(release_id),
            operator=operator)
        return {**self._view(self._get_config_row(int(cfg["config_id"]))),
                "rollback": out}

    def _get_config_row(self, config_id: int) -> Any:
        session = current_session()
        assert session is not None
        from backend.core.modules.assistant.models import AssistantConfig

        cfg = session.get(AssistantConfig, int(config_id))
        if cfg is None:
            raise ApiError("COMMON-0404", details={"resource": "assistant_config",
                                                   "id": config_id})
        return cfg

    @staticmethod
    def _asset_scope_view(scope: Any) -> dict:
        return {
            "scope_id": int(scope.scope_id), "public_id": scope.public_id,
            "name": scope.name, "business": scope.business,
            "environments": list(scope.environments_json or []),
            "asset_ids": [int(a) for a in (scope.asset_ids_json or [])],
            "status": scope.status, "revision": int(scope.revision or 1),
        }

    @staticmethod
    def _tool_set_view(row: Any) -> dict:
        return {
            "tool_set_id": int(row.tool_set_id), "public_id": row.public_id,
            "name": row.name, "tools": list(row.tools_json or []),
            "status": row.status, "revision": int(row.revision or 1),
        }

    @staticmethod
    def _snapshot_asset_scope(session: Any, scope_id: int | None) -> dict | None:
        if scope_id is None:
            return None
        from backend.core.modules.assistant.models import AssetScope

        scope = session.get(AssetScope, int(scope_id))
        return AssistantService._asset_scope_view(scope) if scope else None

    @staticmethod
    def _snapshot_tool_set(session: Any, tool_set_id: int | None) -> dict | None:
        if tool_set_id is None:
            return None
        from backend.core.modules.assistant.models import ToolSet

        row = session.get(ToolSet, int(tool_set_id))
        return AssistantService._tool_set_view(row) if row else None

    @staticmethod
    def _snapshot_rule_set(session: Any, rule_set_id: int | None) -> dict | None:
        if rule_set_id is None:
            return None
        from backend.core.modules.rule_mgmt.service import RuleService

        return RuleService().get_rule_set(session, rule_set_id)


# ---- shared/contracts 契约实现（组合根绑定；agent 禁 import core） ---------------

def assistant_config_contract_impl() -> dict | None:
    """contracts.resolve_assistant_config 绑定实现：活动发布快照（无则 None）。"""
    return _svc().active_snapshot()


class RetrievalPort:
    """RetrievalPortContract 的 core 实现（组合根 bind_retrieval 绑定）。

    search(req, run_token) → {"citations", "summary", "degraded", "items", "total"}。
    数据范围（AC-02）：knowledge_set_ids（assistant 配置）∩ 用户 KNOWLEDGE_SET 授权；
    身份只传 run_token（core authorization 权威解析，deny-only）。
    """

    def search(self, req: dict[str, Any], run_token: str) -> dict[str, Any]:
        from backend.core.modules.knowledge.service import KnowledgeSearchService
        from backend.shared.persistence.base import transactional as _tx

        auth = AuthorizationService()
        ctx = auth.resolve_auth_context(run_token)   # AUTH-1403 deny-only
        configured = [int(k) for k in (req.get("knowledge_set_ids") or [])]
        query = str(req.get("query") or "")
        top_k = int(req.get("top_k") or 8)

        @transactional("REQUIRED")
        def _scope() -> list[int]:
            return auth.granted_resource_ids(
                current_session(), ctx.user_id, "KNOWLEDGE_SET", configured)

        allowed = _scope()
        if not allowed or not query.strip():
            return {"citations": [], "items": [], "degraded": [],
                    "summary": "命中 0 段", "total": 0,
                    "knowledge_set_scope": allowed}

        @_tx()
        def _search() -> dict:
            return KnowledgeSearchService().search(
                current_session(), allowed, query, top_k=top_k)

        result = _search()
        return {
            "citations": result.get("citations") or [],
            "items": result.get("items") or [],
            "degraded": result.get("degraded") or [],
            "summary": f"命中 {result.get('total', 0)} 段（degraded: "
                       f"{','.join(result.get('degraded') or []) or '无'}）",
            "total": result.get("total", 0),
            "knowledge_set_scope": allowed,
        }


class KnowledgeToolPort:
    """KnowledgeContract.retrieve 的 core 实现（工具 knowledge.search；
    数据范围同 RetrievalPort：入参知识集 ∩ 用户授权）。"""

    def retrieve(self, query: str, knowledge_set_ids: list[str], run_token: str) -> dict[str, Any]:
        from backend.core.modules.knowledge.service import KnowledgeSearchService

        auth = AuthorizationService()
        ctx = auth.resolve_auth_context(run_token)
        configured = [int(k) for k in (knowledge_set_ids or []) if str(k).strip().lstrip("-").isdigit()]

        @transactional("REQUIRED")
        def _scope() -> list[int]:
            return auth.granted_resource_ids(
                current_session(), ctx.user_id, "KNOWLEDGE_SET", configured)

        allowed = _scope()
        if not allowed or not str(query).strip():
            return {"total": 0, "chunks": [], "knowledge_set_scope": allowed}

        @transactional()
        def _search() -> dict:
            return KnowledgeSearchService().search(
                current_session(), allowed, str(query), top_k=8)

        result = _search()
        return {"total": result.get("total", 0),
                "chunks": result.get("items") or [],
                "citations": result.get("citations") or [],
                "knowledge_set_scope": allowed}
