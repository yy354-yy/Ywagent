"""会话上下文管理器（决策层改造）。

把「业务实体 / 历史证据 / 分析结果 / 当前任务状态」持久化到 session_state
.dynamic_state_json（键 `decision_context`），供 AUTO 决策层的上下文摘要与
CONTEXT_REUSE 复用。

写入路径：runtime._run_async 终态后异步记录（失败仅 debug，不阻断/不影响 run）。
读取路径：决策提示词摘要 + CONTEXT_REUSE 校验（decision.context_reusable：
时效 + perm_version 权限一致性，纯函数可测）。

边界约束：
- 只存摘要与引用标识（doc/chunk id、事件号），不存正文全量与事实卡原文，控制体积；
- 上限硬编码：引用 ≤10 条、实体键 ≤20、总 JSON ≤8KB（超限裁剪，FIFO 丢弃）；
- 复用时的正文重建由运行期重新读取（不信任存量正文，防跨版本漂移）。
"""

from __future__ import annotations

import logging
from typing import Any

from ..memory.manager import MemoryManager

logger = logging.getLogger(__name__)

CONTEXT_KEY = "decision_context"
MAX_CITATIONS = 10
MAX_ENTITIES = 20
MAX_JSON_CHARS = 8192


def _cap_citations(citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """引用摘要：只保留可复用的标识字段，条数上限 MAX_CITATIONS。"""
    out: list[dict[str, Any]] = []
    for c in citations[:MAX_CITATIONS]:
        if not isinstance(c, dict):
            continue
        out.append({
            key: c[key] for key in
            ("doc_id", "doc_name", "version", "document_version_id", "chunk_id", "chunk_seq")
            if key in c
        })
    return out


def cap_context(ctx: dict[str, Any]) -> dict[str, Any]:
    """体积护栏：裁剪实体/证据/任务状态，超限 FIFO 丢弃；总 JSON ≤8KB。"""
    out = dict(ctx or {})
    entities = out.get("entities")
    if isinstance(entities, dict) and len(entities) > MAX_ENTITIES:
        out["entities"] = dict(list(entities.items())[-MAX_ENTITIES:])
    evidence = out.get("last_evidence")
    if isinstance(evidence, dict):
        evidence = dict(evidence)
        evidence["citations"] = _cap_citations(list(evidence.get("citations") or []))
        evidence.pop("fact_card_snapshot", None)  # 快照不落存（体积/漂移双防）
        out["last_evidence"] = evidence
    task = out.get("task_state")
    if isinstance(task, dict) and len(task) > MAX_ENTITIES:
        out["task_state"] = dict(list(task.items())[-MAX_ENTITIES:])
    while len(__import__("json").dumps(out, ensure_ascii=False, default=str)) > MAX_JSON_CHARS:
        # 逐步收缩：先砍 citations，再砍 entities/task_state
        ev = out.get("last_evidence")
        if isinstance(ev, dict) and ev.get("citations"):
            ev["citations"] = ev["citations"][:-1]
            out["last_evidence"] = ev
            continue
        if out.get("entities"):
            out["entities"] = dict(list(out["entities"].items())[1:])
            continue
        if out.get("task_state"):
            out["task_state"] = dict(list(out["task_state"].items())[1:])
            continue
        break
    return out


class SessionContextStore:
    """decision_context 存取（MemoryManager.update_state CAS；冲突重读一次）。"""

    def __init__(self, memory: MemoryManager) -> None:
        self._memory = memory

    def load(self, session_public_id: str) -> dict[str, Any]:
        try:
            state = self._memory.get_state(session_public_id)
        except Exception:  # noqa: BLE001 —— 会话不存在/存储异常按空上下文
            return {}
        value = (state.get("dynamic_state_json") or {}).get(CONTEXT_KEY)
        return value if isinstance(value, dict) else {}

    def save(self, session_public_id: str, patch: dict[str, Any]) -> None:
        """合并保存（CAS；冲突重读合并一次，再失败放弃——上下文属辅助数据）。"""
        try:
            current = self.load(session_public_id)
            merged = cap_context({**current, **patch})
            state = self._memory.get_state(session_public_id)
            try:
                self._memory.update_state(
                    session_public_id, {CONTEXT_KEY: merged}, state["state_revision"])
            except Exception:
                state = self._memory.get_state(session_public_id)
                self._memory.update_state(
                    session_public_id, {CONTEXT_KEY: merged}, state["state_revision"])
        except Exception:  # noqa: BLE001 —— 记录失败不影响 run 终态
            logger.debug("save decision context failed session=%s",
                         session_public_id, exc_info=True)

    def record_run(
        self, session_public_id: str, *, decision: dict[str, Any] | None,
        citations: list[dict[str, Any]], perm_version: int,
        epoch_s: float, explanation_mode: str | None = None,
    ) -> None:
        """run 终态后记录本轮决策与证据摘要（供下轮决策提示词与 CONTEXT_REUSE）。"""
        if not session_public_id:
            return
        patch: dict[str, Any] = {
            "last_decision": {
                "action": (decision or {}).get("action"),
                "tool": (decision or {}).get("tool"),
                "confidence": (decision or {}).get("confidence"),
                "decision_type": (decision or {}).get("decision_type"),
                "fallback_reason": (decision or {}).get("fallback_reason"),
                "explanation_mode": explanation_mode,
                "ts_epoch": epoch_s,
            },
        }
        if citations:
            patch["last_evidence"] = {
                "citations": _cap_citations(citations),
                "perm_version": int(perm_version),
                "ts_epoch": epoch_s,
            }
        self.save(session_public_id, patch)
