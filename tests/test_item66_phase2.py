"""Item 66 phase 2：清洗策略绑定流水线 + 分段模式扩展（无库门禁可执行）。"""

from __future__ import annotations

import pytest

import backend.core.engines.task.engine as task_engine_mod
from backend.core.modules.knowledge import service as service_mod
from backend.core.modules.knowledge.models import (
    DocumentVersion,
    KnowledgeCleanStrategy,
)
from backend.core.modules.knowledge.pipeline import (
    CHUNK_MODE_GENERAL,
    CHUNK_MODE_HEADING,
    CHUNK_MODE_QA,
    CHUNK_MODE_SEMANTIC,
    LLM_SPLIT_MARKER,
    Section,
    SemanticChunkFallback,
    _llm_split_section,
    chunk_sections_with_meta,
    clean_sections,
    parse_document,
    semantic_llm_chunk_fn,
)
from backend.core.modules.knowledge.planner import (
    DECISION_FIELDS,
    PlannerDecisionError,
    normalize_pipeline_clean_config,
    normalize_pipeline_policy,
    project_decision,
    validate_planner_decision,
)
from backend.core.modules.knowledge.service import KnowledgeService
from backend.shared.common.errors import ApiError
from tests.test_knowledge_pipeline_service import (
    _FakeResult,
    _FakeSession,
    _pipeline,
)


class _StrategySession(_FakeSession):
    @staticmethod
    def _pk_attr(obj):
        if isinstance(obj, KnowledgeCleanStrategy):
            return "clean_strategy_id", obj.clean_strategy_id
        return _FakeSession._pk_attr(obj)


def _strategy(sid: int = 12, *, status: str = "ACTIVE", name: str = "测试策略"):
    row = KnowledgeCleanStrategy(
        public_id=f"kcs_{sid:022d}"[:26], name=name, description="desc",
        steps_json=[{"type": "NORMALIZE"}, {"type": "HTML_MD"}],
        llm_failure_policy="FALLBACK", status=status, revision=2,
        created_by="seed", updated_by="seed",
    )
    row.clean_strategy_id = sid
    return row


def _clean_meta(session: _StrategySession, version_id: int) -> dict:
    version = session.objects[(DocumentVersion, version_id)]
    return dict(version.parse_meta_json or {})


# ── A. clean_config 绑定规范 ────────────────────────────────────────────────
def test_pipeline_clean_config_normalize_accepts_canonical():
    assert normalize_pipeline_clean_config(None) == {"strategy": "STANDARD"}
    assert normalize_pipeline_clean_config({"strategy": "none"}) == {
        "strategy": "NONE"}
    assert normalize_pipeline_clean_config({
        "strategy": "STRATEGY", "strategy_id": 12,
    }) == {"strategy": "STRATEGY", "strategy_id": 12}
    custom = normalize_pipeline_clean_config({
        "strategy": "CUSTOM",
        "custom_rules": [{"pattern": "x", "replacement": "y",
                          "is_regex": False}],
        "exclude_patterns": ["内部"],
    })
    assert custom["custom_rules"] == [
        {"pattern": "x", "replacement": "y", "is_regex": False}]
    assert custom["exclude_patterns"] == ["内部"]

    policy = normalize_pipeline_policy({"clean_config": {
        "strategy": "STRATEGY", "strategy_id": 12}})
    assert policy["clean_config"] == {"strategy": "STRATEGY",
                                      "strategy_id": 12}

    # 前端模板表单提交的完整 cleanConfig：校验后剥离快照字段，canonical 只留绑定
    frontend_payload = {
        "strategy": "STRATEGY", "strategyId": 12,
        "strategyName": "测试策略", "steps": [],
        "llmFailurePolicy": "FALLBACK", "customRules": [],
        "excludePatterns": [],
    }
    assert normalize_pipeline_clean_config(frontend_payload) == {
        "strategy": "STRATEGY", "strategy_id": 12}
    assert normalize_pipeline_clean_config({
        "strategy": "STANDARD", "customRules": [], "excludePatterns": [],
        "strategyId": None,
    }) == {"strategy": "STANDARD"}


@pytest.mark.parametrize("bad,field,reason", [
    ("STANDARD", "policy.clean_config", "must_be_object"),
    ({"strategy": "BOGUS"}, "policy.clean_config.strategy", "invalid_value"),
    ({"strategy": "STRATEGY"}, "policy.clean_config.strategy_id", "required"),
    ({"strategy": "STRATEGY", "strategy_id": 0},
     "policy.clean_config.strategy_id", "must_be_positive_integer"),
    ({"strategy": "STRATEGY", "strategy_id": 1,
      "custom_rules": [{"pattern": "x"}]},
     "policy.clean_config.custom_rules", "not_allowed_for_strategy"),
    ({"strategy": "STANDARD", "strategy_id": 1},
     "policy.clean_config.strategy_id", "not_allowed_for_strategy"),
    ({"strategy": "STANDARD", "exclude_patterns": ["x"]},
     "policy.clean_config.exclude_patterns", "not_allowed_for_strategy"),
    ({"strategy": "CUSTOM", "custom_rules": [{"pattern": ""}]},
     "policy.clean_config.custom_rules.0.pattern", "required"),
    ({"strategy": "CUSTOM", "custom_rules": [{"pattern": "x", "bad": 1}]},
     "policy.clean_config.custom_rules.0.bad", "unknown_field"),
    ({"strategy": "CUSTOM", "exclude_patterns": [""]},
     "policy.clean_config.exclude_patterns.0", "must_be_non_empty_string"),
    ({"bogus": 1}, "policy.clean_config.bogus", "unknown_field"),
])
def test_pipeline_clean_config_normalize_rejects(bad, field, reason):
    with pytest.raises(ApiError) as err:
        normalize_pipeline_clean_config(bad)
    assert err.value.code == "COMMON-0422"
    assert err.value.details["field"] == field
    assert err.value.details["reason"] == reason


def test_validate_planner_decision_accepts_new_modes_and_rejects_unknown():
    base = {
        "mode": CHUNK_MODE_HEADING, "separator_preset": "PARAGRAPH",
        "separator": "\n\n", "chunk_size": 256, "overlap": 32,
        "reason": "按标题分段", "confidence": 0.9,
    }
    for mode in (CHUNK_MODE_GENERAL, CHUNK_MODE_HEADING, CHUNK_MODE_SEMANTIC,
                 CHUNK_MODE_QA, "PARENT_CHILD"):
        out = validate_planner_decision({**base, "mode": mode})
        assert out["applied_config"]["mode"] == mode
    with pytest.raises(PlannerDecisionError) as err:
        validate_planner_decision({**base, "mode": "BOGUS"})
    assert err.value.reason == "invalid_value:mode"


# ── B. 分段模式与运行期回退 ────────────────────────────────────────────────
def _cfg(mode: str):
    return {
        "mode": mode, "separator_preset": "PARAGRAPH", "separator": "\n\n",
        "chunk_size": 64, "overlap": 0, "parent_size": 256,
    }


def test_heading_mode_chunks_by_headings_without_parent():
    sections = [
        Section(section_path="第一章 安装 / 安装步骤", text="安装步骤正文内容。",
                heading_level=1),
        Section(section_path="第二章 使用", text="使用说明正文内容。",
                heading_level=1),
    ]
    drafts, fallback = chunk_sections_with_meta(sections, _cfg(CHUNK_MODE_HEADING))
    assert fallback is None
    assert len(drafts) == 2
    assert all(d.parent is None for d in drafts)
    assert "第一章" in drafts[0].section_path
    assert "第二章" in drafts[1].section_path

    # 同顶层相邻小章节贪心合并至 chunk_size；不跨顶层合并
    merged_sections = [
        Section(section_path="A / a1", text="aa", heading_level=2),
        Section(section_path="A / a2", text="bb", heading_level=2),
        Section(section_path="B / b1", text="cc", heading_level=1),
    ]
    merged, fb = chunk_sections_with_meta(
        merged_sections, _cfg(CHUNK_MODE_HEADING))
    assert fb is None
    assert [d.content for d in merged] == ["aa\n\nbb", "cc"]
    assert all(d.parent is None for d in merged)

    # 单章节 > chunk_size 用 _split_text 切
    large = [Section(section_path="C / c1", text="x" * 130, heading_level=1)]
    large_drafts, fb2 = chunk_sections_with_meta(
        large, _cfg(CHUNK_MODE_HEADING))
    assert fb2 is None
    assert len(large_drafts) >= 2
    assert all(len(d.content) <= 64 for d in large_drafts)


def test_heading_mode_falls_back_when_no_or_too_few_headings():
    no_heading = [Section(section_path="page 1", text="普通正文，没有标题。")]
    drafts, fallback = chunk_sections_with_meta(
        no_heading, _cfg(CHUNK_MODE_HEADING))
    assert fallback["runtime_fallback"] is True
    assert fallback["runtime_fallback_from_mode"] == "HEADING"
    assert fallback["runtime_fallback_reason"] == "heading_structure_unavailable"
    assert fallback["applied_mode"] == "GENERAL"
    assert drafts and drafts[0].parent is None

    # 至少一个可用标题即生效（不依赖正文正则）
    one_heading = [Section(section_path="唯一标题", text="正文内容。",
                           heading_level=1)]
    one_drafts, fallback2 = chunk_sections_with_meta(
        one_heading, _cfg(CHUNK_MODE_HEADING))
    assert fallback2 is None and one_drafts

    # 解析器 heading_level：MD 标题有值、纯文本无值；clean 继承
    md_sections = parse_document("MD", b"# H1\nbody\n## H2\nmore")
    assert [s.heading_level for s in md_sections] == [1, 2]
    txt_sections = parse_document("MD", b"plain text without headings")
    assert txt_sections[0].heading_level is None
    cleaned = clean_sections(md_sections)
    assert [s.heading_level for s in cleaned] == [1, 2]

    # LLM_SPLIT 继承 heading_level
    step = {"type": "LLM_SPLIT", "target_chars": 10000, "system_prompt": "",
            "prompt_template": "", "route_key": None,
            "instruction": "split"}
    src = Section(section_path="H1", text="abcd", heading_level=1)
    # 不实际调用模型：直接验证长文本机械分支继承
    src_long = Section(section_path="H1", text="x" * 20001, heading_level=2)
    pieces = _llm_split_section(src_long, step)
    assert pieces and all(p.heading_level == 2 for p in pieces)
    assert src.heading_level == 1


def test_qa_mode_chunks_pairs_and_falls_back_without_qa():
    text = ("Q: 如何重置密码？\nA: 进入个人中心点击重置。\n"
            "Q2: 如何导出数据？\nA: 在数据页面点击导出按钮。")
    drafts, fallback = chunk_sections_with_meta(
        [Section(section_path="FAQ", text=text)], _cfg(CHUNK_MODE_QA))
    assert fallback is None
    assert len(drafts) == 2
    assert "问答1" in drafts[0].section_path
    assert drafts[0].content == "Q: 如何重置密码？\nA: 进入个人中心点击重置。"
    assert drafts[1].content == "Q: 如何导出数据？\nA: 在数据页面点击导出按钮。"

    _, fb = chunk_sections_with_meta(
        [Section(section_path="ROOT", text="这是一段没有问答标记的普通正文内容。")],
        _cfg(CHUNK_MODE_QA))
    assert fb["runtime_fallback_reason"] == "qa_structure_unavailable"
    assert fb["applied_mode"] == "GENERAL"

    # 混合文档：残留按 GENERAL 切且不丢；孤立 Q 不进配对
    mixed = ("前言残留内容。\n"
             "question 1: What is X?\nanswer 1: X is a value.\n"
             "Q: 孤立问题\n"
             "answer: 回答内容。\n"
             "FAQ 2: 第二个问题？\n答：第二个回答。\n"
             "结尾残留。")
    mixed_drafts, fb_mixed = chunk_sections_with_meta(
        [Section(section_path="FAQ", text=mixed)], _cfg(CHUNK_MODE_QA))
    assert fb_mixed is None
    contents = "\n".join(d.content for d in mixed_drafts)
    assert "前言残留内容。" in contents and "结尾残留。" in contents
    assert "Q: What is X?\nA: X is a value." in contents
    assert "Q: 第二个问题？\nA: 第二个回答。" in contents
    assert "Q: 孤立问题" in contents
    assert all(d.parent is None for d in mixed_drafts)

    # 跨 section 不配对 → 回退 GENERAL
    split_secs = [Section(section_path="S1", text="Q: 跨段问题？"),
                  Section(section_path="S2", text="A: 跨段回答。")]
    _, fb_split = chunk_sections_with_meta(
        split_secs, _cfg(CHUNK_MODE_QA))
    assert fb_split["runtime_fallback_reason"] == "qa_structure_unavailable"

    # 长答整对 > chunk_size 用 _split_text 切
    long_text = "Q: 长问题？\nA: " + "回答内容" * 30
    long_drafts, fb_long = chunk_sections_with_meta(
        [Section(section_path="FAQ", text=long_text)], _cfg(CHUNK_MODE_QA))
    assert fb_long is None and len(long_drafts) >= 2
    assert all(len(d.content) <= 64 for d in long_drafts)


def test_semantic_mode_pluggable_and_fallback():
    sections = [Section(
        section_path="ROOT",
        text=("语义分段测试正文内容足够长，用于验证可插拔语义函数成功返回。") * 8)]
    _, unavailable = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_SEMANTIC))
    assert unavailable["runtime_fallback_reason"] == "semantic_model_unavailable"

    def ok_fn(secs, cfg):
        return [s.text for s in secs]

    drafts, fb_none = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_SEMANTIC), semantic_fn=ok_fn)
    assert fb_none is None and len(drafts) >= 1
    assert all(d.parent is None for d in drafts)
    assert all("ROOT" in d.section_path for d in drafts)

    def bad_fn(secs, cfg):
        return ["完全不同的内容，长度足够长，但不是原文。"]

    _, mismatch = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_SEMANTIC), semantic_fn=bad_fn)
    assert mismatch["runtime_fallback_reason"] == "semantic_output_too_short"

    def boom(secs, cfg):
        raise RuntimeError("gateway down")

    _, failed = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_SEMANTIC), semantic_fn=boom)
    assert failed["runtime_fallback_reason"] == "semantic_model_error"

    def budget(secs, cfg):
        raise SemanticChunkFallback("semantic_budget_exceeded")

    _, exceeded = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_SEMANTIC), semantic_fn=budget)
    assert exceeded["runtime_fallback_reason"] == "semantic_budget_exceeded"

    def timeout(secs, cfg):
        raise TimeoutError("semantic_timeout")

    _, timed_out = chunk_sections_with_meta(
        sections, _cfg(CHUNK_MODE_SEMANTIC), semantic_fn=timeout)
    assert timed_out["runtime_fallback_reason"] == "semantic_timeout"


def test_semantic_llm_chunk_fn_uses_split_marker_and_guards(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    text_body = ("语义分段调用协议验证正文：保持原文内容不变，仅在主题切换处插入标记。") * 6
    section = Section(section_path="章节A", text=text_body)
    cfg = {**_cfg(CHUNK_MODE_SEMANTIC), "chunk_size": 32, "separator": "\n\n"}
    seen: list[list[dict[str, str]]] = []

    def fake_chat(self, messages, **kwargs):
        seen.append(messages)
        assert kwargs.get("route_key") == "semantic-route"
        assert kwargs.get("usage_ctx", {}).get("app_ref") == (
            "knowledge_chunk_semantic")
        mid = len(text_body) // 2
        return {
            "content": text_body[:mid] + "\n" + LLM_SPLIT_MARKER + "\n"
            + text_body[mid:],
            "finish_reason": "stop",
        }

    monkeypatch.setattr(ModelGateway, "chat", fake_chat)
    chunks = semantic_llm_chunk_fn(
        [section], cfg, route_key="semantic-route", doc_id=1,
        doc_version_id=2, run_id=3)
    assert len(chunks) == 2
    assert "".join("".join(c["content"].split()) for c in chunks) == (
        "".join(text_body.split()))
    assert all(len(c["content"]) <= 400 for c in chunks)
    assert "章节A" in chunks[0]["section_path"]
    assert seen and LLM_SPLIT_MARKER in seen[0][0]["content"]
    assert text_body in seen[0][1]["content"]

    # 无标记/单段 → 确定性回退信号（上层转 GENERAL）
    monkeypatch.setattr(ModelGateway, "chat", lambda self, messages, **kw: {
        "content": "完全改写后的内容，长度足够但原文不一致。", "finish_reason": "stop"})
    with pytest.raises(SemanticChunkFallback) as exc:
        semantic_llm_chunk_fn([section], cfg, route_key="semantic-route")
    assert exc.value.reason == "semantic_no_boundary"

    # 输入超预算：不调用模型，确定性回退
    called = {"n": 0}

    def should_not_call(self, messages, **kwargs):
        called["n"] += 1
        return {"content": text_body, "finish_reason": "stop"}

    monkeypatch.setattr(ModelGateway, "chat", should_not_call)
    with pytest.raises(SemanticChunkFallback) as exc_budget:
        semantic_llm_chunk_fn([section], cfg, max_total_chars=5)
    assert exc_budget.value.reason == "semantic_budget_exceeded"
    assert called["n"] == 0

    # 超时 → TimeoutError，经 chunk_sections_with_meta 记 semantic_timeout
    import time as _time

    def slow_chat(self, messages, **kwargs):
        _time.sleep(0.05)
        return {"content": text_body, "finish_reason": "stop"}

    monkeypatch.setattr(ModelGateway, "chat", slow_chat)
    with pytest.raises(TimeoutError):
        semantic_llm_chunk_fn([section], cfg, timeout_s=0.005)
    _, timed_out = chunk_sections_with_meta(
        [section], cfg,
        semantic_fn=lambda secs, c: semantic_llm_chunk_fn(
            secs, c, timeout_s=0.005))
    assert timed_out["runtime_fallback_reason"] == "semantic_timeout"
    assert timed_out["runtime_fallback_from_mode"] == "SEMANTIC"
    assert timed_out["applied_mode"] == "GENERAL"


def test_project_decision_exposes_runtime_fallback_whitelist():
    projected = project_decision({
        "source": "LLM", "fallback": True,
        "fallback_reason": "runtime_fallback:too_few_headings",
        "runtime_fallback": True,
        "runtime_fallback_reason": "too_few_headings",
        "runtime_fallback_from_mode": "HEADING",
        "requested_mode": "HEADING", "mode_fallback": True,
        "mode_fallback_reason": "too_few_headings",
        "applied_config": _cfg("GENERAL"), "raw_output": "SECRET",
    })
    assert set(projected) == set(DECISION_FIELDS)
    assert projected["runtime_fallback"] is True
    assert projected["runtime_fallback_reason"] == "too_few_headings"
    assert projected["runtime_fallback_from_mode"] == "HEADING"
    assert projected["requested_mode"] == "HEADING"
    assert projected["mode_fallback"] is True
    assert projected["mode_fallback_reason"] == "too_few_headings"
    assert projected["source"] == "FALLBACK"
    assert "raw_output" not in projected


# ── A. service：绑定校验 / 上传快照与回退 / 删除保护 ────────────────────────
def _service():
    return KnowledgeService()


def test_pipeline_create_update_clean_config_binding():
    svc = _service()
    strategy = _strategy(12)
    s = _StrategySession(objects=[strategy], execute_results=[
        _FakeResult(first=None),   # name unique
    ])
    created = svc.create_pipeline(
        s, name="绑定流水线", clean_config={
            "strategy": "STRATEGY", "strategy_id": 12},
        created_by="tester")
    assert created["clean_config"] == {"strategy": "STRATEGY",
                                       "strategy_id": 12}
    assert created["policy"]["clean_config"] == created["clean_config"]

    # 更新仅 clean_config（保留其余策略）
    updated = svc.update_pipeline(
        s, created["pipeline_id"], expected_revision=1,
        patch={"clean_config": {"strategy": "CUSTOM", "custom_rules": [
            {"pattern": "x", "replacement": "y"}]}},
        updated_by="tester")
    assert updated["clean_config"]["strategy"] == "CUSTOM"
    assert updated["revision"] == 2

    # 缺失 / 停用策略拒绝
    for bad, reason in (({"strategy": "STRATEGY", "strategy_id": 404},
                         "strategy_not_found"),
                        ({"strategy": "STRATEGY", "strategy_id": 13},
                         "strategy_disabled")):
        s2 = _StrategySession(objects=[_strategy(13, status="DISABLED")],
                              execute_results=[_FakeResult(first=None)])
        with pytest.raises(ApiError) as err:
            svc.create_pipeline(s2, name="坏绑定", clean_config=bad)
        assert err.value.code == "COMMON-0422"
        assert err.value.details["field"] == "policy.clean_config.strategy_id"
        assert err.value.details["reason"] == reason

    # 顶层 clean_config 与 policy.clean_config 冲突
    s3 = _StrategySession(objects=[strategy], execute_results=[
        _FakeResult(first=None)])
    with pytest.raises(ApiError) as err:
        svc.create_pipeline(
            s3, name="冲突", policy={"clean_config": {"strategy": "NONE"}},
            clean_config={"strategy": "STANDARD"})
    assert err.value.details["reason"] == "conflict_with_policy"


def test_pipeline_options_clean_strategies_includes_active_library(monkeypatch):
    svc = _service()
    active = _strategy(12, name="启用策略")
    session = _StrategySession(execute_results=[
        _FakeResult(rows=[active])])
    monkeypatch.setattr(
        service_mod.KnowledgeService, "_pipeline_model_routes",
        staticmethod(lambda s: []))
    opts = svc.pipeline_options(session)
    strategies = opts["clean_strategies"]["strategies"]
    assert len(strategies) == 1 and strategies[0]["id"] == 12
    assert strategies[0]["strategy_id"] == 12
    assert strategies[0]["name"] == "启用策略"
    assert strategies[0]["step_summary"]
    assert strategies[0]["revision"] == 2
    assert [o["value"] for o in opts["clean_strategy_options"]] == [
        "NONE", "BASIC", "STANDARD", "CUSTOM"]
    assert opts["default_clean_strategy"] == "STANDARD"
    assert opts["defaults"]["clean_strategy"] == "STANDARD"
    assert opts["defaults"]["clean_config"] == {"strategy": "STANDARD"}


def test_upload_pipeline_uses_strategy_snapshot_and_falls_back(
        monkeypatch):
    svc = _service()
    submissions: list[tuple[str, dict]] = []

    class _Engine:
        def __init__(self, session):
            self.session = session

        def submit(self, task_type, **kwargs):
            submissions.append((task_type, kwargs))
            return 777

    monkeypatch.setattr(task_engine_mod, "TaskEngine", _Engine)
    monkeypatch.setattr(service_mod, "_put_original",
                        lambda key, data, content_type: None)

    strategy = _strategy(12)
    pipeline = _pipeline(1, policy_json={
        "clean_config": {"strategy": "STRATEGY", "strategy_id": 12}})
    s = _StrategySession(objects=[pipeline, strategy])
    result = svc.upload_document(
        s, filename="a.md", data=b"# a\n\nbody", pipeline_id=1,
        created_by="tester")
    meta = _clean_meta(s, result["doc_version_id"])
    assert meta["clean_config"]["strategy"] == "STRATEGY"
    assert meta["clean_config"]["strategy_id"] == 12
    assert meta["clean_config"]["strategy_name"] == "测试策略"
    assert meta["clean_config"]["llm_failure_policy"] == "FALLBACK"
    assert [x["type"] for x in meta["clean_config"]["steps"]] == [
        "NORMALIZE", "HTML_MD"]
    assert set(meta["clean_config"]) == {
        "strategy", "strategy_id", "strategy_name", "steps",
        "llm_failure_policy"}
    assert "clean_config_binding" not in meta

    # 策略停用后上传：确定性回退 STANDARD 并在 parse_meta 记审计原因
    s2 = _StrategySession(objects=[
        pipeline, _strategy(12, status="DISABLED")])
    result2 = svc.upload_document(
        s2, filename="b.md", data=b"# b\n\nbody", pipeline_id=1,
        created_by="tester")
    meta2 = _clean_meta(s2, result2["doc_version_id"])
    assert meta2["clean_config"]["strategy"] == "STANDARD"
    binding = meta2["clean_config_binding"]
    assert binding["source"] == "PIPELINE"
    assert binding["pipeline_id"] == 1
    assert binding["requested_strategy"] == "STRATEGY"
    assert binding["strategy_id"] == 12
    assert binding["effective_strategy"] == "STANDARD"
    assert binding["fallback"] is True
    assert binding["reason"] == "strategy_disabled"
    assert binding["resolved_at"]
    assert "clean_config_fallback" not in meta2
    assert submissions

    # 引用策略缺失 → reason=strategy_missing
    pipeline_missing = _pipeline(1, policy_json={
        "clean_config": {"strategy": "STRATEGY", "strategy_id": 99}})
    s3 = _StrategySession(objects=[pipeline_missing])
    result3 = svc.upload_document(
        s3, filename="c.md", data=b"# c\n\nbody", pipeline_id=1,
        created_by="tester")
    meta3 = _clean_meta(s3, result3["doc_version_id"])
    assert meta3["clean_config"]["strategy"] == "STANDARD"
    assert meta3["clean_config_binding"]["reason"] == "strategy_missing"
    assert meta3["clean_config_binding"]["strategy_id"] == 99
    assert meta3["clean_config_binding"]["effective_strategy"] == "STANDARD"

    # policy 损坏 → reason=policy_invalid，直接回退 STANDARD
    pipeline_bad = _pipeline(1, policy_json={
        "clean_config": {"strategy": "BOGUS"}})
    s4 = _StrategySession(objects=[pipeline_bad])
    result4 = svc.upload_document(
        s4, filename="d.md", data=b"# d\n\nbody", pipeline_id=1,
        created_by="tester")
    meta4 = _clean_meta(s4, result4["doc_version_id"])
    assert meta4["clean_config"]["strategy"] == "STANDARD"
    bind4 = meta4["clean_config_binding"]
    assert bind4["reason"] == "policy_invalid"
    assert bind4["source"] == "PIPELINE"
    assert bind4["fallback"] is True
    assert bind4["effective_strategy"] == "STANDARD"


def test_delete_clean_strategy_rejects_pipeline_reference():
    svc = _service()
    strategy = _strategy(12)
    pipeline = _pipeline(1, policy_json={
        "clean_config": {"strategy": "STRATEGY", "strategy_id": 12}})
    s = _StrategySession(objects=[strategy], execute_results=[
        _FakeResult(rows=[
            (1, pipeline.name, pipeline.policy_json),
        ])])
    with pytest.raises(ApiError) as err:
        svc.delete_clean_strategy(s, 12, updated_by="tester")
    assert err.value.code == "COMMON-1409"
    assert err.value.details["resource"] == "clean_strategy"
    assert err.value.details["reason"] == "referenced_by_pipelines"
    assert err.value.details["pipeline_ids"] == [1]
    assert s.objects[(KnowledgeCleanStrategy, 12)] is strategy


def test_query_endpoints_expose_chunk_adjustment_and_clean_config_binding():
    from types import SimpleNamespace

    from backend.core.modules.knowledge.service import KnowledgeService

    adjustment = {
        "type": "mode_runtime_fallback",
        "from_mode": "HEADING",
        "to_mode": "GENERAL",
        "reason": "heading_structure_unavailable",
    }
    binding = {
        "source": "PIPELINE", "pipeline_id": 2,
        "requested_strategy": "STRATEGY", "strategy_id": 9,
        "effective_strategy": "STANDARD", "fallback": True,
        "reason": "strategy_disabled", "resolved_at": "2026-12-24T01:00:00",
    }

    class _QuerySession:
        def __init__(self, meta):
            self.version = SimpleNamespace(
                status="PUBLISHED", parse_meta_json=meta)
            self.objects = {7: self.version}

        def get(self, model, key, with_for_update=False):
            return self.objects.get(int(key))

        def execute(self, stmt, params=None):
            return SimpleNamespace(one=lambda: (0, 0, 0))

    svc = KnowledgeService()
    meta = {
        "chunk_config": {
            "mode": "GENERAL", "separator_preset": "PARAGRAPH",
            "separator": "\n\n", "chunk_size": 128, "overlap": 0,
            "parent_size": 512,
        },
        "chunk_adjustment": adjustment,
        "clean_config": {"strategy": "STANDARD"},
        "clean_config_binding": binding,
    }
    got_chunk = svc.get_chunk_config(_QuerySession(meta), 7)
    assert got_chunk["chunk_config"]["mode"] == "GENERAL"
    assert got_chunk["chunk_adjustment"] == adjustment
    got_clean = svc.get_clean_config(_QuerySession(meta), 7)
    assert got_clean["clean_config"]["strategy"] == "STANDARD"
    assert got_clean["clean_config_binding"] == binding

    # 无调整/无绑定（例如正常规划成功）不返回空字段
    plain = {
        "chunk_config": meta["chunk_config"],
        "clean_config": {"strategy": "STANDARD"},
    }
    got_plain_chunk = svc.get_chunk_config(_QuerySession(plain), 7)
    assert "chunk_adjustment" not in got_plain_chunk
    got_plain_clean = svc.get_clean_config(_QuerySession(plain), 7)
    assert "clean_config_binding" not in got_plain_clean


def test_semantic_initial_and_layout_replay_chunks_are_identical(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway
    from backend.core.modules.knowledge.pipeline import (
        LLM_SPLIT_MARKER,
        Section,
        _build_semantic_layout_from_raw,
        chunk_sections_with_meta,
        semantic_layout_chunk_fn,
        semantic_llm_chunk_fn,
    )

    body = "第一章语义分段内容说明。" * 10
    sections = [
        Section(section_path="A章", text=body, page_no=1),
        Section(section_path="B章", text=body, page_no=2),
    ]
    cfg = {"mode": "SEMANTIC", "separator_preset": "PARAGRAPH",
           "separator": "\n\n", "chunk_size": 32, "overlap": 0,
           "parent_size": 512}
    half = len(body) // 2
    reply = body[:half] + "\n" + LLM_SPLIT_MARKER + "\n" + body[half:]

    def fake_chat(self, messages, **kw):
        return {"content": reply, "finish_reason": "stop"}

    monkeypatch.setattr(ModelGateway, "chat", fake_chat)

    def llm_fn(secs, c):
        return semantic_llm_chunk_fn(secs, c)

    initial, fallback1 = chunk_sections_with_meta(
        sections, cfg, semantic_fn=llm_fn)
    assert fallback1 is None
    assert initial and all(
        " · 语义" in d.section_path for d in initial)

    raw = semantic_llm_chunk_fn(sections, cfg)
    layout = _build_semantic_layout_from_raw(sections, raw)
    assert layout is not None
    assert "text" not in layout and "content" not in layout
    assert all("section_path" not in seg for seg in layout["segments"])

    monkeypatch.setattr(
        ModelGateway, "chat",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("layout 复用不得调 LLM")))
    replayed, fallback2 = chunk_sections_with_meta(
        sections, cfg,
        semantic_fn=lambda secs, c: semantic_layout_chunk_fn(secs, layout))
    assert fallback2 is None
    def sig(ds):
        return [(d.content, d.section_path, d.page_no, d.parent is None)
                for d in ds]

    assert sig(replayed) == sig(initial)
    assert any(" · 片段" in d.section_path for d in initial)


def test_semantic_fallback_reasons_constant_has_eleven_contract_reasons():
    from backend.core.modules.knowledge.pipeline import (
        SEMANTIC_FALLBACK_REASONS,
    )

    expected = {
        "semantic_model_unavailable",
        "semantic_input_too_short",
        "semantic_input_too_long",
        "semantic_budget_exceeded",
        "semantic_timeout",
        "semantic_no_boundary",
        "semantic_output_too_short",
        "semantic_output_expanded",
        "semantic_invalid_output",
        "semantic_model_error",
        "semantic_layout_missing",
    }
    assert len(SEMANTIC_FALLBACK_REASONS) == 11
    assert set(SEMANTIC_FALLBACK_REASONS) == expected
    assert "semantic_layout_missing" in SEMANTIC_FALLBACK_REASONS
    assert "semantic_layout_invalid" not in SEMANTIC_FALLBACK_REASONS


def test_semantic_llm_api_error_mapping_model_1001_vs_1003(monkeypatch):
    from backend.core.engines.model_gateway.engine import ModelGateway

    body = "语义分段上游错误映射测试正文，保持内容完整并大于门槛。" * 8
    sections = [Section(section_path="章节A", text=body)]
    cfg = {"mode": "SEMANTIC", "separator_preset": "PARAGRAPH",
           "separator": "\n\n", "chunk_size": 64, "overlap": 0,
           "parent_size": 512}

    def _raise(exc):
        return lambda self, messages, **kw: (_ for _ in ()).throw(exc)

    # MODEL-1001 = 上游不可用/HTTP 非 2xx/连接失败 → semantic_model_error
    monkeypatch.setattr(
        ModelGateway, "chat",
        _raise(ApiError("MODEL-1001", message="HTTP 500")))
    with pytest.raises(SemanticChunkFallback) as err_1001:
        semantic_llm_chunk_fn(sections, cfg)
    assert err_1001.value.reason == "semantic_model_error"

    # 非 ApiError 的 HTTP500 也不得泛化为 unavailable
    monkeypatch.setattr(
        ModelGateway, "chat",
        _raise(RuntimeError("HTTP 500 Internal Server Error")))
    with pytest.raises(SemanticChunkFallback) as err_http500:
        semantic_llm_chunk_fn(sections, cfg)
    assert err_http500.value.reason == "semantic_model_error"

    # 仅路由/端点未配置 MODEL-1003 → semantic_model_unavailable
    monkeypatch.setattr(
        ModelGateway, "chat",
        _raise(ApiError("MODEL-1003")))
    with pytest.raises(SemanticChunkFallback) as err_1003:
        semantic_llm_chunk_fn(sections, cfg)
    assert err_1003.value.reason == "semantic_model_unavailable"

    # 经 chunk_sections_with_meta 运行期回退原因一致
    drafts, fallback = chunk_sections_with_meta(
        sections, cfg,
        semantic_fn=lambda secs, c: semantic_llm_chunk_fn(secs, c))
    assert fallback is not None
    assert fallback["runtime_fallback_reason"] == "semantic_model_unavailable"
    assert fallback["applied_mode"] == "GENERAL"
    assert drafts


def test_normalize_clean_config_strategy_exact_five_keys():
    from backend.core.modules.knowledge.pipeline import normalize_clean_config

    snapshot = normalize_clean_config({
        "strategy": "STRATEGY", "strategy_id": 12,
        "strategy_name": "测试策略",
        "steps": [{"type": "NORMALIZE"}],
        "llm_failure_policy": "FALLBACK",
        # 即使输入夹带内置策略字段，STRATEGY 快照也不得输出
        "custom_rules": [{"pattern": "x"}],
        "exclude_patterns": ["内部"],
    })
    assert set(snapshot) == {
        "strategy", "strategy_id", "strategy_name", "steps",
        "llm_failure_policy"}
    assert "custom_rules" not in snapshot
    assert "exclude_patterns" not in snapshot

    for strategy in ("NONE", "BASIC", "STANDARD", "CUSTOM"):
        builtin = normalize_clean_config({
            "strategy": strategy,
            "custom_rules": [{"pattern": "x"}],
            "exclude_patterns": ["内部"],
        })
        assert set(builtin) == {
            "strategy", "custom_rules", "exclude_patterns"}
        assert builtin["strategy"] == strategy

    # 非法 strategy 回退 STANDARD，仍只含内置三键
    fallback = normalize_clean_config({"strategy": "BOGUS"})
    assert fallback["strategy"] == "STANDARD"
    assert set(fallback) == {
        "strategy", "custom_rules", "exclude_patterns"}


def test_resolve_clean_config_upload_snapshot_exact_five_keys():
    svc = _service()
    strategy = _strategy(12)
    s = _StrategySession(objects=[strategy])
    snapshot = svc.resolve_clean_config(
        s, {"strategy": "STRATEGY", "strategy_id": 12})
    assert set(snapshot) == {
        "strategy", "strategy_id", "strategy_name", "steps",
        "llm_failure_policy"}
    assert snapshot["strategy"] == "STRATEGY"
    assert snapshot["strategy_id"] == 12
    assert snapshot["strategy_name"] == "测试策略"
    assert snapshot["llm_failure_policy"] == "FALLBACK"
    assert "custom_rules" not in snapshot
    assert "exclude_patterns" not in snapshot
    builtin = svc.resolve_clean_config(s, {"strategy": "STANDARD"})
    assert set(builtin) == {
        "strategy", "custom_rules", "exclude_patterns"}
