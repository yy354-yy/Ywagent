"""Item72：产物默认文件名语义化、安全清洗、限长与防重名回归。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import anyio

from backend.agent.runtime import decision as D
from backend.agent.runtime import graph as G
from backend.core.infrastructure.agent_artifact.collector import ArtifactData
from backend.core.modules.agent_artifact.service import AgentArtifactService
from backend.shared.common.artifact_naming import (
    MAX_FILENAME_STEM_CHARS,
    clean_artifact_title,
    derive_artifact_title,
    ensure_unique_filename,
    extract_topic_from_history,
    extract_topic_from_request,
    is_generic_or_typo_filename,
    sanitize_filename_stem,
)


def test_forbidden_generic_and_typo_titles_rejected():
    for bad in ("报告", "分析报告", "新建文档", "生策划给你",
                "报告.docx", "生策划给你.pdf", "新建文件", "文档"):
        assert clean_artifact_title(bad, from_request=True) == "", bad
    assert extract_topic_from_request("给我把这个报告生成word给我") == ""
    assert extract_topic_from_request("给我把这个生策划给你pdf") == ""
    title = derive_artifact_title(
        "给我把这个生策划给你pdf", "生策划给你", "",
        now=datetime(2026, 12, 24))
    assert title == "智能整理_20261224"
    assert not is_generic_or_typo_filename(title, include_english=True)
    assert "生策划给你" not in title
    for forbidden in ("报告", "分析报告", "新建文档"):
        assert title != forbidden


def test_semantic_title_from_request_and_history():
    assert extract_topic_from_request(
        "帮我生成一份2024年1-3月文章发布分析报告的 Word 文档"
    ) == "2024年1-3月文章发布分析报告"
    assert extract_topic_from_request(
        "给我把分析报告生成word给我"
    ) == ""

    history = (
        "用户：把这个报告生成word\n\n"
        "助手：# 2024年1-3月文章发布分析报告\n\n"
        "## 一、总体情况\n2024年1-3月文章发布数量..."
    )
    assert extract_topic_from_history(history) == "2024年1-3月文章发布分析报告"
    title = derive_artifact_title(
        "把这个报告生成word", "报告", history,
        now=datetime(2026, 12, 24))
    assert title == "2024年1-3月文章发布分析报告"

    # 本次请求有明确新主题时优先于旧上文
    title2 = derive_artifact_title(
        "生成一份数据库连接压力事件根因分析报告.pdf", "报告", history,
        now=datetime(2026, 12, 24))
    assert title2 == "数据库连接压力事件根因分析报告"

    # 显式业务 title 优先
    assert derive_artifact_title(
        "生成文件", "数据库连接压力事件根因分析报告", "", now=datetime(2026, 12, 24)
    ) == "数据库连接压力事件根因分析报告"


def test_sanitize_illegal_chars_length_and_reserved_names():
    raw = '  2024年1-3月:文章/发布*分析?"报告"<>\n\r.  '
    clean = sanitize_filename_stem(raw)
    assert clean == "2024年1-3月文章发布分析报告"
    for ch in '<>:"/\\|?*':
        assert ch not in sanitize_filename_stem(f"主题{ch}分析报告")
    long_title = "数据库连接压力事件根因分析报告" * 8
    clean_long = sanitize_filename_stem(long_title)
    assert 0 < len(clean_long) <= MAX_FILENAME_STEM_CHARS
    assert sanitize_filename_stem("CON") == "文档_CON"
    assert sanitize_filename_stem("... . ") == ""
    assert sanitize_filename_stem("主题.docx") == "主题"


def test_filename_dedupe_case_insensitive_and_extension_preserved():
    used: set[str] = set()
    assert ensure_unique_filename("2024年文章发布分析报告", ".docx", used) == \
        "2024年文章发布分析报告.docx"
    assert ensure_unique_filename("2024年文章发布分析报告", ".docx", used) == \
        "2024年文章发布分析报告_2.docx"
    assert ensure_unique_filename("2024年文章发布分析报告", ".pdf", used) == \
        "2024年文章发布分析报告.pdf"
    assert ensure_unique_filename("Report", ".md", used) == "Report.md"
    assert ensure_unique_filename("report", ".md", used) == "report_2.md"


def _artifact(name: str, ext: str | None = None) -> ArtifactData:
    import hashlib

    suffix = ext or name[name.rfind("."):]
    return ArtifactData(
        filename=name, extension=suffix, content_type="application/octet-stream",
        size=1, sha256=hashlib.sha256(b"x").hexdigest(), data=b"x")


def test_service_replaces_generic_names_and_keeps_artifacts_consistent():
    artifacts = [
        _artifact("报告.docx"),
        _artifact("生策划给你.pdf"),
        _artifact("分析报告.docx"),
        _artifact("数据库连接压力事件根因分析报告_模拟数据.pptx"),
        _artifact("chart.png"),
    ]
    out = AgentArtifactService._apply_semantic_filenames(
        artifacts, {"filename": "2024年1-3月文章发布分析报告"})
    assert [a.filename for a in out] == [
        "2024年1-3月文章发布分析报告.docx",
        "2024年1-3月文章发布分析报告.pdf",
        "2024年1-3月文章发布分析报告_2.docx",
        "数据库连接压力事件根因分析报告_模拟数据.pptx",
        "chart.png",
    ]
    assert [a.extension for a in out] == [".docx", ".pdf", ".docx", ".pptx", ".png"]

    # Item72：同会话已有 ACTIVE 产物同名时，新产物追加 _2/_3（大小写不敏感、不覆盖）
    session_out = AgentArtifactService._apply_semantic_filenames(
        [_artifact("报告.docx"), _artifact("报告.docx")],
        {"filename": "2024年1-3月文章发布分析报告"},
        existing_names={"2024年1-3月文章发布分析报告.DOCX"})
    assert [a.filename for a in session_out] == [
        "2024年1-3月文章发布分析报告_2.docx",
        "2024年1-3月文章发布分析报告_3.docx",
    ]

    # 无显式主题时，中文通用占位/口误仍替换为带日期兜底名；英文历史默认名不强制改动
    generic_out = AgentArtifactService._apply_semantic_filenames(
        [_artifact("报告.docx"), _artifact("生策划给你.pdf"),
         _artifact("report.docx"), _artifact("chart.png")],
        {"title": "报告"})
    assert generic_out[0].filename.startswith("智能整理_")
    assert generic_out[0].filename.endswith(".docx")
    assert generic_out[1].filename.startswith("智能整理_")
    assert generic_out[1].filename.endswith(".pdf")
    assert generic_out[2].filename == "report.docx"
    assert generic_out[3].filename == "chart.png"

    # 语义文件名 + artifact_view + Content-Disposition 使用同一名称
    name = out[0].filename
    row = SimpleNamespace(
        public_id="art-72", filename=name, extension=".docx",
        content_type="application/octet-stream", size_bytes=1, sha256="s",
        status="ACTIVE")
    view = AgentArtifactService.artifact_view(row)
    assert view["name"] == view["filename"] == name
    disposition = AgentArtifactService.content_disposition(name)
    from urllib.parse import quote

    assert f"filename*=UTF-8''{quote(name)}" in disposition
    assert "attachment;" in disposition


def test_decision_fastpath_title_never_generic_or_typo():
    assistant = {"tool_enabled": {D.ARTIFACT_TOOL: True}}
    # 决策阶段沿用 Item71 的“分析报告”提示；最终文件名由运行期主题/上文派生覆盖
    out = D.explicit_artifact_decision("给我把这个报告生成word给我", assistant)
    assert out is not None and out["params"]["title"] == "分析报告"
    out2 = D.explicit_artifact_decision("给我把这个生策划给你pdf", assistant)
    assert out2 is not None and out2["params"]["title"] == "分析报告"
    out3 = D.explicit_artifact_decision(
        "帮我生成2024年1-3月文章发布分析报告的PDF", assistant)
    assert out3["params"]["title"] == "2024年1-3月文章发布分析报告"


def test_artifact_node_passes_semantic_filename_from_history(monkeypatch):
    class FakeMemory:
        def short_term_window(self, session_public_id: str):
            return [
                {"role": "user", "content": "把这个报告生成word"},
                {"role": "assistant",
                 "content": "# 数据库连接压力事件根因分析报告\n\n## 根因\n连接池耗尽"},
            ]

    class FakeExecutor:
        def __init__(self):
            self.calls: list[dict] = []

        async def execute(self, tool, args, run_token, run_id=None, enabled=None):
            self.calls.append({"tool": tool, "args": args})
            return {
                "result": {
                    "ok": True,
                    "message": "已生成 1 个文件",
                    "artifacts": [{
                        "artifact_id": "art-72", "name": "报告.docx",
                        "filename": "报告.docx", "size": 10,
                        "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        "download_url": "/api/v1/agent-artifacts/art-72/download",
                    }],
                },
                "duration_ms": 1, "summary": "ok",
            }

    async def fake_write_code(ctx, gateway, route_key, instruction, title,
                              attempts, round_no, history_text):
        return "```python\nprint('ok')\n```", False

    monkeypatch.setattr(G.contracts, "resolve_model_gateway", lambda: None)
    executor = FakeExecutor()
    node = G.ArtifactGenerateNode(executor=executor, memory=FakeMemory())
    node._write_code = fake_write_code  # type: ignore[assignment]
    ctx = G.RunContext(72, "run-72", "sess-72", "AUTO", "ARTIFACT",
                       "把这个报告生成word", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: None
    ctx.state["decision"] = {
        "action": "TOOL_QUERY", "tool": D.ARTIFACT_TOOL,
        "params": {"instruction": "把这个报告生成word", "title": "报告"},
    }
    ctx.state["assistant"] = {"tool_enabled": {D.ARTIFACT_TOOL: True}}
    anyio.run(node.execute, ctx)
    assert executor.calls
    args = executor.calls[0]["args"]
    assert args["filename"] == "数据库连接压力事件根因分析报告"
    assert args["title"] == "数据库连接压力事件根因分析报告"
    assert ctx.state["artifact_title"] == "数据库连接压力事件根因分析报告"
