"""business/disposition：处置动作执行入口（M4-55 重构）。

诊断编排第 7 步（候选落库后）按规则 `actions` 逐条执行：
`notify`（写 outbox 通知）、`analysis_task`（生成/复用分析任务）、
`attach_evidence`（证据已固化）；历史 `create_ticket` 按开关跳过。

本模块只做意图适配，具体能力分别落在 notification / diagnosis Service。
"""

from backend.core.modules.disposition.service import DispositionService, execute_intent

__all__ = ["DispositionService", "execute_intent"]
