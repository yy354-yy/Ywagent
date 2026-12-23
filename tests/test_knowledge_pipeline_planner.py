"""知识流水线 LLM 规划器（m4_0033 冻结契约）：纯函数/回退/严格解析测试。

不依赖数据库；覆盖：
- canonical nested policy（defaults/bounds/allowed_modes/llm_failure_policy/三项输入限制）
  与前端 flat defaults 兼容；
- LLM 恰好 7 字段；parent_size 来自模板 policy.defaults，不来自 LLM；
- 严格解析：单层 fence、单 JSON 对象、重复键、深度、长度、finish_reason；
- 严格校验：未知/缺失/类型/枚举/NaN/inf/bool/越界/overlap/分隔符/reason/confidence；
  任何非法 → PlannerDecisionError → 整包确定性回退，不 clamp、不 adjustments 归一；
- 快照扁平字段、tokens 扁平、input_digest/input_stats、无 raw_output/正文/prompt；
- 超时/路由失败/异常均回退不抛异常。
"""

from __future__ import annotations

import json

import pytest

from backend.core.modules.knowledge.planner import (
    DEFAULT_PIPELINE_POLICY,
    PLANNER_PROMPT_VERSION,
    PlannerDecisionError,
    build_planner_messages,
    build_structure_summary,
    fallback_chunk_config,
    normalize_pipeline_policy,
    plan_chunk_config,
    validate_planner_decision,
)
from backend.shared.common.errors import ApiError


def _decision(**overrides) -> dict:
    payload = {
        "mode": "PARENT_CHILD",
        "separator_preset": "PARAGRAPH",
        "separator": "\n\n",
        "chunk_size": 256,
        "overlap": 32,
        "reason": "标题层级清晰，使用父子分段保留上下文",
        "confidence": 0.88,
    }
    payload.update(overrides)
    return payload


def _defaults(**overrides) -> dict:
    payload = {
        "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
        "separator": "\n\n", "chunk_size": 256, "overlap": 32,
        "parent_size": 512,
    }
    payload.update(overrides)
    return payload


def _content(**overrides) -> str:
    return json.dumps(_decision(**overrides), ensure_ascii=False)


def _chat_result(content, **overrides) -> dict:
    result = {
        "content": content,
        "finish_reason": "stop",
        "model": "pytest-chat-model",
        "provider": "pytest-provider",
        "config_id": 321,
        "usage": {"prompt_tokens": 120, "completion_tokens": 40,
                  "total_tokens": 160},
        "latency_ms": 456,
    }
    result.update(overrides)
    return result


class _Section:
    def __init__(self, text: str, path: str = "第1章", page_no: int | None = 1):
        self.text = text
        self.section_path = path
        self.page_no = page_no


SECTIONS = [
    _Section("# 标题一\n\n第一段内容。\n\n第二段内容。", "第1章/1.1", 1),
    _Section("# 标题二\n\n另一段内容。", "第2章", 2),
]


# ── 策略：canonical nested + 前端 flat ───────────────────────────────────────
def test_default_policy_and_fallback_config():
    policy = normalize_pipeline_policy(None)
    assert policy == DEFAULT_PIPELINE_POLICY
    assert policy["allowed_modes"] == [
        "GENERAL", "PARENT_CHILD", "HEADING", "SEMANTIC", "QA"]
    assert policy["clean_config"] == {"strategy": "STANDARD"}
    assert policy["defaults"]["parent_size"] == 512
    assert policy["llm_failure_policy"] == "FALLBACK"
    assert policy["max_input_chars"] == 8000
    assert policy["sample_max_sections"] == 20
    assert policy["section_sample_chars"] == 300
    assert fallback_chunk_config({}) == {
        "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
        "separator": "\n\n", "chunk_size": 128, "overlap": 0,
        "parent_size": 512,
    }


def test_policy_frontend_flat_defaults_and_nested_bounds():
    policy = normalize_pipeline_policy({
        "default_mode": "general",
        "default_separator_preset": "line",
        "default_separator": "\n",
        "default_chunk_size": 300,
        "default_overlap": 40,
        "default_parent_size": 600,
        "bounds": {
            "chunk_size_min": 64, "chunk_size_max": 512,
            "parent_size_min": 128, "parent_size_max": 2048,
            "overlap_max_ratio": 0.25, "separator_max_length": 4,
        },
        "allowed_modes": ["GENERAL"],
    })
    assert policy["defaults"] == {
        "mode": "GENERAL", "separator_preset": "LINE", "separator": "\n",
        "chunk_size": 300, "overlap": 40, "parent_size": 600,
    }
    assert policy["bounds"]["chunk_size_min"] == 64
    assert policy["bounds"]["overlap_max_ratio"] == 0.25

    # 非 CUSTOM 预设的 separator 自动对齐预设值
    p2 = normalize_pipeline_policy({
        "defaults": _defaults(separator_preset="LINE", separator="|"),
        "bounds": DEFAULT_PIPELINE_POLICY["bounds"],
    })
    assert p2["defaults"]["separator"] == "\n"


@pytest.mark.parametrize("raw,field,reason", [
    ([], "policy", "must_be_object"),
    ({"unknown": 1}, "policy.unknown", "unknown_field"),
    ({"allowed_modes": []}, "allowed_modes", "must_be_non_empty_list"),
    ({"allowed_modes": ["GENERAL", "BAD"]}, "allowed_modes.1", "invalid_value"),
    ({"llm_failure_policy": "RETRY"}, "llm_failure_policy", "invalid_value"),
    ({"max_input_chars": 100}, "max_input_chars", "out_of_bounds"),
    ({"sample_max_sections": 0}, "sample_max_sections", "out_of_bounds"),
    ({"section_sample_chars": 3000}, "section_sample_chars", "out_of_bounds"),
    ({"bounds": {"chunk_size_min": 10}}, "bounds.chunk_size_max", "required"),
    ({"bounds": {**DEFAULT_PIPELINE_POLICY["bounds"],
                 "chunk_size_min": 10}}, "bounds.chunk_size_min", "out_of_bounds"),
    ({"bounds": {**DEFAULT_PIPELINE_POLICY["bounds"],
                 "overlap_max_ratio": 0.9}}, "bounds.overlap_max_ratio",
     "out_of_bounds"),
    ({"bounds": {**DEFAULT_PIPELINE_POLICY["bounds"],
                 "separator_max_length": 9}}, "bounds.separator_max_length",
     "out_of_bounds"),
    ({"bounds": {**DEFAULT_PIPELINE_POLICY["bounds"],
                 "chunk_size_min": 500, "chunk_size_max": 400}},
     "bounds.chunk_size_min", "must_be_lte_chunk_size_max"),
    ({"defaults": _defaults(parent_size=128)}, "defaults.parent_size",
     "must_be_gte_chunk_size"),
    ({"defaults": _defaults(chunk_size=40, overlap=30)}, "defaults.overlap",
     "out_of_bounds"),
    ({"defaults": _defaults(separator="")}, "defaults.separator",
     "length_out_of_bounds"),
    ({"defaults": _defaults(separator="123456789")}, "defaults.separator",
     "length_out_of_bounds"),
    ({"defaults": {**_defaults(), "chunk_strategy": "X"}}, "defaults.chunk_strategy",
     "unknown_field"),
])
def test_policy_invalid_values_raise_0422(raw, field, reason):
    with pytest.raises(ApiError) as exc:
        normalize_pipeline_policy(raw)
    assert exc.value.code == "COMMON-0422"
    details = exc.value.details or {}
    assert details["field"] == field
    if reason:
        assert details["reason"] == reason


# ── LLM 7 字段严格校验 ───────────────────────────────────────────────────────
def test_validate_valid_exactly_seven_fields_and_parent_from_policy():
    out = validate_planner_decision(_decision())
    assert out["applied_config"] == {
        "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
        "separator": "\n\n", "chunk_size": 256, "overlap": 32,
        "parent_size": 512,
    }
    assert out["requested_config"]["parent_size"] == 512
    assert out["reason"].startswith("标题层级")
    assert out["confidence"] == 0.88
    assert out["adjustments"] == []

    custom = validate_planner_decision(
        _decision(separator_preset="CUSTOM", separator="###", mode="GENERAL"))
    assert custom["applied_config"]["separator"] == "###"
    assert custom["applied_config"]["parent_size"] == 512

    # parent_size 来自模板 defaults，而不是 LLM
    policy = {
        "defaults": {"mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
                     "separator": "\n\n", "chunk_size": 128, "overlap": 0,
                     "parent_size": 1024},
    }
    out2 = validate_planner_decision(_decision(), policy=policy)
    assert out2["applied_config"]["parent_size"] == 1024


def test_validate_rejects_non_custom_separator_mismatch_and_no_clamp():
    with pytest.raises(PlannerDecisionError) as exc:
        validate_planner_decision(_decision(separator_preset="LINE", separator="|"))
    assert exc.value.reason == "separator_preset_mismatch"

    # 越界绝不 clamp：整包拒绝
    for overrides in (
        {"chunk_size": 999999}, {"chunk_size": 16}, {"overlap": 999999},
        {"overlap": 256}, {"confidence": 1.5}, {"confidence": -0.1},
        {"separator": "123456789"}, {"reason": "x" * 1001},
    ):
        with pytest.raises(PlannerDecisionError):
            validate_planner_decision(_decision(**overrides))

    # overlap 上限 = min(chunk//2, floor(chunk*ratio))
    policy = {"bounds": {**DEFAULT_PIPELINE_POLICY["bounds"],
                         "overlap_max_ratio": 0.2}}
    with pytest.raises(PlannerDecisionError) as exc:
        validate_planner_decision(
            _decision(chunk_size=100, overlap=21), policy=policy)
    assert exc.value.reason == "out_of_bounds:overlap"
    ok = validate_planner_decision(
        _decision(chunk_size=100, overlap=20), policy=policy)
    assert ok["applied_config"]["overlap"] == 20


def test_validate_rejects_parent_child_when_parent_lt_chunk_and_fallback():
    policy = normalize_pipeline_policy({
        "allowed_modes": ["GENERAL", "PARENT_CHILD"],
        "defaults": {
            "mode": "GENERAL", "separator_preset": "PARAGRAPH",
            "separator": "\n\n", "chunk_size": 1024, "overlap": 0,
            "parent_size": 512,
        },
    })
    with pytest.raises(PlannerDecisionError, match="parent_size_lt_chunk_size"):
        validate_planner_decision(
            _decision(mode="PARENT_CHILD", chunk_size=1024, overlap=0),
            policy=policy)
    ok = validate_planner_decision(
        _decision(mode="PARENT_CHILD", chunk_size=512, overlap=0),
        policy=policy)
    assert ok["applied_config"]["parent_size"] == 512
    assert ok["applied_config"]["chunk_size"] == 512


def test_validate_rejects_unknown_missing_types_bool_and_enum():
    good = _decision()
    # parent_size / chunk_strategy 等未知字段都拒绝
    for extra in ({"parent_size": 1024}, {"chunk_strategy": "X"}):
        bad = {**good, **extra}
        with pytest.raises(PlannerDecisionError) as exc:
            validate_planner_decision(bad)
        assert exc.value.reason.startswith("unknown_field:")
    for field in good:
        bad = {k: v for k, v in good.items() if k != field}
        with pytest.raises(PlannerDecisionError) as exc:
            validate_planner_decision(bad)
        assert exc.value.reason == f"missing_field:{field}"

    cases = [
        ({"confidence": True}, "invalid_type:confidence"),
        ({"confidence": float("nan")}, "invalid_type:confidence"),
        ({"confidence": float("inf")}, "invalid_type:confidence"),
        ({"confidence": "0.5"}, "invalid_type:confidence"),
        ({"chunk_size": "128"}, "invalid_type:chunk_size"),
        ({"chunk_size": True}, "invalid_type:chunk_size"),
        ({"chunk_size": 128.5}, "invalid_type:chunk_size"),
        ({"overlap": 1.5}, "invalid_type:overlap"),
        ({"overlap": True}, "invalid_type:overlap"),
        ({"mode": "NOPE"}, "invalid_value:mode"),
        ({"mode": 1}, "invalid_type:mode"),
        ({"separator_preset": "NOPE"}, "invalid_value:separator_preset"),
        ({"separator": ""}, "invalid_value:separator:empty"),
        ({"separator": 123}, "invalid_type:separator"),
        ({"reason": "   "}, "invalid_value:reason:empty"),
        ({"reason": 123}, "invalid_type:reason"),
    ]
    for overrides, expected in cases:
        with pytest.raises(PlannerDecisionError) as exc:
            validate_planner_decision({**good, **overrides})
        assert exc.value.reason == expected

    general_policy = {
        "allowed_modes": ["GENERAL"],
        "defaults": _defaults(mode="GENERAL"),
    }
    with pytest.raises(PlannerDecisionError) as exc:
        validate_planner_decision(
            _decision(mode="PARENT_CHILD"), policy=general_policy)
    assert exc.value.reason == "mode_not_allowed"


# ── 规划调用：严格解析 / 快照 / 回退 ─────────────────────────────────────────
def test_plan_success_flat_snapshot_and_no_raw_output():
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append((messages, kwargs))
        return _chat_result("```json\n" + _content() + "\n```")

    decision = plan_chunk_config(
        SECTIONS, doc_type="MD", route_key="chat-default", policy={},
        run_id=7, doc_id=11, doc_version_id=22, chat_fn=fake_chat)
    assert decision["source"] == "LLM"
    assert decision["fallback"] is False
    assert decision["fallback_reason"] is None
    assert decision["parse_error"] is None
    assert decision["prompt_version"] == PLANNER_PROMPT_VERSION
    assert decision["route_key"] == "chat-default"
    assert decision["model_name"] == "pytest-chat-model"
    assert decision["provider"] == "pytest-provider"
    assert decision["config_id"] == 321
    assert decision["finish_reason"] == "stop"
    assert decision["tokens"] == 160
    assert decision["prompt_tokens"] == 120
    assert decision["completion_tokens"] == 40
    assert decision["latency_ms"] == 456
    assert decision["confidence"] == 0.88
    assert decision["adjustments"] == []
    assert decision["requested_config"]["chunk_size"] == 256
    assert decision["applied_config"]["parent_size"] == 512
    assert isinstance(decision["input_digest"], str) and len(decision["input_digest"]) == 64
    assert decision["input_stats"]["section_count"] == 2
    # 不落库 raw_output / 正文 / 完整 prompt / 凭据
    for forbidden in ("raw_output", "evidence", "planner_version", "created_at"):
        assert forbidden not in decision
    serialized = json.dumps(decision, ensure_ascii=False)
    assert "第一段内容" not in serialized
    assert "pytest-chat-model" in serialized

    messages, kwargs = calls[0]
    assert kwargs["route_key"] == "chat-default"
    assert kwargs["max_tokens"] == 1024
    assert kwargs["temperature"] == 0.1
    assert kwargs["usage_ctx"] == {
        "app_ref": "knowledge_pipeline", "doc_id": 11,
        "doc_version_id": 22, "run_id": 7,
    }
    assert messages[0]["role"] == "system"
    assert "不可信数据" in messages[0]["content"]
    assert "不得调用工具" in messages[0]["content"]
    assert "只输出一个 JSON" in messages[0]["content"]
    assert "parent_size" not in json.loads(_content())


def _assert_fallback(decision: dict, parse_error: str | None = None) -> None:
    assert decision["source"] == "FALLBACK"
    assert decision["fallback"] is True
    assert decision["fallback_reason"]
    assert decision["applied_config"] == fallback_chunk_config({})
    assert decision["requested_config"] is None
    assert decision["adjustments"] == []
    assert decision["confidence"] is None
    assert decision["reason"]
    assert len(decision["reason"]) <= 1000
    if parse_error is not None:
        assert decision["parse_error"] == parse_error


@pytest.mark.parametrize("content,parse_error", [
    ("", "empty_response"),
    ("   ", "empty_response"),
    ("hello", "not_json_object"),
    ("以下是决策：" + _content(), "not_json_object"),
    (_content() + " 以上", "not_json_object"),
    (_content() + _content(), "invalid_json"),
    (_content() + "{}", "invalid_json"),
    ("```json\n" + _content() + "\n```\n后记", "invalid_fence"),
    ("```json\n" + _content() + "\n```\n```json\n" + _content() + "\n```",
     "invalid_fence"),
    ("```json\n" + _content(), "invalid_fence"),
    ("```yaml\n" + _content() + "\n```", "invalid_fence"),
    ('{"mode":"GENERAL","mode":"PARENT_CHILD"}', "duplicate_key:mode"),
    (json.dumps({**_decision(), "extra": {"a": {"b": 1}}}), "too_deep"),
    (json.dumps({**_decision(), "padding_field": "x" * 4100}), "too_long"),
    ("{bad json", "not_json_object"),
    (b"\xff\xfe", "invalid_utf8"),
    (None, "invalid_type:content"),
])
def test_plan_strict_parse_failures_fallback(content, parse_error):
    decision = plan_chunk_config(
        SECTIONS, doc_type="MD", route_key="chat-default", policy={},
        chat_fn=lambda messages, **kwargs: _chat_result(content))
    _assert_fallback(decision, parse_error)


def test_plan_finish_reason_length_and_invalid_output_fallback():
    decision = plan_chunk_config(
        SECTIONS, doc_type="MD", policy={},
        chat_fn=lambda messages, **kwargs: _chat_result(
            _content(), finish_reason="length"))
    _assert_fallback(decision, "finish_reason_length")
    assert decision["finish_reason"] == "length"

    decision2 = plan_chunk_config(
        SECTIONS, doc_type="MD", policy={},
        chat_fn=lambda messages, **kwargs: _chat_result(
            _content(parent_size=2048)))
    _assert_fallback(decision2, "unknown_field:parent_size")

    decision3 = plan_chunk_config(
        SECTIONS, doc_type="MD", policy={},
        chat_fn=lambda messages, **kwargs: _chat_result(
            _content(separator_preset="LINE", separator="|")))
    _assert_fallback(decision3, "separator_preset_mismatch")

    # 快照仅保留脱敏错误，不写入原始响应
    assert "parent_size" in (decision2["parse_error"] or "")


def test_plan_failure_modes_fallback_and_no_exception():
    def raise_model(messages, **kwargs):
        raise ApiError("MODEL-1003", message="chat route missing")

    d1 = plan_chunk_config(
        SECTIONS, doc_type="MD", route_key="missing",
        policy={}, chat_fn=raise_model)
    _assert_fallback(d1)
    assert d1["error_code"] == "MODEL-1003"
    assert d1["fallback_reason"].startswith("model_not_configured")
    assert d1["route_key"] == "missing"

    def raise_route(messages, **kwargs):
        raise ApiError("MODEL-1002", message="upstream failed")

    d2 = plan_chunk_config(
        SECTIONS, doc_type="MD", route_key="chat-default",
        policy={}, chat_fn=raise_route)
    _assert_fallback(d2)
    assert d2["error_code"] == "MODEL-1002"
    assert d2["fallback_reason"].startswith("route_failure")

    def raise_boom(messages, **kwargs):
        raise RuntimeError("boom token=secret-value")

    d3 = plan_chunk_config(
        SECTIONS, doc_type="MD", route_key="chat-default",
        policy={}, chat_fn=raise_boom)
    _assert_fallback(d3)
    assert "secret-value" not in json.dumps(d3, ensure_ascii=False)
    assert len(d3["error_reason"]) <= 300

    def timeout(messages, **kwargs):
        raise TimeoutError("planner_timeout_0.001s")

    d4 = plan_chunk_config(
        SECTIONS, doc_type="MD", route_key="chat-default",
        policy={}, chat_fn=timeout)
    _assert_fallback(d4)
    assert d4["fallback_reason"].startswith("timeout")

    # 非法策略：仍返回合法默认回退
    d5 = plan_chunk_config(
        SECTIONS, doc_type="MD", policy={"defaults": {"mode": "BAD"}},
        chat_fn=lambda messages, **kwargs: _chat_result(_content()))
    assert d5["source"] == "FALLBACK"
    assert d5["applied_config"] == fallback_chunk_config({})
    assert d5["fallback_reason"].startswith("invalid_policy")


def test_plan_success_usage_missing_and_custom_policy():
    def fake_chat(messages, **kwargs):
        return {"content": _content(mode="GENERAL", separator_preset="SENTENCE",
                                    separator="。", chunk_size=120, overlap=10),
                "finish_reason": "stop", "model": "m"}

    policy = {
        "defaults": {"mode": "GENERAL", "separator_preset": "PARAGRAPH",
                     "separator": "\n\n", "chunk_size": 128, "overlap": 0,
                     "parent_size": 256},
        "bounds": {**DEFAULT_PIPELINE_POLICY["bounds"],
                   "chunk_size_min": 100, "chunk_size_max": 200},
        "allowed_modes": ["GENERAL"],
    }
    d = plan_chunk_config(
        SECTIONS, doc_type="MD", policy=policy, chat_fn=fake_chat)
    assert d["source"] == "LLM"
    assert d["applied_config"]["parent_size"] == 256
    assert d["applied_config"]["separator"] == "。"
    assert d["tokens"] is None
    assert d["prompt_tokens"] is None
    assert d["completion_tokens"] is None
    assert d["provider"] is None
    assert d["config_id"] is None


# ── 结构摘要 ─────────────────────────────────────────────────────────────────
def test_structure_summary_sanitized_truncated_and_digest_stable():
    sections = [
        _Section("正常内容 " + "甲" * 500 + " password=topsecret",
                 "第1章", 1),
        _Section("乙" * 900, "第2章", 2),
        _Section("尾部内容", "第3章", 3),
    ]
    policy = {
        "max_input_chars": 1200,
        "sample_max_sections": 2,
        "section_sample_chars": 100,
    }
    summary = build_structure_summary(sections, doc_type="MD", policy=policy)
    encoded = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    assert len(encoded) <= 1200
    assert summary["section_count"] == 3
    assert summary["sampled_sections"] <= 2
    assert summary["truncated"] is True
    assert "topsecret" not in encoded
    assert "***" in encoded or "password" not in encoded

    # 提示词消息包含安全约束与结构摘要，且摘要不可信说明
    policy_full = normalize_pipeline_policy({})
    summary2 = build_structure_summary(sections, doc_type="MD", policy=policy_full)
    messages = build_planner_messages(summary2, policy=policy_full)
    assert len(messages) == 2
    assert "不可信数据" in messages[0]["content"]
    assert "parent_size" not in json.dumps(
        json.loads(messages[1]["content"].split("\n", 1)[1])["policy"]["output_fields"])
    assert "parent_size" not in [
        f for f in json.loads(messages[1]["content"].split("\n", 1)[1])["policy"]["output_fields"]]

    def fake_chat(messages, **kwargs):
        return _chat_result(_content())

    d1 = plan_chunk_config(SECTIONS, doc_type="MD", policy=policy_full,
                           chat_fn=fake_chat)
    d2 = plan_chunk_config(SECTIONS, doc_type="MD", policy=policy_full,
                           chat_fn=fake_chat)
    assert d1["input_digest"] == d2["input_digest"]
    assert d1["input_stats"] == d2["input_stats"]
    assert d1["input_stats"]["section_count"] == 2


def test_project_decision_whitelist_empty_and_no_raw_leak():
    from backend.core.modules.knowledge.planner import (
        DECISION_FIELDS,
        manual_chunk_decision,
        project_decision,
    )

    # 空/非 dict 快照不伪造 FALLBACK 骨架（RUNNING 初始空决策显示为空）
    assert project_decision({}) == {}
    assert project_decision(None) == {}
    assert project_decision("x") == {}

    cfg = {
        "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
        "separator": "\n\n", "chunk_size": 128, "overlap": 0, "parent_size": 512,
    }
    base = manual_chunk_decision(cfg)
    dirty = dict(base)
    dirty.update({
        "raw_output": "SECRET-RAW", "evidence": {"summary": "正文", "sample": "样本"},
        "prompt": "完整 prompt", "unknown_field": "x",
        "applied_config": {**cfg, "evil": "x"},
        "requested_config": cfg,
        "adjustments": [{"x": 1}],
        "error_reason": "password=abc token=xyz " + "x" * 500,
        "fallback": False, "source": "LLM",
    })
    projected = project_decision(dirty)
    assert set(projected) == set(DECISION_FIELDS)
    assert "raw_output" not in projected and "evidence" not in projected
    assert "prompt" not in projected and "unknown_field" not in projected
    assert set(projected["applied_config"]) == {
        "mode", "separator_preset", "separator", "chunk_size", "overlap", "parent_size"}
    assert projected["source"] == "LLM" and projected["fallback"] is False
    assert projected["requested_config"] is not None
    assert "abc" not in (projected["error_reason"] or "")
    assert len(projected["error_reason"] or "") <= 300

    fallback_dirty = dict(dirty)
    fallback_dirty.update({"source": "FALLBACK", "fallback": True})
    projected_fb = project_decision(fallback_dirty)
    assert projected_fb["source"] == "FALLBACK" and projected_fb["fallback"] is True
    assert projected_fb["adjustments"] == []
    assert projected_fb["requested_config"] is None
