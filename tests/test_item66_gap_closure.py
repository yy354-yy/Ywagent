"""Item66 冻结口径补齐：effective policy 兼容、SEMANTIC 预算/layout 复用。"""

from __future__ import annotations

import hashlib

import pytest

from backend.core.modules.knowledge import pipeline as pipeline_mod
from backend.core.modules.knowledge.pipeline import (
    CHUNK_MODE_GENERAL,
    CHUNK_MODE_SEMANTIC,
    SEMANTIC_CALL_TIMEOUT_S,
    SEMANTIC_MAX_CALLS,
    SEMANTIC_MAX_TOTAL_CHARS,
    Section,
    SemanticChunkFallback,
    chunk_sections_with_meta,
    semantic_layout_chunk_fn,
    semantic_llm_chunk_fn,
)
from backend.core.modules.knowledge.planner import (
    DEFAULT_PIPELINE_POLICY,
    DEFAULT_PIPELINE_PUBLIC_ID,
    PIPELINE_POLICY_SCHEMA_VERSION,
    effective_pipeline_policy,
    normalize_pipeline_policy,
)

_ALL_FIVE = ["GENERAL", "PARENT_CHILD", "HEADING", "SEMANTIC", "QA"]


def _cfg(mode: str) -> dict:
    return {
        "mode": mode, "separator_preset": "PARAGRAPH", "separator": "\n\n",
        "chunk_size": 128, "overlap": 0, "parent_size": 512,
    }


def test_default_policy_allows_five_modes_and_writes_schema_v2():
    assert DEFAULT_PIPELINE_POLICY["allowed_modes"] == _ALL_FIVE
    assert DEFAULT_PIPELINE_POLICY["policy_schema_version"] == 2
    normalized = normalize_pipeline_policy({})
    assert normalized["allowed_modes"] == _ALL_FIVE
    assert normalized["policy_schema_version"] == 2
    assert normalized["defaults"]["mode"] == "PARENT_CHILD"
    assert normalized["defaults"]["separator_preset"] == "PARAGRAPH"
    assert normalized["defaults"]["separator"] == "\n\n"
    assert normalized["defaults"]["chunk_size"] == 128
    assert normalized["defaults"]["overlap"] == 0
    assert normalized["defaults"]["parent_size"] == 512


def test_effective_policy_legacy_default_seed_expands_five_modes_only():
    old_policy = {
        "allowed_modes": ["GENERAL", "PARENT_CHILD"],
        "defaults": {
            "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
            "separator": "\n\n", "chunk_size": 128, "overlap": 0,
            "parent_size": 512,
        },
        "clean_config": {"strategy": "STANDARD"},
    }
    seed = {"public_id": DEFAULT_PIPELINE_PUBLIC_ID,
            "is_default": True, "policy_json": old_policy}
    effective = effective_pipeline_policy(seed)
    assert effective["allowed_modes"] == _ALL_FIVE
    assert effective["policy_schema_version"] == PIPELINE_POLICY_SCHEMA_VERSION

    # 旧自定义模板显式 allowed_modes 不得被读时扩回
    custom = {"public_id": "kp_custom_1", "is_default": False,
              "policy_json": old_policy}
    assert effective_pipeline_policy(custom)["allowed_modes"] == [
        "GENERAL", "PARENT_CHILD"]

    # 新/编辑模板（schema=2 + 显式 2 项）读时不扩回
    v2_custom = {
        "public_id": "kp_custom_2", "is_default": True,
        "policy_json": {**old_policy, "policy_schema_version": 2},
    }
    assert effective_pipeline_policy(v2_custom)["allowed_modes"] == [
        "GENERAL", "PARENT_CHILD"]

    # is_default 且缺 version 且缺 clean_config 的旧行按默认模板兼容
    old_default_row = {
        "public_id": "kp_other_legacy", "is_default": True,
        "policy_json": {
            "allowed_modes": ["GENERAL", "HEADING"],
            "defaults": old_policy["defaults"],
        },
    }
    assert effective_pipeline_policy(old_default_row)["allowed_modes"] == _ALL_FIVE


def test_semantic_frozen_budget_constants():
    assert SEMANTIC_MAX_CALLS == 20
    assert SEMANTIC_MAX_TOTAL_CHARS == 60000
    assert SEMANTIC_CALL_TIMEOUT_S == 30.0
    assert pipeline_mod._LLM_SPLIT_MAX_CHARS == 12000
    assert pipeline_mod._LLM_SPLIT_KEEP_RATIO == 0.4


def test_semantic_missing_marker_or_low_keep_ratio_falls_back_general(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    body = "语义分段预算与标记协议测试正文，(1) 保持原文不变；(2) 内容足够长。"
    section = Section(section_path="章节A", text=body)
    cfg = {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 32}

    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {"content": body, "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as no_marker:
        semantic_llm_chunk_fn([section], cfg)
    assert no_marker.value.reason == "semantic_invalid_output"

    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {
            "content": body[:8] + "\n@@YWSPLIT@@\n" + body[8:18],
            "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as short_out:
        semantic_llm_chunk_fn([section], cfg)
    assert short_out.value.reason == "semantic_invalid_output"

    # 单章节 > 12000 字符：不调用模型，直接预算回退
    called = {"n": 0}
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: (called.__setitem__("n", called["n"] + 1),
                                      {"content": body, "finish_reason": "stop"})[1])
    huge = Section(section_path="超长章节", text="字" * 12001)
    with pytest.raises(SemanticChunkFallback) as budget:
        semantic_llm_chunk_fn([huge], cfg)
    assert budget.value.reason == "semantic_budget_exceeded"
    assert called["n"] == 0


def test_semantic_layout_build_and_replay_without_llm():
    s1 = Section(section_path="第1章", text="第一段语义内容。\n第二段语义内容延续。",
                 page_no=1)
    s2 = Section(section_path="第2章", text="第二章节的正文内容足够长，用于校验偏移。",
                 page_no=2)
    raw = [
        {"content": "第一段语义内容。", "section_path": "第1章 · 片段1", "page_no": 1},
        {"content": "第二段语义内容延续。", "section_path": "第1章 · 片段2", "page_no": 1},
        {"content": "第二章节的正文内容足够长，用于校验偏移。",
         "section_path": "第2章", "page_no": 2},
    ]
    layout = pipeline_mod._build_semantic_layout_from_raw([s1, s2], raw)
    assert layout is not None
    assert layout["mode"] == "SEMANTIC"
    assert layout["chapters"][0]["source_hash"] == hashlib.sha256(
        s1.text.encode("utf-8")).hexdigest()
    first_end = len("第一段语义内容。")
    second_start = s1.text.index("第二段语义内容延续。")
    assert layout["chapters"][0]["offsets"] == [
        [0, first_end], [second_start, second_start + len("第二段语义内容延续。")]]
    assert "text" not in layout and "content" not in layout
    assert "第一段语义内容" not in repr(layout)

    # 重试/resume/reindex：按 layout 复现，不调用 LLM，切分结果完全一致
    replayed = semantic_layout_chunk_fn([s1, s2], layout)
    assert [c["content"] for c in replayed] == [c["content"] for c in raw]
    assert [c["section_path"] for c in replayed] == [
        c["section_path"] for c in raw]
    assert [c["page_no"] for c in replayed] == [c["page_no"] for c in raw]

    # 源文本变更 → 旧 layout 不可用
    changed = [Section(section_path="第1章", text=s1.text + "新增", page_no=1), s2]
    with pytest.raises(SemanticChunkFallback) as invalid:
        semantic_layout_chunk_fn(changed, layout)
    assert invalid.value.reason == "semantic_layout_invalid"


def test_semantic_layout_missing_decision_falls_back_general_with_reason():
    body = "语义决策已存在但布局快照缺失的正文内容足够长，用于验证回退 GENERAL。"
    sections = [Section(section_path="ROOT", text=body)]

    def missing_fn(secs, cfg):
        raise SemanticChunkFallback("semantic_layout_missing")

    drafts, fallback = chunk_sections_with_meta(
        sections, {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 32},
        semantic_fn=missing_fn)
    assert fallback is not None
    assert fallback["runtime_fallback_reason"] == "semantic_layout_missing"
    assert fallback["runtime_fallback_from_mode"] == CHUNK_MODE_SEMANTIC
    assert fallback["applied_mode"] == CHUNK_MODE_GENERAL
    assert drafts, "回退 GENERAL 后仍应产出确定性的普通分段"
