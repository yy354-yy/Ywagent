"""对话策略契约（v1）：字段目录、默认值与校验（shared 层，core/agent 共用）。

分层（用户确认的契约口径）：
1. 助手默认策略：`assistant_config.conversation_policy_json`，随草稿保存、
   发布快照与回滚一起版本化（运行时只认活动发布快照，不读草稿）。
2. 单会话覆盖：`session_state.dynamic_state_json.conversation_policy`，只允许
   `SESSION_OVERRIDE_FIELDS`，用于用户对当前会话关闭记忆/调整短期窗口。

不建独立 `conversation_policy` 表：避免默认策略出现第二份可写来源，也让
“编辑草稿 → 发布 → 回滚”的既有版本纪律直接覆盖策略变更。
"""

from __future__ import annotations

from typing import Any

from backend.shared.common.errors import ApiError

SCHEMA_VERSION = "v1"

# 会话内允许用户覆盖的字段（其余字段只能由助手配置控制）
SESSION_OVERRIDE_FIELDS: tuple[str, ...] = (
    "memory_enabled",
    "long_term_memory_enabled",
    "short_term_window",
)

# 字段目录：前端据此渲染表单，避免前后端各自硬编码范围。
POLICY_FIELDS: tuple[dict[str, Any], ...] = (
    {
        "key": "memory_enabled",
        "label": "启用会话记忆",
        "group": "记忆",
        "type": "boolean",
        "default": True,
        "session_override": True,
        "description": "关闭后本次会话不再装配短期窗口与摘要。",
    },
    {
        "key": "long_term_memory_enabled",
        "label": "启用长期记忆",
        "group": "记忆",
        "type": "boolean",
        "default": True,
        "session_override": True,
        "description": "长期记忆仅保存用户显式设置的偏好，不向量化历史对话。",
    },
    {
        "key": "short_term_window",
        "label": "短期窗口（消息条数）",
        "group": "上下文",
        "type": "integer",
        "default": 12,
        "min": 1,
        "max": 50,
        "session_override": True,
        "description": "装配上下文时读取的最近消息条数。",
    },
    {
        "key": "context_token_budget",
        "label": "上下文预算（token）",
        "group": "上下文",
        "type": "integer",
        "default": 8192,
        "min": 512,
        "max": 32768,
        "session_override": False,
        "description": "会话上下文装配的 token 预算上限。",
    },
    {
        "key": "summary_enabled",
        "label": "启用摘要",
        "group": "摘要",
        "type": "boolean",
        "default": True,
        "session_override": False,
        "description": "超过触发轮次后生成摘要并折叠旧轮次。",
    },
    {
        "key": "summary_trigger_rounds",
        "label": "摘要触发轮次",
        "group": "摘要",
        "type": "integer",
        "default": 12,
        "min": 2,
        "max": 100,
        "session_override": False,
        "description": "短期窗口达到该轮次时触发摘要。",
    },
    {
        "key": "summary_keep_rounds",
        "label": "摘要后保留轮次",
        "group": "摘要",
        "type": "integer",
        "default": 4,
        "min": 1,
        "max": 50,
        "session_override": False,
        "description": "生成摘要后仍以原文保留的最近轮次。",
    },
    {
        "key": "retention_days",
        "label": "会话保留天数",
        "group": "保留",
        "type": "integer",
        "default": 180,
        "min": 1,
        "max": 3650,
        "session_override": False,
        "enforced": False,
        "description": "声明值；到期清理由运维任务执行，本服务不自动删除会话。",
    },
)

_FIELD_MAP = {field["key"]: field for field in POLICY_FIELDS}
DEFAULT_POLICY: dict[str, Any] = {
    field["key"]: field["default"] for field in POLICY_FIELDS
}


def _fail(field: str, reason: str, **extra: Any) -> None:
    raise ApiError("COMMON-0422", details={"field": field, "reason": reason, **extra})


def _validate_field(field: dict[str, Any], value: Any) -> Any:
    key = field["key"]
    kind = field["type"]
    if kind == "boolean":
        if not isinstance(value, bool):
            _fail(key, "expected_boolean")
        return value
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            _fail(key, "expected_integer")
        low, high = int(field["min"]), int(field["max"])
        if value < low or value > high:
            _fail(key, "out_of_range", min=low, max=high)
        return int(value)
    _fail(key, "unsupported_type")  # pragma: no cover - 目录自检保护


def normalize_policy(
    values: Any, *, base: dict[str, Any] | None = None, strict: bool = True,
) -> dict[str, Any]:
    """把部分策略合并到默认值（或给定 base）上，逐字段校验。

    strict=True：未知键 → COMMON-0422（契约字段唯一来源在本模块）。
    """
    if values in (None, ""):
        values = {}
    if not isinstance(values, dict):
        raise ApiError("COMMON-0422", details={"field": "conversation_policy"})
    if strict:
        unknown = sorted(str(k) for k in values if k not in _FIELD_MAP)
        if unknown:
            raise ApiError("COMMON-0422", details={
                "field": "conversation_policy", "reason": "unknown_keys",
                "unknown": unknown,
            })
    merged = dict(DEFAULT_POLICY)
    if base:
        for key, value in base.items():
            if key in _FIELD_MAP:
                merged[key] = _validate_field(_FIELD_MAP[key], value)
    for key, value in values.items():
        if key in _FIELD_MAP:
            merged[key] = _validate_field(_FIELD_MAP[key], value)
    return merged


def validate_overrides(values: Any) -> dict[str, Any]:
    """校验单会话覆盖：只允许 SESSION_OVERRIDE_FIELDS，返回“已提供字段”字典。"""
    if values in (None, ""):
        return {}
    if not isinstance(values, dict):
        raise ApiError("COMMON-0422", details={"field": "conversation_policy"})
    unknown = sorted(str(k) for k in values if k not in SESSION_OVERRIDE_FIELDS)
    if unknown:
        raise ApiError("COMMON-0422", details={
            "field": "conversation_policy", "reason": "not_session_override",
            "unknown": unknown, "allowed": list(SESSION_OVERRIDE_FIELDS),
        })
    return {
        key: _validate_field(_FIELD_MAP[key], value)
        for key, value in values.items()
    }


def policy_schema() -> dict[str, Any]:
    """字段目录 + 分层说明（前端渲染表单与提示文案）。"""
    return {
        "version": SCHEMA_VERSION,
        "defaults": dict(DEFAULT_POLICY),
        "fields": [dict(field) for field in POLICY_FIELDS],
        "session_override_fields": list(SESSION_OVERRIDE_FIELDS),
        "layers": [
            {
                "name": "assistant_default",
                "storage": "assistant_config.conversation_policy_json",
                "versioned": True,
                "description": "随草稿保存、发布快照与回滚版本化；运行时只读活动发布快照。",
            },
            {
                "name": "session_override",
                "storage": "session_state.dynamic_state_json.conversation_policy",
                "versioned": False,
                "description": "仅覆盖当前会话的记忆开关与短期窗口，清除后回落到助手默认。",
            },
        ],
    }
