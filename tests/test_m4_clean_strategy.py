"""知识加工（清洗策略）单元 + 集成测试（金仓实库；前缀 TESTSCC / pytest-clean）。

覆盖：
- 步骤类型选项为中文，OCR 步骤已接入且可配置；
- normalize_clean_steps 的类型/正则/长度/步数校验与参数收敛；
- 策略 CRUD、重名 409、revision CAS 冲突、停用后不可被上传引用；
- 上传按 strategy_id 快照步骤到 document_version.parse_meta_json；
- 删除策略后已上传版本仍保留快照，可复现；
- 版本级清洗配置：仅未发布状态可改，改后清空 chunk 并重新入队；
- 试运行预览不落库，返回逐步字符变化。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.core.modules.knowledge.pipeline import (
    CLEAN_STEP_EXCLUDE_LINES,
    CLEAN_STEP_HTML_MD,
    CLEAN_STEP_LLM_CLEAN,
    CLEAN_STEP_LLM_SPLIT,
    CLEAN_STEP_NORMALIZE,
    CLEAN_STEP_OCR,
    CLEAN_STEP_REGEX_REPLACE,
    CLEAN_STEP_SPLIT_SEPARATOR,
    CLEAN_STRATEGY_STRATEGY,
    clean_step_options,
    normalize_clean_config,
    normalize_clean_steps,
    preview_clean_text,
)
from backend.shared.common.errors import ApiError

RULES = [
    {"type": CLEAN_STEP_NORMALIZE},
    {"type": CLEAN_STEP_EXCLUDE_LINES, "patterns": [r"^内部资料.*$"]},
    {"type": CLEAN_STEP_REGEX_REPLACE, "pattern": "水印[0-9]+", "replacement": ""},
]


def _cleanup(session) -> None:
    for stmt in (
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk "
        "WHERE document_version_id IN (SELECT doc_version_id FROM document_version "
        "WHERE created_by = 'pytest-clean'))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id "
        "FROM document_version WHERE created_by = 'pytest-clean')",
        "DELETE FROM knowledge_set_member WHERE document_version_id IN "
        "(SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-clean')",
        "DELETE FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id "
        "FROM document_version WHERE created_by = 'pytest-clean')",
        "DELETE FROM document_version WHERE created_by = 'pytest-clean'",
        "DELETE FROM knowledge_document WHERE created_by = 'pytest-clean'",
        "DELETE FROM knowledge_clean_strategy WHERE name LIKE 'TESTSCC%' "
        "OR created_by = 'pytest-clean'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-clean'",
    ):
        session.execute(text(stmt))
    session.commit()


# ---------------------------------------------------------------- 单元：选项与校验

def test_step_options_are_chinese_and_ocr_enabled() -> None:
    opts = {o["type"]: o for o in clean_step_options()}
    assert set(opts) == {
        CLEAN_STEP_NORMALIZE, CLEAN_STEP_HTML_MD, CLEAN_STEP_EXCLUDE_LINES,
        CLEAN_STEP_REGEX_REPLACE, CLEAN_STEP_SPLIT_SEPARATOR,
        CLEAN_STEP_LLM_CLEAN, CLEAN_STEP_LLM_SPLIT, CLEAN_STEP_OCR,
    }
    assert opts[CLEAN_STEP_SPLIT_SEPARATOR]["label"] == "按分隔符分段"
    assert opts[CLEAN_STEP_LLM_SPLIT]["label"] == "大模型语义分段"
    assert opts[CLEAN_STEP_OCR]["label"] == "OCR 识别"
    assert opts[CLEAN_STEP_OCR]["disabled"] is False
    assert {x["value"] for x in opts[CLEAN_STEP_OCR]["ocr_langs"]} >= {"ch", "en"}
    assert {x["value"] for x in opts[CLEAN_STEP_OCR]["ocr_modes"]} == {"AUTO", "FORCE"}
    assert {x["value"] for x in opts[CLEAN_STEP_OCR]["ocr_backends"]} >= {
        "AUTO", "MINERU", "PADDLE", "GENERIC"}
    assert all(o["label"] != o["type"] for o in opts.values())


def test_ocr_step_normalized_with_defaults() -> None:
    steps = normalize_clean_steps([
        {"type": CLEAN_STEP_OCR},
        {"type": CLEAN_STEP_OCR, "lang": "en", "mode": "force",
         "backend": "paddle", "min_chars": 99999, "route_key": " OCR "},
    ])
    assert steps[0] == {"type": CLEAN_STEP_OCR, "route_key": None, "lang": "ch",
                        "mode": "AUTO", "backend": "AUTO", "min_chars": 20}
    assert steps[1]["mode"] == "FORCE"
    assert steps[1]["backend"] == "PADDLE"
    assert steps[1]["lang"] == "en"
    assert steps[1]["min_chars"] == 5000
    assert steps[1]["route_key"] == "OCR"
    # 非法语言/模式/后端回落到默认，不报错（避免历史策略无法加载）
    fallback = normalize_clean_steps([{
        "type": CLEAN_STEP_OCR, "lang": "xx", "mode": "WHATEVER",
        "backend": "unknown"}])[0]
    assert (fallback["lang"], fallback["mode"], fallback["backend"]) == (
        "ch", "AUTO", "AUTO")


def test_llm_prompt_defaults_and_variables_exposed() -> None:
    opts = {o["type"]: o for o in clean_step_options()}
    clean = opts[CLEAN_STEP_LLM_CLEAN]
    split = opts[CLEAN_STEP_LLM_SPLIT]
    assert clean["default_prompt_template"] == "{{text}}"
    assert clean["default_system_prompt"]
    assert "{{marker}}" in split["default_system_prompt"]
    assert "{{marker}}" in split["default_prompt_template"]
    assert "text" not in clean["prompt_variables"]
    assert {"max_chars", "instruction"} <= set(clean["prompt_variables"])
    assert {"target_chars", "marker", "instruction"} <= set(split["prompt_variables"])
    presets = opts[CLEAN_STEP_SPLIT_SEPARATOR]["separator_presets"]
    assert len(presets) >= 3
    assert all(p["label"] and p["value"] for p in presets)


@pytest.mark.parametrize("bad", [
    [{"type": "UNKNOWN"}],
    [{"type": CLEAN_STEP_EXCLUDE_LINES, "patterns": ["("]}],
    [{"type": CLEAN_STEP_REGEX_REPLACE, "pattern": ""}],
    [{"type": CLEAN_STEP_REGEX_REPLACE, "pattern": "[", "is_regex": True}],
    "not-a-list",
    [{}, ] * 0 + [{"type": CLEAN_STEP_NORMALIZE}] * 21,
])
def test_normalize_steps_rejects(bad) -> None:
    with pytest.raises(ApiError) as err:
        normalize_clean_steps(bad)
    assert err.value.code == "COMMON-0422"


def test_normalize_steps_accepts_and_clamps() -> None:
    steps = normalize_clean_steps([
        {"type": "llm_split", "route_key": " clean-route ", "target_chars": 10},
        {"type": "LLM_CLEAN", "max_chars": 99999},
        {"type": CLEAN_STEP_REGEX_REPLACE, "pattern": "a+b", "replacement": "c",
         "is_regex": False},
    ])
    assert steps[0]["type"] == CLEAN_STEP_LLM_SPLIT
    assert steps[0]["route_key"] == "clean-route"
    assert steps[0]["target_chars"] == 200          # 下限收敛
    assert steps[1]["max_chars"] == 6000            # 上限收敛
    assert steps[2]["is_regex"] is False


def test_normalize_separator_step_decodes_escapes() -> None:
    steps = normalize_clean_steps([
        {"type": "split_separator", "separator": "\\n\\n", "keep_separator": True},
    ])
    assert steps[0]["type"] == CLEAN_STEP_SPLIT_SEPARATOR
    assert steps[0]["separator"] == "\n\n"
    assert steps[0]["keep_separator"] is True


@pytest.mark.parametrize("sep", ["", "x" * 33])
def test_normalize_separator_rejects(sep: str) -> None:
    with pytest.raises(ApiError) as err:
        normalize_clean_steps([{"type": CLEAN_STEP_SPLIT_SEPARATOR, "separator": sep}])
    assert err.value.code == "COMMON-0422"


def test_normalize_llm_prompt_accepts_custom_template() -> None:
    steps = normalize_clean_steps([{
        "type": CLEAN_STEP_LLM_SPLIT,
        "system_prompt": "请分段，标记是 {{marker}}，目标 {{target_chars}} 字",
        "prompt_template": "目标长度 {{target_chars}}\n{{marker}}\n---\n{{text}}",
    }])
    assert "{{marker}}" in steps[0]["system_prompt"]
    assert steps[0]["prompt_template"].startswith("目标长度")


@pytest.mark.parametrize("step", [
    {"type": CLEAN_STEP_LLM_CLEAN, "system_prompt": "未知变量 {{unknown}}"},
    {"type": CLEAN_STEP_LLM_CLEAN, "prompt_template": "没有正文变量"},
    {"type": CLEAN_STEP_LLM_SPLIT, "prompt_template": "{{text}} 缺少分段标记"},
    {"type": CLEAN_STEP_LLM_CLEAN, "system_prompt": "x" * 4001},
])
def test_normalize_llm_prompt_rejects(step: dict) -> None:
    with pytest.raises(ApiError) as err:
        normalize_clean_steps([step])
    assert err.value.code == "COMMON-0422"


def test_preview_split_separator_keeps_marker() -> None:
    out = preview_clean_text("甲。乙。丙", [
        {"type": CLEAN_STEP_SPLIT_SEPARATOR, "separator": "。", "keep_separator": True},
    ])
    assert out["section_count"] == 3
    assert out["after"] == "甲。\n\n乙。\n\n丙"


def test_preview_split_separator_without_hit_keeps_section() -> None:
    out = preview_clean_text("没有分隔符", [
        {"type": CLEAN_STEP_SPLIT_SEPARATOR, "separator": "。"},
    ])
    assert out["section_count"] == 1
    assert out["after"] == "没有分隔符"


def test_preview_ocr_step_notes_parse_stage() -> None:
    out = preview_clean_text("正文", [{"type": CLEAN_STEP_OCR}])
    assert out["after"] == "正文"
    assert any("解析阶段" in w for w in out["warnings"])
    trace = out["trace"][0]
    assert trace["type"] == CLEAN_STEP_OCR and trace["chars_after"] == 2


def test_apply_clean_strategy_ocr_note_by_doc_type() -> None:
    from backend.core.modules.knowledge.pipeline import Section, apply_clean_strategy

    _, warnings = apply_clean_strategy(
        [Section(section_path="ROOT", text="正文")],
        [{"type": CLEAN_STEP_OCR}], doc_type="MD")
    assert any("仅对扫描件/图片生效" in w for w in warnings)

    _, applied = apply_clean_strategy(
        [Section(section_path="OCR 第 1 页", text="识别正文", page_no=1)],
        [{"type": CLEAN_STEP_OCR}], doc_type="IMAGE")
    assert any("已在解析阶段执行" in w for w in applied)


def test_parse_image_requires_ocr_step() -> None:
    from backend.core.modules.knowledge.pipeline import parse_document

    with pytest.raises(ApiError) as err:
        parse_document("IMAGE", b"\x89PNG fake", filename="screen.png")
    assert err.value.code == "KB-1001"
    assert err.value.details.get("reason") == "image_requires_ocr"


def test_doc_type_for_image_suffixes() -> None:
    from backend.core.modules.knowledge.pipeline import doc_type_for

    for name in ("scan.png", "scan.JPG", "scan.jpeg", "scan.tiff", "scan.webp"):
        assert doc_type_for(name) == "IMAGE"
    assert doc_type_for("handbook.pdf") == "PDF"


def test_parse_image_uses_ocr_route_and_backend(monkeypatch) -> None:
    from backend.core.engines.model_gateway.engine import ModelGateway
    from backend.core.modules.knowledge.pipeline import parse_document

    seen: dict = {}

    def fake_ocr(self, data, **kwargs):  # noqa: ANN001, ANN003
        seen.update(kwargs)
        return {"text": "识别正文", "page_texts": ["识别正文", "第二页"],
                "engine": "paddle", "pages": 2, "model": "stub"}

    monkeypatch.setattr(ModelGateway, "ocr", fake_ocr)
    sections = parse_document("IMAGE", b"fake-png", ocr={
        "type": CLEAN_STEP_OCR, "route_key": None, "lang": "en",
        "mode": "AUTO", "backend": "PADDLE", "min_chars": 20,
    }, filename="scan.png")
    assert seen["lang"] == "en" and seen["backend"] == "PADDLE"
    assert [s.section_path for s in sections] == ["OCR 第 1 页", "OCR 第 2 页"]
    assert sections[0].text == "识别正文"


def test_ocr_style_detection() -> None:
    from backend.core.engines.model_gateway.engine import ResolvedRoute, _ocr_style

    assert _ocr_style(ResolvedRoute(base_url="http://h/v1", model_name="mineru"), None) == "MINERU"
    assert _ocr_style(ResolvedRoute(base_url="http://h", model_name="pp-ocr-v4"), None) == "PADDLE"
    assert _ocr_style(ResolvedRoute(base_url="http://h", model_name="x"), None) == "GENERIC"
    assert _ocr_style(ResolvedRoute(base_url="http://h", model_name="x"), "mineru") == "MINERU"
    assert _ocr_style(ResolvedRoute(base_url="http://h", model_name="mineru"), "GENERIC") == "GENERIC"


def test_normalize_clean_config_keeps_strategy_reference() -> None:
    cfg = normalize_clean_config({
        "strategy": "strategy", "strategy_id": 12,
        "steps": RULES, "llm_failure_policy": "fail",
    })
    assert cfg["strategy"] == CLEAN_STRATEGY_STRATEGY
    assert cfg["strategy_id"] == 12
    assert cfg["llm_failure_policy"] == "FAIL"
    assert len(cfg["steps"]) == 3


def test_preview_clean_text_reports_trace() -> None:
    text = "内部资料 请勿外传\n第一段正文 水印8899。\n\n\n第二段正文。"
    out = preview_clean_text(text, RULES)
    assert out["chars_after"] < out["chars_before"]
    assert "水印8899" not in out["after"]
    assert "内部资料" not in out["after"]
    assert [t["type"] for t in out["trace"]] == [s["type"] for s in RULES]
    assert all("duration_ms" in t and "chars_before" in t for t in out["trace"])


def test_preview_requires_steps_and_text() -> None:
    # 无步骤时原样返回（策略为空由 service 层拒绝）
    same = preview_clean_text("正文", [])
    assert same["chars_after"] == same["chars_before"] == 2
    with pytest.raises(ApiError):
        preview_clean_text("   ", RULES)


def test_llm_clean_calls_model_without_name_error(monkeypatch) -> None:
    """回归：模块里只有 `global _llm_call_count` 却没有定义，首个 LLM 步骤必抛
    NameError，被兜底策略吞成「该段保留规则清洗结果：name '_llm_call_count'
    is not defined」。修复后应真正调用模型并正确计数。"""
    from backend.core.engines.model_gateway.engine import ModelGateway
    from backend.core.modules.knowledge.pipeline import Section, apply_clean_strategy

    seen: list[list[dict]] = []

    def fake_chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        seen.append(messages)
        return {"content": "清洗后正文"}

    monkeypatch.setattr(ModelGateway, "chat", fake_chat)

    out = preview_clean_text("原始正文内容" * 10, [
        {"type": CLEAN_STEP_LLM_CLEAN, "max_chars": 3000},
    ])
    assert out["warnings"] == []
    assert out["after"] == "清洗后正文"
    assert len(seen) == 1

    trace: list[str] = []
    cleaned, warns = apply_clean_strategy(
        [Section(section_path="预览原文", text="原始正文内容" * 10)],
        [{"type": CLEAN_STEP_LLM_CLEAN, "max_chars": 3000}], trace=trace)
    assert warns == []
    assert [sec.text for sec in cleaned] == ["清洗后正文"]
    assert any("实际调用大模型 1 次" in line for line in trace)


def test_llm_split_calls_model_and_counts(monkeypatch) -> None:
    from backend.core.engines.model_gateway.engine import ModelGateway
    from backend.core.modules.knowledge.pipeline import (
        LLM_SPLIT_MARKER,
        Section,
        apply_clean_strategy,
    )

    calls = {"n": 0}

    def fake_chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        calls["n"] += 1
        return {"content": f"{'甲' * 700}{LLM_SPLIT_MARKER}{'乙' * 700}"}

    monkeypatch.setattr(ModelGateway, "chat", fake_chat)
    trace: list[str] = []
    sections, warns = apply_clean_strategy(
        [Section(section_path="章", text="原" * 1500)],
        [{"type": CLEAN_STEP_LLM_SPLIT, "target_chars": 600}], trace=trace)
    assert warns == []
    assert len(sections) == 2
    assert calls["n"] == 1
    assert any("实际调用大模型 1 次" in line for line in trace)


# ---------------------------------------------------------------- 集成：策略库

def test_strategy_crud_cas_and_reference(kingbase_engine, sessionmaker_) -> None:
    from backend.core.modules.knowledge.service import KnowledgeService

    svc = KnowledgeService()
    s = sessionmaker_()
    suffix = uuid.uuid4().hex[:8]
    name = f"TESTSCC-{suffix}"
    try:
        _cleanup(s)
        created = svc.create_clean_strategy(
            s, name=name, description="集成测试策略", steps=RULES,
            llm_failure_policy="FALLBACK", created_by="pytest-clean",
        )
        s.commit()
        sid = created["clean_strategy_id"]
        assert created["status"] == "ACTIVE"
        assert created["revision"] == 1
        assert created["step_summary"].startswith("基础归一化")

        listed = svc.list_clean_strategies(s)
        assert any(r["clean_strategy_id"] == sid for r in listed)

        # 重名拒绝
        with pytest.raises(ApiError) as dup:
            svc.create_clean_strategy(s, name=name, steps=RULES,
                                      created_by="pytest-clean")
        assert dup.value.code == "COMMON-1409"

        # revision CAS 冲突
        with pytest.raises(ApiError) as cas:
            svc.update_clean_strategy(
                s, sid, patch={"description": "x"}, expected_revision=99,
                updated_by="pytest-clean")
        assert cas.value.code == "COMMON-1409"

        updated = svc.update_clean_strategy(
            s, sid, patch={"steps": RULES + [{"type": CLEAN_STEP_HTML_MD}]},
            expected_revision=1, updated_by="pytest-clean")
        assert updated["revision"] == 2
        assert len(updated["steps"]) == 4

        # 停用后上传引用被拒绝
        svc.update_clean_strategy(s, sid, patch={"status": "DISABLED"},
                                  expected_revision=2, updated_by="pytest-clean")
        s.commit()
        with pytest.raises(ApiError) as off:
            svc.resolve_clean_config(s, {"strategy": CLEAN_STRATEGY_STRATEGY,
                                         "strategy_id": sid})
        assert off.value.code == "COMMON-0422"

        # 启用 + 上传快照
        svc.update_clean_strategy(s, sid, patch={"status": "ACTIVE"},
                                  expected_revision=3, updated_by="pytest-clean")
        s.commit()
        out = svc.upload_document(
            s, filename=f"TESTSCC-{suffix}.md",
            data=b"# t\n\nInternal body text", created_by="pytest-clean",
            clean_config={"strategy": CLEAN_STRATEGY_STRATEGY, "strategy_id": sid},
        )
        s.commit()
        vid = out["doc_version_id"]
        meta = s.execute(text(
            "SELECT parse_meta_json FROM document_version WHERE doc_version_id = :i"),
            {"i": vid}).scalar_one()
        snapshot = meta["clean_config"]
        assert snapshot["strategy"] == CLEAN_STRATEGY_STRATEGY
        assert snapshot["strategy_name"] == name
        assert [x["type"] for x in snapshot["steps"]] == [s["type"] for s in RULES] + [
            CLEAN_STEP_HTML_MD]

        got = svc.get_clean_config(s, vid)
        assert got["clean_config"]["strategy_id"] == sid
        assert got["step_summary"].endswith("HTML/Markdown 清理")

        # 已发布/上传态不允许改清洗配置
        with pytest.raises(ApiError) as st:
            svc.update_clean_config(s, vid, {"strategy": "STANDARD"},
                                    created_by="pytest-clean")
        assert st.value.code == "KN-1003"

        # 删除策略：已上传版本的步骤快照仍在（可复现）
        svc.delete_clean_strategy(s, sid, updated_by="pytest-clean")
        s.commit()
        assert s.execute(text(
            "SELECT count(*) FROM knowledge_clean_strategy WHERE clean_strategy_id = :i"),
            {"i": sid}).scalar_one() == 0
        meta2 = s.execute(text(
            "SELECT parse_meta_json FROM document_version WHERE doc_version_id = :i"),
            {"i": vid}).scalar_one()
        assert meta2["clean_config"]["strategy_name"] == name
        with pytest.raises(ApiError) as gone:
            svc.get_clean_strategy(s, sid)
        assert gone.value.code == "COMMON-0404"

        # 失败态可改：清空 chunk 并重新入队
        s.execute(text("UPDATE document_version SET status = 'FAILED' "
                       "WHERE doc_version_id = :i"), {"i": vid})
        s.execute(text("INSERT INTO chunk (document_version_id, seq, content) "
                       "VALUES (:i, 1, '旧分段')"), {"i": vid})
        s.commit()
        s.expire_all()   # 上面的原生 SQL 绕过 ORM，先失效缓存再读状态
        changed = svc.update_clean_config(
            s, vid, {"strategy": "STANDARD"}, created_by="pytest-clean")
        s.commit()
        assert changed["status"] == "INDEX_STALE"
        assert changed["clean_config"]["strategy"] == "STANDARD"
        assert s.execute(text("SELECT count(*) FROM chunk WHERE document_version_id = :i"),
                         {"i": vid}).scalar_one() == 0
        # 单活（INC-P1）：改清洗策略复用同一在途 job（不堆叠），payload 走全量管道
        assert s.execute(text(
            "SELECT count(*) FROM job WHERE business_key = :k "
            "AND status IN ('PENDING', 'RETRYING', 'RUNNING', 'UNKNOWN')"),
            {"k": f"knowledge:{vid}"}).scalar_one() == 1
        payload = s.execute(text(
            "SELECT payload_json FROM job WHERE business_key = :k "
            "AND status IN ('PENDING', 'RETRYING', 'RUNNING', 'UNKNOWN')"),
            {"k": f"knowledge:{vid}"}).scalar_one()
        assert isinstance(payload, dict) and "mode" not in payload
    finally:
        _cleanup(s)
        s.close()


def test_clean_result_snapshot_and_chunk_fallback(kingbase_engine, sessionmaker_) -> None:
    """M4-47：清洗结果快照可回看；旧文档无快照时回落为父段拼接。"""
    from backend.core.modules.knowledge.pipeline import (
        Section,
        _save_clean_result,
    )
    from backend.core.modules.knowledge.service import KnowledgeService

    svc = KnowledgeService()
    s = sessionmaker_()
    suffix = uuid.uuid4().hex[:8]
    try:
        _cleanup(s)
        out = svc.upload_document(
            s, filename=f"TESTCLEANRESULT-{suffix}.md",
            data=b"# title\n\nbody text", created_by="pytest-clean",
        )
        s.commit()
        vid = out["doc_version_id"]

        # 还没有分段和快照：回落为空 chunks，并给出提示
        before = svc.get_clean_result(s, vid)
        assert before["source"] == "chunks"
        assert before["sections"] == []
        assert "重新索引" in before["note"]

        _save_clean_result(
            vid,
            [Section(section_path="1 引言", text="清洗后的正文", page_no=None)],
            raw_chars=30,
            clean_cfg={"strategy": "STANDARD", "strategy_id": None,
                       "steps": [], "custom_rules": [], "exclude_patterns": []},
            warnings=["示例告警"],
        )
        s.expire_all()
        after = svc.get_clean_result(s, vid)
        assert after["source"] == "snapshot"
        assert after["raw_chars"] == 30
        assert after["clean_chars"] == len("清洗后的正文")
        assert after["sections"][0]["section_path"] == "1 引言"
        assert after["sections"][0]["text"] == "清洗后的正文"
        assert after["warnings"] == ["示例告警"]
        assert after["truncated"] is False

        # 快照与既有 chunk_config 共存，不互相覆盖
        meta = s.execute(text(
            "SELECT parse_meta_json FROM document_version WHERE doc_version_id = :i"),
            {"i": vid}).scalar_one()
        assert "chunk_config" in meta and "clean_config" in meta
        assert meta["clean_result"]["strategy"] == "STANDARD"
    finally:
        _cleanup(s)
        s.close()
