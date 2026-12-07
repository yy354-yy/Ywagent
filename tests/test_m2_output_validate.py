"""M2-AG-09 输出校验单测（02 §1.7：v1.4 只保留可判定规则）。"""

from __future__ import annotations

import copy

from backend.agent.runtime.graph import FactCardNode
from backend.agent.runtime.validate import build_fallback_summary, validate_explanation

CARD = {
    "incident": {
        "id": "INC-20261202-000001", "biz_no": "INC-20261202-000001",
        "status": "ACTIVE", "occurred_at": "2026-12-02T00:00:00Z",
    },
    "root_cause_status": {
        "conclusion": "SUSPECTED", "evidence_completeness": "PARTIAL", "review_required": True,
    },
    "candidates": [{
        "asset_id": "A1", "cause_code": "CONNECTION_PRESSURE",
        "supporting": ["E01"], "missing": ["E03"],
    }],
    "impact": {"observed": [], "potential": [], "confirmed_no": [], "unknown": []},
    "metrics": [{"metric_code": "db.connection_usage", "value": 96.4, "unit": "percent"}],
    "tickets": [],
    "meta": {"analysis_version": 3},
}


def test_evidence_ref_must_exist() -> None:
    ok = validate_explanation("见 [E01]。", fact_card=CARD, conclusion="SUSPECTED")
    assert ok["ok"] is True
    bad = validate_explanation("见 [E99]。", fact_card=CARD, conclusion="SUSPECTED")
    assert bad["ok"] is False
    assert {"rule": "evidence_ref", "detail": "E99"} in bad["violations"]


def test_percent_must_be_traceable() -> None:
    ok = validate_explanation("使用率 96.4%。", fact_card=CARD, conclusion="SUSPECTED")
    assert ok["ok"] is True
    bad = validate_explanation("使用率 99.9%。", fact_card=CARD, conclusion="SUSPECTED")
    assert {"rule": "number_traceable", "detail": "99.9%"} in bad["violations"]


def test_identifier_must_be_traceable() -> None:
    ok = validate_explanation("关联 INC-20261202-000001。", fact_card=CARD)
    assert ok["ok"] is True
    bad = validate_explanation("关联 INC-20261202-999999。", fact_card=CARD)
    assert {"rule": "identifier_traceable", "detail": "INC-20261202-999999"} in bad["violations"]


def test_banned_phrase_and_definite_cause() -> None:
    banned = validate_explanation("根因准确率 99%。", fact_card=CARD, conclusion="SUSPECTED")
    rules = {v["rule"] for v in banned["violations"]}
    assert "banned_phrase" in rules
    definite = validate_explanation("根因是连接池耗尽", fact_card=CARD, conclusion="SUSPECTED")
    assert {"rule": "definite_root_cause", "detail": "根因是"} in definite["violations"]
    # 人工复核确认后的 CONFIRMED 允许确定性表述
    confirmed = validate_explanation("根因是连接池耗尽", fact_card=CARD, conclusion="CONFIRMED")
    assert all(v["rule"] != "definite_root_cause" for v in confirmed["violations"])


def test_fallback_summary_only_uses_fact_card() -> None:
    text = build_fallback_summary(CARD)
    assert "INC-20261202-000001" in text
    assert "初步分析" in text
    assert "CONNECTION_PRESSURE" in text
    assert "db.connection_usage=96.4percent" in text
    assert "处置手册排查" in text


def test_validation_never_rewrites_fact_card() -> None:
    card = copy.deepcopy(CARD)
    validate_explanation("根因是编造的 [E99]，99.9%", fact_card=card, conclusion="SUSPECTED")
    assert card == CARD


def test_incident_fallback_card_explicit_insufficient() -> None:
    card = FactCardNode._incident_fallback_card({
        "public_id": "INC-1", "biz_no": "INC-20261202-000001", "status": "ACTIVE",
        "first_alert_at": None, "tickets": [{"biz_no": "TCK-1", "status": "OPEN"}],
    })
    assert card["root_cause_status"]["conclusion"] == "INSUFFICIENT"
    assert card["root_cause_status"]["evidence_completeness"] == "UNKNOWN"
    assert card["meta"]["unavailable_reason"] == "NO_ANALYSIS_RUN"
    assert card["tickets"] == [{"no": "TCK-1", "status": "OPEN"}]
