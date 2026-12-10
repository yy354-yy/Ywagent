"""判定表（RU-04，02 §5.3 三值 × 证据等级 → 结论与处置意图）。

数据驱动判定表（RULE_VERDICT_TABLE）：每格 (verdict, evidence_level) 一行，
覆盖完整 3×3 矩阵；TRUE+HIGH 存在多个同级候选或实质反证时 → MANUAL_REQUIRED
（request_review，保留已有工单不新建）。引擎永不输出 CONFIRMED（只由人工复核写入）。
维护窗口内结论照常计算，处置意图被抑制并标注（suppressed 参数）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.core.engines.rule.evaluator import Verdict

# 证据等级（大写枚举，README §4）
HIGH, MEDIUM, LOW = "HIGH", "MEDIUM", "LOW"


@dataclass(frozen=True)
class Decision:
    """单格判定结果。"""

    conclusion: str            # SUSPECTED / INSUFFICIENT / NORMAL / MANUAL_REQUIRED
    create_ticket_intent: bool  # 历史字段：命中即"需要处置动作"（工单已下线，仅兼容）
    review_required: bool       # 是否要求人工复核标记
    note: str = ""
    notify_intent: bool = False    # 规则动作 notify：发通知
    analysis_intent: bool = False  # 规则动作 analysis_task：生成分析任务


def _d(conclusion: str, ticket: bool, review: bool = False, note: str = "") -> Decision:
    # ticket 参数现在表示"是否执行规则动作"；三个动作共用同一触发时机
    return Decision(conclusion, ticket, review, note, ticket, ticket)


# 判定表（v1.4 表，02 §5.3；引擎不输出 CONFIRMED）
RULE_VERDICT_TABLE: dict[tuple[str, str], Decision] = {
    # TRUE 行
    (Verdict.TRUE.value, HIGH): _d("SUSPECTED", True, note="唯一最高候选 → create_ticket"),
    (Verdict.TRUE.value, MEDIUM): _d("SUSPECTED", False, True,
                                     note="required 就绪但部分条件未知/缺 supporting → 不建单"),
    (Verdict.TRUE.value, LOW): _d("INSUFFICIENT", False, note="仅部分证据 → 待核查线索，不建单"),
    # UNKNOWN 行（UNKNOWN 绝不当 FALSE，也绝不触发建单）
    (Verdict.UNKNOWN.value, HIGH): _d("SUSPECTED", False, True,
                                      note="证据高但整体未知 → 不建单，review_required"),
    (Verdict.UNKNOWN.value, MEDIUM): _d("SUSPECTED", False, True,
                                        note="证据中且整体未知 → 不建单，review_required"),
    (Verdict.UNKNOWN.value, LOW): _d("INSUFFICIENT", False, note="证据低且整体未知 → 线索"),
    # FALSE 行（无命中）
    (Verdict.FALSE.value, HIGH): _d("NORMAL", False, note="整体 FALSE → 无命中"),
    (Verdict.FALSE.value, MEDIUM): _d("NORMAL", False, note="整体 FALSE → 无命中"),
    (Verdict.FALSE.value, LOW): _d("NORMAL", False, note="整体 FALSE → 无命中"),
}


def decide(
    verdict: str,
    evidence_level: str,
    *,
    multiple_candidates: bool = False,
    substantive_contradiction: bool = False,
    suppressed: bool = False,
) -> Decision:
    """查判定表（数据驱动；TRUE+HIGH 附加反证/多候选分支 → MANUAL_REQUIRED）。"""
    key = (verdict, evidence_level)
    if key not in RULE_VERDICT_TABLE:
        raise ValueError(f"判定表缺格: {key}")
    decision = RULE_VERDICT_TABLE[key]
    if (verdict == Verdict.TRUE.value and evidence_level == HIGH
            and (multiple_candidates or substantive_contradiction)):
        return _d("MANUAL_REQUIRED", False, True,
                  note="多个同级候选或存在实质反证 → request_review，保留已有工单不新建")
    if suppressed and decision.create_ticket_intent:
        return _d(decision.conclusion, False, decision.review_required,
                  note=decision.note + "；维护窗口/排除项抑制处置意图")
    return decision


def rule_verdict_to_evidence_level(
    verdict: str, *, required_ready: bool, supporting_ready: bool,
) -> str:
    """证据等级计算（02 §5.3 表，确定性）：required 全就绪+整体 TRUE+支持项齐 → HIGH。"""
    if verdict == Verdict.TRUE.value and required_ready and supporting_ready:
        return HIGH
    if required_ready:
        return MEDIUM
    return LOW


def conclusion_from_rule(rule_conclusion: str, decision: Decision) -> dict[str, Any]:
    """汇总结构化结论输出（DiagnosisResult 片段；引擎只输出判断与意图，不执行外呼）。"""
    intent = None
    if decision.create_ticket_intent:
        intent = {"type": "create_ticket", "conclusion_code": rule_conclusion}
    return {
        "conclusion": decision.conclusion,
        "conclusion_code": rule_conclusion if decision.conclusion in ("SUSPECTED", "MANUAL_REQUIRED") else None,
        "create_intent": intent,
        "notify_intent": decision.notify_intent,
        "analysis_intent": decision.analysis_intent,
        "review_required": decision.review_required,
        "note": decision.note,
    }
