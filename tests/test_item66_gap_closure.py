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
    SEMANTIC_TOTAL_TIMEOUT_S,
    Section,
    SemanticChunkFallback,
    chunk_sections_with_meta,
    semantic_layout_chunk_fn,
    semantic_llm_chunk_fn,
    semantic_target_chars,
)
from backend.core.modules.knowledge.planner import (
    DEFAULT_PIPELINE_POLICY,
    DEFAULT_PIPELINE_PUBLIC_ID,
    PIPELINE_POLICY_SCHEMA_VERSION,
    effective_pipeline_policy,
    normalize_pipeline_policy,
)

_ALL_FIVE = ["GENERAL", "PARENT_CHILD", "HEADING", "QA", "SEMANTIC"]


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

    # is_default 且缺 version 且缺 clean_config 的旧默认行兼容 5 项；
    # 旧自定义模板（显式 clean_config）保持显式 allowed_modes
    old_default_row = {
        "public_id": "kp_other_legacy", "is_default": True,
        "policy_json": {
            "allowed_modes": ["GENERAL", "HEADING"],
            "defaults": {**old_policy["defaults"], "mode": "HEADING"},
        },
    }
    assert effective_pipeline_policy(old_default_row)["allowed_modes"] == _ALL_FIVE
    old_custom_row = {
        "public_id": "kp_custom_legacy", "is_default": False,
        "policy_json": {
            "allowed_modes": ["GENERAL", "HEADING"],
            "defaults": {**old_policy["defaults"], "mode": "HEADING"},
            "clean_config": {"strategy": "STANDARD"},
        },
    }
    assert effective_pipeline_policy(old_custom_row)["allowed_modes"] == [
        "GENERAL", "HEADING"]


def test_semantic_frozen_budget_constants():
    assert SEMANTIC_MAX_CALLS == 20
    assert SEMANTIC_MAX_TOTAL_CHARS == 60000
    assert SEMANTIC_CALL_TIMEOUT_S == 30.0
    assert SEMANTIC_TOTAL_TIMEOUT_S == 90.0
    assert pipeline_mod._LLM_SPLIT_MAX_CHARS == 12000
    assert pipeline_mod._LLM_SPLIT_KEEP_RATIO == 0.4
    assert pipeline_mod.SEMANTIC_MAX_SECTION_CHARS == 12000
    assert pipeline_mod.SEMANTIC_MIN_TOTAL_CHARS == 200
    assert pipeline_mod.SEMANTIC_KEEP_RATIO_MIN == 0.4
    assert pipeline_mod.SEMANTIC_KEEP_RATIO_MAX == 1.05
    assert semantic_target_chars(32) == 400
    assert semantic_target_chars(128) == 512
    assert semantic_target_chars(500) == 2000
    assert semantic_target_chars(5000) == 4000


def test_semantic_missing_marker_or_ratio_out_of_range_falls_back_general(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    body = ("语义分段预算与标记协议测试正文，保持原文不变，内容足够长用于校验。") * 8
    assert len(body) >= 200
    section = Section(section_path="章节A", text=body)
    cfg = {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 32}

    # 无标记 / 单段：semantic_no_boundary
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {"content": body, "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as no_marker:
        semantic_llm_chunk_fn([section], cfg)
    assert no_marker.value.reason == "semantic_no_boundary"

    # 模型输出保留比例 < 0.4
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {
            "content": body[:8] + "\n@@YWSPLIT@@\n" + body[8:18],
            "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as short_out:
        semantic_llm_chunk_fn([section], cfg)
    assert short_out.value.reason == "semantic_output_too_short"

    # 模型输出保留比例 > 1.05
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {
            "content": body + "\n@@YWSPLIT@@\n" + body[:30],
            "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as long_out:
        semantic_llm_chunk_fn([section], cfg)
    assert long_out.value.reason == "semantic_output_expanded"

    # 单章节 > 12000 字符：不调用模型，直接回退 semantic_input_too_long
    called = {"n": 0}
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: (called.__setitem__("n", called["n"] + 1),
                                      {"content": body, "finish_reason": "stop"})[1])
    huge = Section(section_path="超长章节", text="字" * 12001)
    with pytest.raises(SemanticChunkFallback) as too_long:
        semantic_llm_chunk_fn([huge], cfg)
    assert too_long.value.reason == "semantic_input_too_long"
    assert called["n"] == 0

    # 总字符 < 200：不调用模型，直接回退 semantic_input_too_short
    short = Section(section_path="短章节", text="短文本内容不足二百字。")
    with pytest.raises(SemanticChunkFallback) as too_short:
        semantic_llm_chunk_fn([short], cfg)
    assert too_short.value.reason == "semantic_input_too_short"
    assert called["n"] == 0


def test_semantic_reasons_model_unavailable_error_and_flat_constraints(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    body = ("语义分段路由与平铺约束测试正文，保持内容完整并验证按配置切块。") * 8
    sections = [Section(section_path="章节A", text=body)]
    cfg = {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 32,
           "separator": "\n\n", "overlap": 0}

    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: (_ for _ in ()).throw(
            RuntimeError("route unavailable")))
    with pytest.raises(SemanticChunkFallback) as unavailable:
        semantic_llm_chunk_fn(sections, cfg)
    assert unavailable.value.reason == "semantic_model_unavailable"

    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: (_ for _ in ()).throw(
            RuntimeError("gateway down")))
    with pytest.raises(SemanticChunkFallback) as model_err:
        semantic_llm_chunk_fn(sections, cfg)
    assert model_err.value.reason == "semantic_model_error"

    # 语义边界经 chunk_sections_with_meta 后平铺，并受 chunk_size/overlap/separator 约束
    def fake_semantic(secs, c):
        text = secs[0].text
        mid = len(text) // 2
        return [
            {"content": text[:mid], "section_path": "章节A · 片段1", "page_no": 1},
            {"content": text[mid:], "section_path": "章节A · 片段2", "page_no": 1},
        ]

    drafts, fallback = chunk_sections_with_meta(
        sections, cfg, semantic_fn=fake_semantic)
    assert fallback is None
    assert len(drafts) >= 2
    assert all(d.parent is None for d in drafts)
    assert all(len(d.content) <= 32 for d in drafts)


def test_semantic_path_control_chars_and_zero_call_budget(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    body = ("语义段路径与控制字符校验正文，内容足够长并且保持原文完整。") * 8
    section = Section(section_path="章节A", text=body, page_no=3)
    cfg = {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 500}
    mid = len(body) // 2
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {
            "content": body[:mid] + "\n@@YWSPLIT@@\n" + body[mid:],
            "finish_reason": "stop"})
    raw = semantic_llm_chunk_fn([section], cfg)
    assert [c["section_path"] for c in raw] == [
        "章节A · 语义1", "章节A · 语义2"]
    assert all(c["page_no"] == 3 for c in raw)

    # 控制字符 → semantic_invalid_output
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda self, messages, **kw: {
            "content": body[:mid] + "\x07\n@@YWSPLIT@@\n" + body[mid:],
            "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as ctrl:
        semantic_llm_chunk_fn([section], cfg)
    assert ctrl.value.reason == "semantic_invalid_output"

    # 预计算超调用数 / 总墙钟<=0 → 零调用 semantic_budget_exceeded
    called = {"n": 0}

    def _count(self, messages, **kw):
        called["n"] += 1
        return {"content": body[:mid] + "\n@@YWSPLIT@@\n" + body[mid:],
                "finish_reason": "stop"}

    monkeypatch.setattr(ModelGateway, "chat", _count)
    many = [Section(section_path=f"S{i}", text="短章节正文内容足够多。") for i in range(21)]
    with pytest.raises(SemanticChunkFallback) as many_budget:
        semantic_llm_chunk_fn(many, cfg)
    assert many_budget.value.reason == "semantic_budget_exceeded"
    assert called["n"] == 0
    with pytest.raises(SemanticChunkFallback) as wall_budget:
        semantic_llm_chunk_fn([section], cfg, total_timeout_s=0)
    assert wall_budget.value.reason == "semantic_budget_exceeded"
    assert called["n"] == 0


def test_semantic_layout_build_and_replay_without_llm():
    s1 = Section(section_path="第1章", text="第一段语义内容。\n第二段语义内容延续。",
                 page_no=1)
    s2 = Section(section_path="第2章", text="第二章节的正文内容足够长，用于校验偏移。",
                 page_no=2)
    raw = [
        {"content": "第一段语义内容。", "section_path": "第1章 · 语义1", "page_no": 1},
        {"content": "第二段语义内容延续。", "section_path": "第1章 · 语义2", "page_no": 1},
        {"content": "第二章节的正文内容足够长，用于校验偏移。",
         "section_path": "第2章 · 语义1", "page_no": 2},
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
    # 规范 `· 语义N` 路径不写入 layout；初始与复用均稳定生成该后缀
    assert all("section_path" not in seg for seg in layout["segments"])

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
    assert invalid.value.reason == "semantic_layout_missing"


def test_semantic_layout_missing_decision_falls_back_general_with_reason():
    body = "语义决策已存在但布局快照缺失的正文内容足够长，用于验证回退 GENERAL。" * 6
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


def test_runtime_fallback_v2_keeps_llm_decision_and_appends_adjustment(monkeypatch):
    from backend.core.modules.knowledge.planner import project_decision

    cfg = {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 128}
    decision = {
        "source": "LLM", "fallback": False,
        "fallback_reason": None,
        "requested_config": dict(cfg),
        "applied_config": dict(cfg),
        "adjustments": [],
        "reason": "模型选择语义分段",
    }
    captured: dict = {}

    def fake_save_plan(doc_version_id, run_id, chunk_config, dec, **kw):
        captured.update(doc_version_id=doc_version_id, run_id=run_id,
                        chunk_config=chunk_config, decision=dec, kw=kw)

    monkeypatch.setattr(pipeline_mod, "_save_plan", fake_save_plan)
    updated, effective = pipeline_mod._apply_runtime_fallback(
        11, 22, cfg, decision, {
            "runtime_fallback_reason": "semantic_no_boundary",
            "runtime_fallback_from_mode": CHUNK_MODE_SEMANTIC,
        })
    assert updated is not None
    assert captured["decision"]["source"] == "LLM"
    assert captured["decision"]["fallback"] is False
    assert captured["decision"]["requested_config"] == cfg
    assert captured["decision"]["applied_config"]["mode"] == CHUNK_MODE_GENERAL
    assert captured["decision"]["adjustments"][-1] == {
        "type": "mode_runtime_fallback",
        "from_mode": CHUNK_MODE_SEMANTIC,
        "to_mode": CHUNK_MODE_GENERAL,
        "reason": "semantic_no_boundary",
    }
    assert captured["chunk_config"]["mode"] == CHUNK_MODE_GENERAL
    assert captured["kw"].get("stage") is None
    assert effective["mode"] == CHUNK_MODE_GENERAL

    projected = project_decision(updated)
    assert projected["source"] == "LLM"
    assert projected["fallback"] is False
    assert projected["requested_config"] == cfg
    assert projected["applied_config"]["mode"] == CHUNK_MODE_GENERAL
    assert projected["adjustments"][-1]["type"] == "mode_runtime_fallback"
