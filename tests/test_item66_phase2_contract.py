"""Item 66 二期 v3 冻结契约门禁（独立契约测试，不依赖真实库/E2E）。

按负责人冻结口径覆盖：默认模板开箱 5 模式且回退默认不变；HEADING/QA 确定性
规则；SEMANTIC 预算/超时/输出比例/错误回退码/layout 幂等；运行时回退与整包
回退区分；清洗绑定/快照/0422/1409/禁用回退；严格 7 字段与 allowed_modes。
"""

from __future__ import annotations

import pytest

from backend.core.modules.knowledge import pipeline as pipeline_mod
from backend.core.modules.knowledge.pipeline import (
    CHUNK_MODE_GENERAL,
    CHUNK_MODE_HEADING,
    CHUNK_MODE_QA,
    CHUNK_MODE_SEMANTIC,
    LLM_SPLIT_MARKER,
    SEMANTIC_CALL_TIMEOUT_S,
    SEMANTIC_MAX_CALLS,
    SEMANTIC_MAX_TOTAL_CHARS,
    SEMANTIC_TOTAL_TIMEOUT_S,
    Section,
    SemanticChunkFallback,
    chunk_sections_with_meta,
    semantic_llm_chunk_fn,
    semantic_layout_chunk_fn,
)
from backend.core.modules.knowledge.planner import (
    DEFAULT_PIPELINE_POLICY,
    DEFAULT_PIPELINE_PUBLIC_ID,
    PIPELINE_POLICY_SCHEMA_VERSION,
    PlannerDecisionError,
    effective_pipeline_policy,
    fallback_chunk_config,
    normalize_pipeline_clean_config,
    normalize_pipeline_policy,
    project_decision,
    validate_planner_decision,
)
from backend.core.modules.knowledge.service import KnowledgeService
from backend.shared.common.errors import ApiError

_ALL_FIVE = ["GENERAL", "PARENT_CHILD", "HEADING", "QA", "SEMANTIC"]


def _cfg(mode: str, **overrides) -> dict:
    base = {
        "mode": mode, "separator_preset": "PARAGRAPH", "separator": "\n\n",
        "chunk_size": 128, "overlap": 0, "parent_size": 512,
    }
    base.update(overrides)
    return base


def _section(path: str, text: str, **kwargs) -> Section:
    """HEADING 契约按解析元数据 heading_level 判定；支持旧构造兼容诊断。"""
    return Section(section_path=path, text=text, **kwargs)


def _decision(mode: str = "HEADING") -> dict:
    return {
        "mode": mode, "separator_preset": "PARAGRAPH", "separator": "\n\n",
        "chunk_size": 128, "overlap": 0, "reason": "test", "confidence": 0.9,
    }


# ── 一、默认模板开箱 5 模式 / 兼容旧模板 / 回退默认不变 ─────────────────────
def test_default_policy_allows_five_modes_and_fallback_defaults_unchanged():
    assert set(DEFAULT_PIPELINE_POLICY["allowed_modes"]) == set(_ALL_FIVE)
    assert DEFAULT_PIPELINE_POLICY["policy_schema_version"] == (
        PIPELINE_POLICY_SCHEMA_VERSION)
    normalized = normalize_pipeline_policy({})
    assert set(normalized["allowed_modes"]) == set(_ALL_FIVE)
    assert normalized["policy_schema_version"] == 2
    assert normalized["defaults"] == {
        "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
        "separator": "\n\n", "chunk_size": 128, "overlap": 0,
        "parent_size": 512,
    }
    assert fallback_chunk_config(normalized)["mode"] == "PARENT_CHILD"
    assert fallback_chunk_config(normalized)["chunk_size"] == 128


def test_legacy_default_seed_expands_five_but_custom_stays_explicit():
    legacy_policy = {
        "allowed_modes": ["GENERAL", "PARENT_CHILD"],
        "defaults": {
            "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
            "separator": "\n\n", "chunk_size": 128, "overlap": 0,
            "parent_size": 512,
        },
    }
    seed = {"public_id": DEFAULT_PIPELINE_PUBLIC_ID, "is_default": True,
            "policy_json": legacy_policy}
    effective = effective_pipeline_policy(seed)
    assert set(effective["allowed_modes"]) == set(_ALL_FIVE)
    assert effective["defaults"] == legacy_policy["defaults"]
    assert effective["policy_schema_version"] == 2

    custom = {"public_id": "kp_custom_legacy", "is_default": False,
              "policy_json": legacy_policy}
    assert effective_pipeline_policy(custom)["allowed_modes"] == [
        "GENERAL", "PARENT_CHILD"]
    edited = {
        "public_id": DEFAULT_PIPELINE_PUBLIC_ID, "is_default": True,
        "policy_json": {**legacy_policy, "policy_schema_version": 2,
                        "clean_config": {"strategy": "STANDARD"}},
    }
    assert effective_pipeline_policy(edited)["allowed_modes"] == [
        "GENERAL", "PARENT_CHILD"]


def test_strict_seven_fields_and_allowed_modes_whole_package_fallback():
    assert set(_decision()) == {
        "mode", "separator_preset", "separator", "chunk_size", "overlap",
        "reason", "confidence",
    }
    base = _decision("QA")
    policy = normalize_pipeline_policy(
        {"allowed_modes": ["GENERAL", "PARENT_CHILD"]})
    with pytest.raises(PlannerDecisionError) as not_allowed:
        validate_planner_decision(base, policy=policy)
    assert "mode_not_allowed" in not_allowed.value.reason
    with pytest.raises(PlannerDecisionError):
        validate_planner_decision({**base, "mode": "SEMANTIC", "parent_size": 512})
    with pytest.raises(PlannerDecisionError):
        validate_planner_decision({**base, "clean_config": {"strategy": "STANDARD"}})
    # 整包回退展示：source=FALLBACK，不保留被拒配置；generic fallback 配置仍模板默认。
    projected = project_decision({
        "source": "FALLBACK", "fallback": True,
        "fallback_reason": "mode_not_allowed",
        "applied_config": fallback_chunk_config(policy),
        "requested_config": None, "raw_output": "SECRET",
    })
    assert projected["source"] == "FALLBACK"
    assert projected["fallback"] is True
    assert projected["requested_config"] is None
    assert "SECRET" not in repr(projected)


# ── 二、HEADING：单标题有效/同顶层合并/超长切/无 parent/回退码 ─────────────
def test_heading_single_heading_valid_and_no_parent():
    sections = [_section("第一章 安装", "安装步骤正文内容。", heading_level=1)]
    drafts, fallback = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_HEADING, chunk_size=128))
    assert fallback is None, "单标题文档必须按 HEADING 生效，不得误回退"
    assert len(drafts) == 1
    assert drafts[0].parent is None
    assert drafts[0].section_path.startswith("第一章 安装")


def test_heading_merges_small_same_top_chapters_and_splits_long():
    sections = [
        _section("A / A1", "甲" * 20, heading_level=2),
        _section("A / A2", "乙" * 20, heading_level=2),
        _section("B / B1", "丙" * 400, heading_level=2),
        _section("C / C1", "丁" * 20, heading_level=2),
    ]
    drafts, fallback = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_HEADING, chunk_size=64, parent_size=512))
    assert fallback is None
    assert all(d.parent is None for d in drafts)
    # 同顶层 A 的小章节合并为一个块（不跨 B/C）
    top_a = [d for d in drafts if d.section_path.startswith("A")]
    assert len(top_a) == 1
    assert "甲" in top_a[0].content and "乙" in top_a[0].content
    # B 超长切分但保持 B 顶层内、且每块不超过 chunk_size
    top_b = [d for d in drafts if d.section_path.startswith("B")]
    assert len(top_b) >= 2
    assert all(d.token_count <= 64 for d in top_b)
    assert not any("丙" in d.content and "丁" in d.content for d in drafts)


def test_heading_no_structure_falls_back_general_with_contract_reason():
    sections = [_section("ROOT", "普通正文，没有标题。", heading_level=None),
                _section("page 1", "PDF 页文本。", heading_level=None)]
    drafts, fallback = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_HEADING))
    assert fallback is not None
    assert fallback["runtime_fallback_from_mode"] == CHUNK_MODE_HEADING
    assert fallback["runtime_fallback_reason"] == "heading_structure_unavailable"
    assert fallback["applied_mode"] == CHUNK_MODE_GENERAL
    assert drafts and all(d.parent is None for d in drafts)


# ── 三、QA：四种格式/规范化/长答切/残留不丢/回退码 ────────────────────────
@pytest.mark.parametrize("text,expected_q", [
    ("Q: 怎么重置密码？\nA: 在个人中心点击重置。", "怎么重置密码"),
    ("问：如何导出数据？\n答：在数据页面点击导出。", "如何导出数据"),
    ("问题1: 如何备份？\n答案1: 在设置页执行备份。", "如何备份"),
    ("FAQ 1: 支持哪些格式？\nAnswer: 支持 PDF 与 Word。", "支持哪些格式"),
])
def test_qa_four_formats_normalized_pairs(text, expected_q):
    drafts, fallback = chunk_sections_with_meta(
        [_section("FAQ", text)], _cfg(CHUNK_MODE_QA, chunk_size=128))
    assert fallback is None
    assert len(drafts) == 1
    assert drafts[0].parent is None
    assert drafts[0].content.startswith("Q: ")
    assert expected_q in drafts[0].content
    assert "\nA: " in drafts[0].content


def test_qa_long_answer_split_and_residual_preserved():
    long_answer = "答：" + "处理步骤" * 120 + "结束。"
    mixed = "前言说明，不属于问答对，必须保留。\n" + \
        "Q: 如何排查？\n" + long_answer + \
        "\nQ: 第二个问题？\nA: 第二个回答。"
    drafts, fallback = chunk_sections_with_meta(
        [_section("FAQ", mixed)],
        _cfg(CHUNK_MODE_QA, chunk_size=64, overlap=0))
    assert fallback is None
    assert all(d.parent is None for d in drafts)
    assert all(d.token_count <= 64 for d in drafts)
    assert any("前言说明" in d.content for d in drafts), "非问答残留不得丢失"
    assert any("第二个问题" in d.content and "第二个回答" in d.content
               for d in drafts)


def test_qa_no_complete_pair_or_isolated_question_falls_back():
    for text in ("这是普通正文，没有问答标记。",
                 "Q: 孤立问题没有答案\n普通描述文字继续。\n没有 A 行。"):
        drafts, fallback = chunk_sections_with_meta(
            [_section("ROOT", text)], _cfg(CHUNK_MODE_QA))
        assert fallback is not None
        assert fallback["runtime_fallback_from_mode"] == CHUNK_MODE_QA
        assert fallback["runtime_fallback_reason"] == "qa_structure_unavailable"
        assert fallback["applied_mode"] == CHUNK_MODE_GENERAL
        assert drafts and all(d.parent is None for d in drafts)


# ── 四、SEMANTIC：预算/超时/输出比例/原因码/整篇回退/layout 幂等 ────────────
def test_semantic_frozen_constants():
    assert SEMANTIC_MAX_CALLS == 20
    assert SEMANTIC_MAX_TOTAL_CHARS == 60000
    assert SEMANTIC_CALL_TIMEOUT_S == 30.0
    assert SEMANTIC_TOTAL_TIMEOUT_S == 90.0
    assert pipeline_mod._LLM_SPLIT_MAX_CHARS == 12000
    assert pipeline_mod._LLM_SPLIT_KEEP_RATIO == 0.4


def test_semantic_output_reason_codes(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    body = "语义分段预算协议测试正文，" + "内容" * 120 + "。"
    section = _section("章节A", body)
    cfg = _cfg(CHUNK_MODE_SEMANTIC, chunk_size=64)
    replies = {}
    monkeypatch.setattr(ModelGateway, "chat",
                        lambda self, messages, **kw: replies["value"])

    replies["value"] = {"content": body, "finish_reason": "stop"}
    with pytest.raises(SemanticChunkFallback) as no_marker:
        semantic_llm_chunk_fn([section], cfg)
    assert no_marker.value.reason == "semantic_no_boundary"

    half = len(body) // 2
    replies["value"] = {
        "content": body[:half] + "\n" + LLM_SPLIT_MARKER + "\n" + body[half:],
        "finish_reason": "stop"}
    chunks = semantic_llm_chunk_fn([section], cfg)
    assert chunks and "".join(c["content"] for c in chunks).replace(
        "\n", "") == body.replace("\n", "")

    short = body[: max(1, int(len(body) * 0.2))]
    replies["value"] = {"content": short[:half] + "\n" + LLM_SPLIT_MARKER
                        + "\n" + short[half:], "finish_reason": "stop"}
    with pytest.raises(SemanticChunkFallback) as too_short:
        semantic_llm_chunk_fn([section], cfg)
    assert too_short.value.reason == "semantic_output_too_short"

    expanded = body + "额外内容" * 100
    replies["value"] = {"content": expanded[:half] + "\n" + LLM_SPLIT_MARKER
                        + "\n" + expanded[half:], "finish_reason": "stop"}
    with pytest.raises(SemanticChunkFallback) as too_long:
        semantic_llm_chunk_fn([section], cfg)
    assert too_long.value.reason == "semantic_output_expanded"


def test_semantic_input_budget_and_model_unavailable_reasons(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    called = {"n": 0}

    def fake_chat(self, messages, **kw):
        called["n"] += 1
        raise AssertionError("预算/长度前置失败不得调用模型")

    monkeypatch.setattr(ModelGateway, "chat", fake_chat)
    cfg = _cfg(CHUNK_MODE_SEMANTIC, chunk_size=64)
    with pytest.raises(SemanticChunkFallback) as too_short:
        semantic_llm_chunk_fn([_section("ROOT", "短文本")], cfg)
    assert too_short.value.reason == "semantic_input_too_short"
    with pytest.raises(SemanticChunkFallback) as too_long:
        semantic_llm_chunk_fn([_section("ROOT", "字" * 12001)], cfg)
    assert too_long.value.reason == "semantic_input_too_long"
    assert called["n"] == 0

    # 两章需调用但 max_calls=1：调用前预计算，零调用直接回退预算
    sections = [_section("A", "甲" * 300), _section("B", "乙" * 300)]
    with pytest.raises(SemanticChunkFallback) as budget:
        semantic_llm_chunk_fn(sections, cfg, max_calls=1)
    assert budget.value.reason == "semantic_budget_exceeded"
    assert called["n"] == 0

    # 模型未配置 MODEL-1003 → 整篇 GENERAL + semantic_model_unavailable
    def unavailable(self, messages, **kw):
        raise ApiError("MODEL-1003")

    monkeypatch.setattr(ModelGateway, "chat", unavailable)
    drafts, fallback = chunk_sections_with_meta(
        [_section("A", "甲" * 300)], cfg,
        semantic_fn=lambda secs, c: semantic_llm_chunk_fn(secs, c))
    assert fallback is not None
    assert fallback["runtime_fallback_reason"] == "semantic_model_unavailable"
    assert fallback["applied_mode"] == CHUNK_MODE_GENERAL
    assert drafts and all(d.parent is None for d in drafts)


def test_semantic_timeout_falls_back_general(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway
    import time as _time

    def slow_chat(self, messages, **kw):
        _time.sleep(0.05)
        return {"content": "x", "finish_reason": "stop"}

    monkeypatch.setattr(ModelGateway, "chat", slow_chat)
    body = "甲" * 300
    _, fallback = chunk_sections_with_meta(
        [_section("A", body)], _cfg(CHUNK_MODE_SEMANTIC, chunk_size=64),
        semantic_fn=lambda secs, c: semantic_llm_chunk_fn(
            secs, c, timeout_s=0.005))
    assert fallback is not None
    assert fallback["runtime_fallback_reason"] == "semantic_timeout"
    assert fallback["applied_mode"] == CHUNK_MODE_GENERAL


def test_semantic_layout_reuse_without_llm_and_missing_fallback(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    s1 = _section("第1章", "第一段语义内容。\n第二段语义内容延续。", page_no=1)
    raw = [
        {"content": "第一段语义内容。", "section_path": "第1章 · 片段1", "page_no": 1},
        {"content": "第二段语义内容延续。", "section_path": "第1章 · 片段2", "page_no": 1},
    ]
    layout = pipeline_mod._build_semantic_layout_from_raw([s1], raw)
    assert layout is not None
    assert "text" not in layout and "content" not in layout
    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("layout 复用不得调 LLM")))
    replayed = semantic_layout_chunk_fn([s1], layout)
    assert [c["content"] for c in replayed] == [
        c["content"] for c in raw]
    assert [c["section_path"] for c in replayed] == [
        c["section_path"] for c in raw]

    # layout 缺失：确定性回退 GENERAL 并记录 semantic_layout_missing
    long_section = _section("第1章", "第一段语义内容。" * 40 + "\n结束。", page_no=1)
    drafts, fallback = chunk_sections_with_meta(
        [long_section], _cfg(CHUNK_MODE_SEMANTIC, chunk_size=64),
        semantic_fn=lambda secs, c: (_ for _ in ()).throw(
            SemanticChunkFallback("semantic_layout_missing")))
    assert fallback is not None
    assert fallback["runtime_fallback_reason"] == "semantic_layout_missing"
    assert fallback["applied_mode"] == CHUNK_MODE_GENERAL
    assert drafts


# ── 五、运行时回退留痕 vs 整包回退 ────────────────────────────────────────
def test_runtime_fallback_keeps_llm_source_and_adds_mode_runtime_adjustment(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(
        pipeline_mod, "_save_plan",
        lambda doc_version_id, run_id, cfg, decision, stage=None: captured.update(
            config=cfg, decision=decision, doc_version_id=doc_version_id,
            run_id=run_id, stage=stage))
    original_cfg = _cfg(CHUNK_MODE_HEADING)
    decision = {
        "source": "LLM", "fallback": False,
        "requested_config": _decision("HEADING"),
        "applied_config": original_cfg,
        "adjustments": [],
    }
    fallback_meta = {
        "runtime_fallback": True,
        "runtime_fallback_reason": "heading_structure_unavailable",
        "runtime_fallback_from_mode": "HEADING",
        "applied_mode": "GENERAL",
    }
    updated, cfg = pipeline_mod._apply_runtime_fallback(
        10, 20, original_cfg, decision, fallback_meta)
    assert cfg["mode"] == CHUNK_MODE_GENERAL
    assert updated["source"] == "LLM"
    assert updated["fallback"] is False
    assert updated["applied_config"]["mode"] == CHUNK_MODE_GENERAL
    assert updated["requested_config"] == _decision("HEADING")
    assert any(
        isinstance(a, dict)
        and a.get("type") == "mode_runtime_fallback"
        and a.get("from_mode") == "HEADING"
        and a.get("to_mode") == CHUNK_MODE_GENERAL
        and a.get("reason") == "heading_structure_unavailable"
        for a in (updated.get("adjustments") or [])
    ), "运行时回退必须写入 adjustments mode_runtime_fallback"
    projected = project_decision(updated)
    assert projected["source"] == "LLM"
    assert projected["fallback"] is False
    assert projected["adjustments"]


# ── 六、清洗策略绑定/严格 0422/1409/禁用回退 STANDARD ─────────────────────
@pytest.mark.parametrize("bad,reason", [
    ("STANDARD", "must_be_object"),
    ({"strategy": "BOGUS"}, "invalid_value"),
    ({"strategy": "STRATEGY"}, "required"),
    ({"strategy": "STRATEGY", "strategy_id": 0}, "must_be_positive_integer"),
    ({"strategy": "STANDARD", "strategy_id": 1}, "not_allowed_for_strategy"),
    ({"unknown_field": 1}, "unknown_field"),
])
def test_clean_binding_strict_0422(bad, reason):
    with pytest.raises(ApiError) as err:
        normalize_pipeline_clean_config(bad)
    assert err.value.code == "COMMON-0422"
    assert err.value.details["reason"] == reason
    assert "clean_config" in err.value.details["field"]


def test_clean_binding_canonical_and_policy_default_standard():
    assert normalize_pipeline_clean_config(None) == {"strategy": "STANDARD"}
    assert normalize_pipeline_clean_config({"strategy": "STRATEGY",
                                            "strategy_id": 7}) == {
        "strategy": "STRATEGY", "strategy_id": 7}
    policy = normalize_pipeline_policy({"clean_config": {
        "strategy": "STRATEGY", "strategy_id": 7}})
    assert policy["clean_config"] == {"strategy": "STRATEGY", "strategy_id": 7}
    assert normalize_pipeline_policy({})["clean_config"] == {
        "strategy": "STANDARD"}


def test_clean_binding_resolution_disabled_falls_back_standard_with_reason(monkeypatch):
    def missing(self, session, cfg):
        raise ApiError("COMMON-0404", details={"resource": "clean_strategy"})

    monkeypatch.setattr(KnowledgeService, "resolve_clean_config", missing)
    cfg, fallback = KnowledgeService._resolve_pipeline_clean_config(
        None, {"strategy": "STRATEGY", "strategy_id": 7})
    assert cfg["strategy"] == "STANDARD"
    assert fallback is not None
    assert fallback.get("fallback") is True or fallback.get("runtime_fallback") is True
    assert fallback.get("effective_strategy", "STANDARD") == "STANDARD"
    assert fallback.get("reason", fallback.get("runtime_fallback_reason")) in {
        "strategy_missing", "strategy_disabled"}


def test_delete_referenced_clean_strategy_returns_1409(monkeypatch):
    from tests.test_knowledge_pipeline_service import _FakeResult
    from tests.test_item66_phase2 import _StrategySession, _strategy

    session = _StrategySession(objects=[_strategy(7)])
    session.execute_results = [_FakeResult(rows=[
        (1, "默认模板", {"clean_config": {
            "strategy": "STRATEGY", "strategy_id": 7}}),
    ])]
    monkeypatch.setattr("backend.core.modules.knowledge.service.record",
                        lambda *a, **kw: None)
    with pytest.raises(ApiError) as err:
        KnowledgeService().delete_clean_strategy(session, 7)
    assert err.value.code == "COMMON-1409"
    assert err.value.details["reason"] == "referenced_by_pipelines"
    assert err.value.details["pipeline_ids"] == [1]

    # 无引用时允许删除
    session_no_ref = _StrategySession(objects=[_strategy(8)])
    session_no_ref.execute_results = [_FakeResult(rows=[])]
    result = KnowledgeService().delete_clean_strategy(session_no_ref, 8)
    assert result == {"clean_strategy_id": 8, "deleted": True}
