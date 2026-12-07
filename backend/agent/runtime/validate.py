"""输出校验（M2-AG-09；02 §1.7「生成边界，v1.4 只保留可判定规则」）。

规则全部确定性实现，不调用模型自审，每条都能单测：

1. 引用存在：文本中的 `[E01]` 类证据引用必须出现在事实卡候选的
   supporting / missing 集合内（无候选即无可用证据引用）。
2. 数值与编号可溯源：百分比数值必须能在事实卡中找到原值；`INC-/TCK-/EMS-`
   类业务编号必须出现在事实卡（或调用方给出的附加白名单文本）中。
3. 禁用短语：`OPS_OUTPUT_GUARD_BANNED_PHRASES`（默认清单）逐条子串匹配。
4. 根因确定性：结论非 CONFIRMED 时，解释文本不得出现“根因是/确定是”等断言
   （CONFIRMED 只由人工复核写入，引擎不产出）。
5. 事实区只由后端渲染：本模块只校验/替换解释文本，绝不改写事实卡。

校验失败 → 回退结构化摘要（`explanation_mode=FALLBACK_SUMMARY`），
由调用方在 run.completed 记 `violation_recorded=true`；不重试模型。
"""

from __future__ import annotations

import json
import re
from typing import Any

DEFAULT_BANNED_PHRASES: tuple[str, ...] = (
    "根因准确率", "置信度", "已确认根因是", "根因就是",
)

_EVIDENCE_REF = re.compile(r"\[E(\d{1,3})\]")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_BIZ_NO = re.compile(r"\b(?:INC|TCK|EMS|WO|RN)-[A-Za-z0-9-]+")
_DEFINITE_CAUSE = ("根因是", "根因就是", "确定是", "已确认根因", "一定是")

VALID_CONFIRMED = "CONFIRMED"


def banned_phrases() -> list[str]:
    """读取配置（逗号分隔）；缺省用内置清单。"""
    try:
        from backend.settings import get_settings

        raw = getattr(get_settings(), "output_guard_banned_phrases", "") or ""
    except Exception:  # noqa: BLE001 —— 配置不可读时退回内置清单
        raw = ""
    phrases = [p.strip() for p in raw.split(",") if p.strip()]
    return phrases or list(DEFAULT_BANNED_PHRASES)


def _allowed_evidence_codes(fact_card: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    for candidate in fact_card.get("candidates") or []:
        for key in ("supporting", "missing"):
            for code in candidate.get(key) or []:
                codes.add(str(code))
    return codes


def _fact_card_numbers(fact_card: dict[str, Any]) -> set[float]:
    numbers: set[float] = set()
    for match in re.finditer(r"\d+(?:\.\d+)?", json.dumps(fact_card, ensure_ascii=False)):
        try:
            numbers.add(float(match.group(0)))
        except ValueError:
            continue
    return numbers


def validate_explanation(
    text: str,
    *,
    fact_card: dict[str, Any] | None = None,
    extra_sources: str = "",
    conclusion: str | None = None,
    phrases: list[str] | None = None,
) -> dict[str, Any]:
    """确定性校验解释文本；返回 {ok, violations:[{rule, detail}]}。"""
    card = fact_card or {}
    violations: list[dict[str, str]] = []

    # 1) 证据引用存在
    allowed = _allowed_evidence_codes(card)
    for ref in _EVIDENCE_REF.findall(text or ""):
        code = f"E{int(ref):02d}"
        if code not in allowed:
            violations.append({"rule": "evidence_ref", "detail": code})

    # 2) 百分比可溯源
    numbers = _fact_card_numbers(card)
    for raw in _PERCENT.findall(text or ""):
        try:
            value = float(raw)
        except ValueError:
            continue
        if not any(abs(value - known) < 1e-9 for known in numbers):
            violations.append({"rule": "number_traceable", "detail": f"{raw}%"})

    # 2b) 业务编号可溯源（事实卡 + 附加白名单文本）
    haystack = json.dumps(card, ensure_ascii=False) + "\n" + (extra_sources or "")
    for biz_no in _BIZ_NO.findall(text or ""):
        if biz_no not in haystack:
            violations.append({"rule": "identifier_traceable", "detail": biz_no})

    # 3) 禁用短语
    for phrase in (phrases if phrases is not None else banned_phrases()):
        if phrase and phrase in (text or ""):
            violations.append({"rule": "banned_phrase", "detail": phrase})

    # 4) 非 CONFIRMED 不得给出确定性根因断言
    if (conclusion or "") != VALID_CONFIRMED:
        for phrase in _DEFINITE_CAUSE:
            if phrase in (text or ""):
                violations.append({"rule": "definite_root_cause", "detail": phrase})

    return {"ok": not violations, "violations": violations}


def build_fallback_summary(fact_card: dict[str, Any] | None,
                           plan_evidence: list[dict[str, Any]] | None = None) -> str:
    """校验失败/模型不可用时的排查方向报告（值班人员可读、可直接行动）。"""
    card = fact_card or {}
    incident = card.get("incident") or {}
    status = card.get("root_cause_status") or {}

    biz_no = incident.get("biz_no") or incident.get("id") or "未知事件"
    inc_status = incident.get("status") or "UNKNOWN"
    lines = [f"事件 {biz_no}（状态 {inc_status}）初步分析：", ""]

    # ---- 可能原因方向 ----
    cause_codes = [
        str(c.get("cause_code")) for c in (card.get("candidates") or []) if c.get("cause_code")
    ]
    if cause_codes:
        lines.append("可能原因方向：" + "、".join(cause_codes))
    else:
        lines.append("尚未锁定具体原因，以下为基于现有信息的排查方向。")

    # ---- 多步取证结果摘要（值班人员可直接看的行动指引） ----
    if plan_evidence:
        lines.append("")
        lines.append("已执行的取证步骤及结果：")
        for e in plan_evidence[:6]:
            ok = "✅" if e.get("ok") else "❌"
            why = e.get("why") or e.get("tool", "")
            summary = (e.get("summary") or "")[:120]
            lines.append(f"  {ok} {e.get('tool','')}：{why}；结果：{summary}")

    # ---- 关键指标 ----
    metrics = card.get("metrics") or []
    if metrics:
        shown = "、".join(
            f"{m.get('metric_code')}={m.get('value')}{m.get('unit') or ''}"
            for m in metrics[:5]
        )
        lines.append("")
        lines.append("关键指标：" + shown)

    # ---- 关联工单 ----
    tickets = card.get("tickets") or []
    if tickets:
        shown = "、".join(
            f"{t.get('no') or t.get('biz_no') or '—'}（{t.get('status') or '—'}）"
            for t in tickets[:5]
        )
        lines.append("")
        lines.append("关联工单：" + shown)

    lines.append("")
    lines.append("建议：结合上述信息按处置手册排查；如需进一步定位，"
                 "请补充告警日志、变更记录或联系相关系统负责人。")
    return "\n".join(lines)
