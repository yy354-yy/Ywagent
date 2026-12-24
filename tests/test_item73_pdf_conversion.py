"""Item73：后端直读 docx + reportlab 确定性重建 PDF 的转换/鉴权/回退测试。"""

from __future__ import annotations

import base64
import io
import time
from types import SimpleNamespace

import anyio
import pytest
from docx import Document
from docx.shared import Inches
from pdfminer.high_level import extract_text

from backend.agent.runtime import graph as G
from backend.core.modules.agent_artifact.contracts import ArtifactContractAdapter
from backend.core.modules.agent_artifact.pdf_convert import (
    PdfConversionError,
    convert_docx_to_pdf_bytes,
)
from backend.core.modules.agent_artifact.service import AgentArtifactService
from backend.shared.common.artifact_conversion import (
    is_docx_to_pdf_conversion_request,
)

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQ"
    "DwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _sample_docx() -> bytes:
    doc = Document()
    doc.add_heading("数据库连接压力事件根因分析报告", level=1)
    doc.add_paragraph("本报告分析数据库连接池耗尽原因，峰值连接数 1286。")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "指标"
    table.cell(0, 1).text = "数值"
    table.cell(1, 0).text = "连接数"
    table.cell(1, 1).text = "1286"
    doc.add_picture(io.BytesIO(_TINY_PNG), width=Inches(0.3))
    doc.add_paragraph("结论：优化连接池参数并增加监控。")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_conversion_intent_detection():
    positive = [
        "把这个文件转换成pdf",
        "把这个报告生成 PDF",
        "这份报告转成PDF",
        "把刚才的报告导出为pdf",
        "将报告转换成PDF",
        "把这个文件改为PDF",
        "convert this file to pdf",
        "把文件保存为PDF",
    ]
    for text in positive:
        assert is_docx_to_pdf_conversion_request(text), text
    negative = [
        "生成一份数据库巡检报告PDF",
        "生成PDF报告",
        "帮我生成一份本周巡检报告的 PDF",
        "把这个报告同时生成word和pdf",
        "生成 Word+PDF 两个文件",
        "把这个报告生成word",
        "分析一下数据库连接数",
    ]
    for text in negative:
        assert not is_docx_to_pdf_conversion_request(text), text


def test_docx_to_pdf_preserves_chinese_text_table_and_image():
    data = _sample_docx()
    started = time.monotonic()
    pdf = convert_docx_to_pdf_bytes(data)
    assert time.monotonic() - started < 20
    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 5000
    assert b"/Subtype /Image" in pdf or b"/Image" in pdf
    text = extract_text(io.BytesIO(pdf))
    assert "数据库连接压力事件根因分析报告" in text
    assert "连接池耗尽" in text
    assert "指标" in text and "数值" in text
    assert "连接数" in text and "1286" in text
    assert "优化连接池参数" in text


def test_docx_to_pdf_invalid_docx_raises_conversion_error():
    with pytest.raises(PdfConversionError):
        convert_docx_to_pdf_bytes(b"not a docx")
    with pytest.raises(PdfConversionError):
        convert_docx_to_pdf_bytes(b"")


class _Store:
    def __init__(self, blob: bytes):
        self.blob = blob
        self.keys: list[str] = []

    def get_bytes(self, key: str) -> bytes:
        self.keys.append(key)
        return self.blob


def _service_source() -> SimpleNamespace:
    return SimpleNamespace(
        public_id="art-docx-1",
        extension=".docx",
        filename="数据库连接压力事件根因分析报告_模拟数据.docx",
        object_key="agent-artifacts/7/21/art-docx-1/source.docx",
    )


def test_service_conversion_reuses_persist_and_keeps_semantic_filename(monkeypatch):
    docx_bytes = _sample_docx()
    store = _Store(docx_bytes)
    svc = AgentArtifactService(store=store)
    source = _service_source()
    monkeypatch.setattr(
        svc, "_resolve_docx_source",
        lambda args, *, user_id, run_id: source)
    monkeypatch.setattr(
        svc, "_existing_session_filenames",
        lambda *, user_id, run_id: set())
    captured: dict = {}

    def fake_persist(*, user_id, run_id, artifacts, tool_invocation_id=None):
        captured.update(
            user_id=user_id, run_id=run_id, artifacts=artifacts,
            tool_invocation_id=tool_invocation_id)
        artifact = artifacts[0]
        return [SimpleNamespace(
            public_id="art-pdf-1",
            filename=artifact.filename,
            extension=".pdf",
            content_type="application/pdf",
            size_bytes=len(artifact.data),
            sha256=artifact.sha256,
        )]

    monkeypatch.setattr(svc, "_persist", fake_persist)
    result = svc.convert_docx_to_pdf(
        {"instruction": "把这个文件转换成pdf",
         "title": "数据库连接压力事件根因分析报告",
         "filename": "数据库连接压力事件根因分析报告"},
        user_id=7, run_id=22)
    assert result["ok"] is True
    assert result["deterministic"] is True
    assert result["source_artifact_id"] == "art-docx-1"
    assert result["artifacts"][0]["artifact_id"] == "art-pdf-1"
    assert result["artifacts"][0]["filename"] == (
        "数据库连接压力事件根因分析报告_模拟数据.pdf")
    assert store.keys == [source.object_key]
    assert captured["user_id"] == 7
    assert captured["run_id"] == 22
    artifact = captured["artifacts"][0]
    assert artifact.extension == ".pdf"
    assert artifact.content_type == "application/pdf"
    assert artifact.data.startswith(b"%PDF-")
    text = extract_text(io.BytesIO(artifact.data))
    assert "数据库连接压力事件根因分析报告" in text
    assert "1286" in text


def test_service_conversion_dedupes_existing_pdf_in_same_session(monkeypatch):
    store = _Store(_sample_docx())
    svc = AgentArtifactService(store=store)
    monkeypatch.setattr(
        svc, "_resolve_docx_source",
        lambda args, *, user_id, run_id: _service_source())
    monkeypatch.setattr(
        svc, "_existing_session_filenames",
        lambda *, user_id, run_id: {
            "数据库连接压力事件根因分析报告_模拟数据.pdf"})
    captured: dict = {}

    def fake_persist(*, user_id, run_id, artifacts, tool_invocation_id=None):
        captured["filename"] = artifacts[0].filename
        return [SimpleNamespace(
            public_id="art-pdf-2", filename=artifacts[0].filename,
            extension=".pdf", content_type="application/pdf",
            size_bytes=len(artifacts[0].data), sha256=artifacts[0].sha256)]

    monkeypatch.setattr(svc, "_persist", fake_persist)
    result = svc.convert_docx_to_pdf(
        {"instruction": "把这个文件转换成pdf"}, user_id=7, run_id=22)
    assert result["ok"] is True
    assert captured["filename"] == (
        "数据库连接压力事件根因分析报告_模拟数据_2.pdf")


def test_service_conversion_generic_source_uses_requested_title(monkeypatch):
    store = _Store(_sample_docx())
    svc = AgentArtifactService(store=store)
    source = SimpleNamespace(
        public_id="art-docx-generic", extension=".docx",
        filename="报告.docx", object_key="k-generic")
    monkeypatch.setattr(
        svc, "_resolve_docx_source",
        lambda args, *, user_id, run_id: source)
    monkeypatch.setattr(
        svc, "_existing_session_filenames",
        lambda *, user_id, run_id: set())
    captured: dict = {}

    def fake_persist(*, user_id, run_id, artifacts, tool_invocation_id=None):
        captured["filename"] = artifacts[0].filename
        return [SimpleNamespace(
            public_id="art-pdf-3", filename=artifacts[0].filename,
            extension=".pdf", content_type="application/pdf",
            size_bytes=len(artifacts[0].data), sha256=artifacts[0].sha256)]

    monkeypatch.setattr(svc, "_persist", fake_persist)
    result = svc.convert_docx_to_pdf(
        {"instruction": "把这个文件转换成pdf",
         "title": "数据库巡检复盘报告"},
        user_id=7, run_id=22)
    assert result["ok"] is True
    assert captured["filename"] == "数据库巡检复盘报告.pdf"


def test_service_conversion_ownership_denied_returns_no_source(monkeypatch):
    store = _Store(_sample_docx())

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement):
            row = SimpleNamespace(
                public_id="art-other", user_id=999, status="ACTIVE",
                extension=".docx", filename="secret.docx", object_key="k-other",
                size_bytes=10, sha256="", content_type="")
            return SimpleNamespace(scalar_one_or_none=lambda: row)

    svc = AgentArtifactService(
        sessionmaker=lambda: _Session(), store=store)
    called = {"persist": False}
    monkeypatch.setattr(
        svc, "_persist",
        lambda **kwargs: called.update(persist=True) or [])
    result = svc.convert_docx_to_pdf(
        {"source_artifact_id": "art-other"},
        user_id=7, run_id=22)
    assert result["ok"] is False
    assert result["error_reason"] == "no_source_docx"
    assert result["artifacts"] == []
    assert store.keys == []
    assert called["persist"] is False


def test_service_conversion_missing_source_returns_fallback_signal(monkeypatch):
    store = _Store(_sample_docx())
    svc = AgentArtifactService(store=store)
    monkeypatch.setattr(
        svc, "_resolve_docx_source",
        lambda args, *, user_id, run_id: None)
    result = svc.convert_docx_to_pdf(
        {"instruction": "把这个文件转换成pdf"}, user_id=7, run_id=22)
    assert result["ok"] is False
    assert result["error_reason"] == "no_source_docx"
    assert result["artifact_count"] == 0
    assert store.keys == []


def test_service_conversion_resolves_latest_active_docx_in_same_session(monkeypatch):
    """实际 SQL 定位：同会话多个 docx 取最新 ACTIVE，忽略其它用户/会话。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.agent.models import AgentBase, AgentRun
    from backend.core.modules.agent_artifact.models import (
        AgentArtifact,
        AgentArtifactBase,
    )

    engine = create_engine("sqlite://")
    AgentBase.metadata.create_all(engine)
    AgentArtifactBase.metadata.create_all(engine)
    sm = sessionmaker(bind=engine, expire_on_commit=False)
    store = _Store(_sample_docx())
    try:
        with sm() as s, s.begin():
            s.add_all([
                AgentRun(run_id=21, public_id="TESTRUN00000000000000000021",
                         session_id=5, capability="ARTIFACT", status="SUCCEEDED",
                         perm_version=1, sse_last_seq=0, created_by="pytest-item73"),
                AgentRun(run_id=22, public_id="TESTRUN00000000000000000022",
                         session_id=5, capability="ARTIFACT", status="RUNNING",
                         perm_version=1, sse_last_seq=0, created_by="pytest-item73"),
                AgentRun(run_id=23, public_id="TESTRUN00000000000000000023",
                         session_id=6, capability="ARTIFACT", status="SUCCEEDED",
                         perm_version=1, sse_last_seq=0, created_by="pytest-item73"),
                AgentArtifact(
                    artifact_id=31, public_id="art-old", run_id=21, user_id=7,
                    filename="旧报告.docx", extension=".docx",
                    content_type="application/vnd.openxmlformats-officedocument."
                                 "wordprocessingml.document",
                    size_bytes=10, sha256="a" * 64, bucket="agent-artifacts",
                    object_key="k-old", status="ACTIVE", created_by="7"),
                AgentArtifact(
                    artifact_id=32, public_id="art-latest", run_id=21, user_id=7,
                    filename="数据库连接压力事件根因分析报告_模拟数据.docx",
                    extension=".docx",
                    content_type="application/vnd.openxmlformats-officedocument."
                                 "wordprocessingml.document",
                    size_bytes=10, sha256="b" * 64, bucket="agent-artifacts",
                    object_key="k-latest", status="ACTIVE", created_by="7"),
                AgentArtifact(
                    artifact_id=33, public_id="art-other-user", run_id=21, user_id=8,
                    filename="别人的报告.docx", extension=".docx",
                    content_type="application/vnd.openxmlformats-officedocument."
                                 "wordprocessingml.document",
                    size_bytes=10, sha256="c" * 64, bucket="agent-artifacts",
                    object_key="k-other-user", status="ACTIVE", created_by="8"),
                AgentArtifact(
                    artifact_id=34, public_id="art-other-session", run_id=23, user_id=7,
                    filename="其它会话报告.docx", extension=".docx",
                    content_type="application/vnd.openxmlformats-officedocument."
                                 "wordprocessingml.document",
                    size_bytes=10, sha256="d" * 64, bucket="agent-artifacts",
                    object_key="k-other-session", status="ACTIVE", created_by="7"),
            ])
        svc = AgentArtifactService(sessionmaker=sm, store=store)
        monkeypatch.setattr(
            svc, "_existing_session_filenames",
        lambda *, user_id, run_id: set())
        captured: dict = {}

        def fake_persist(*, user_id, run_id, artifacts, tool_invocation_id=None):
            captured["filename"] = artifacts[0].filename
            return [SimpleNamespace(
                public_id="art-pdf-sql", filename=artifacts[0].filename,
                extension=".pdf", content_type="application/pdf",
                size_bytes=len(artifacts[0].data), sha256=artifacts[0].sha256)]

        monkeypatch.setattr(svc, "_persist", fake_persist)
        result = svc.convert_docx_to_pdf(
            {"instruction": "把这个文件转换成pdf"}, user_id=7, run_id=22)
        assert result["ok"] is True
        assert result["source_artifact_id"] == "art-latest"
        assert store.keys == ["k-latest"]
        assert captured["filename"] == (
            "数据库连接压力事件根因分析报告_模拟数据.pdf")
        # 其它用户请求找不到自己的源，不会越权转换
        denied = svc.convert_docx_to_pdf(
            {"source_artifact_id": "art-other-user"}, user_id=7, run_id=22)
        assert denied["ok"] is False
        assert denied["error_reason"] == "no_source_docx"
        assert store.keys == ["k-latest"]
    finally:
        engine.dispose()


def test_service_conversion_real_existing_session_names_appends_duplicate_suffix(
        monkeypatch):
    """真实调用 _existing_session_filenames：同会话已有同名 PDF 时生成 _2，不抛 TypeError。

    回归：convert_docx_to_pdf 曾以位置参数调用 keyword-only 的
    _existing_session_filenames，真实 E2E 命中转换分支后 TypeError 回退写码。
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.agent.models import AgentBase, AgentRun
    from backend.core.modules.agent_artifact.models import (
        AgentArtifact,
        AgentArtifactBase,
    )

    engine = create_engine("sqlite://")
    AgentBase.metadata.create_all(engine)
    AgentArtifactBase.metadata.create_all(engine)
    sm = sessionmaker(bind=engine, expire_on_commit=False)
    store = _Store(_sample_docx())
    try:
        with sm() as s, s.begin():
            s.add_all([
                AgentRun(run_id=121, public_id="TESTRUN00000000000000000121",
                         session_id=51, capability="ARTIFACT", status="SUCCEEDED",
                         perm_version=1, sse_last_seq=0, created_by="pytest-item73"),
                AgentRun(run_id=122, public_id="TESTRUN00000000000000000122",
                         session_id=51, capability="ARTIFACT", status="RUNNING",
                         perm_version=1, sse_last_seq=0, created_by="pytest-item73"),
                AgentArtifact(
                    artifact_id=131, public_id="art-src-docx", run_id=121,
                    user_id=7,
                    filename="数据库连接压力事件根因分析报告_模拟数据.docx",
                    extension=".docx",
                    content_type="application/vnd.openxmlformats-officedocument."
                                 "wordprocessingml.document",
                    size_bytes=10, sha256="a" * 64, bucket="agent-artifacts",
                    object_key="k-src-docx", status="ACTIVE", created_by="7"),
                AgentArtifact(
                    artifact_id=132, public_id="art-existing-pdf", run_id=121,
                    user_id=7,
                    filename="数据库连接压力事件根因分析报告_模拟数据.pdf",
                    extension=".pdf", content_type="application/pdf",
                    size_bytes=10, sha256="b" * 64, bucket="agent-artifacts",
                    object_key="k-existing-pdf", status="ACTIVE", created_by="7"),
            ])
        svc = AgentArtifactService(sessionmaker=sm, store=store)
        # 不 mock _existing_session_filenames：真实查库取同会话已有文件名
        existing = svc._existing_session_filenames(user_id=7, run_id=122)
        assert existing == {
            "数据库连接压力事件根因分析报告_模拟数据.docx".casefold(),
            "数据库连接压力事件根因分析报告_模拟数据.pdf".casefold(),
        }
        captured: dict = {}

        def fake_persist(*, user_id, run_id, artifacts, tool_invocation_id=None):
            captured["filename"] = artifacts[0].filename
            return [SimpleNamespace(
                public_id="art-pdf-dup", filename=artifacts[0].filename,
                extension=".pdf", content_type="application/pdf",
                size_bytes=len(artifacts[0].data), sha256=artifacts[0].sha256)]

        monkeypatch.setattr(svc, "_persist", fake_persist)
        result = svc.convert_docx_to_pdf(
            {"instruction": "把这个文件转换成pdf"}, user_id=7, run_id=122)
        assert result["ok"] is True, result
        assert result["deterministic"] is True
        assert "error_reason" not in result
        assert captured["filename"] == (
            "数据库连接压力事件根因分析报告_模拟数据_2.pdf")
        assert result["artifacts"][0]["filename"] == captured["filename"]
        assert store.keys == ["k-src-docx"]
    finally:
        engine.dispose()


def test_contract_adapter_forwards_conversion_with_auth_user(monkeypatch):
    import backend.core.modules.agent_artifact.contracts as adapter_mod

    calls: dict = {}

    class _FakeService:
        def convert_docx_to_pdf(self, args, *, user_id, run_id=None):
            calls.update(args=args, user_id=user_id, run_id=run_id)
            return {"ok": True, "artifacts": []}

    monkeypatch.setattr(
        adapter_mod.contracts_mod, "resolve_auth_context",
        lambda token: SimpleNamespace(user_id=42))
    adapter = ArtifactContractAdapter(service=_FakeService())  # type: ignore[arg-type]
    result = adapter.convert_docx_to_pdf(
        {"instruction": "把这个文件转换成pdf"}, "run-token", run_id=9)
    assert result["ok"] is True
    assert calls["user_id"] == 42
    assert calls["run_id"] == 9


class _Memory:
    def __init__(self, rows: list[dict] | None = None):
        self.rows = rows or []

    def short_term_window(self, session_public_id, limit=None):
        return list(self.rows)


class _Executor:
    def __init__(self):
        self.calls: list[dict] = []

    async def execute(self, name, args, run_token, run_id=None, *, enabled=True):
        self.calls.append({"name": name, "args": args})
        return {
            "status": "OK", "summary": "已生成", "duration_ms": 1,
            "result": {
                "ok": True, "message": "已生成", "exit_code": 0,
                "artifacts": [{
                    "artifact_id": "art-fallback", "name": "兜底报告.pdf",
                    "filename": "兜底报告.pdf", "size": 100,
                    "content_type": "application/pdf",
                    "download_url": "/api/v1/agent-artifacts/art-fallback/download",
                }],
            },
        }


class _CodeGateway:
    def __init__(self):
        self.calls = 0

    async def chat_stream(self, messages, *, route_key=None, max_tokens=None):
        self.calls += 1
        yield "```python\nprint('fallback')\n```"


def _context(run_id: int, message: str):
    ctx = G.RunContext(run_id, f"run-{run_id}", "sess-73", "AUTO", "ARTIFACT",
                       message, run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: None
    ctx.state["decision"] = {
        "action": "TOOL_QUERY", "tool": "artifact.python_generate",
        "params": {"instruction": message, "title": "数据库连接压力事件根因分析报告"},
    }
    ctx.state["assistant"] = {
        "tool_enabled": {"artifact.python_generate": True}}
    return ctx


def test_graph_conversion_success_skips_write_code_and_emits_files_ready(monkeypatch):
    import backend.shared.contracts.contracts as cmod

    calls: dict = {}

    class _FakeContract:
        def convert_docx_to_pdf(self, args, run_token, run_id=None):
            calls.update(args=args, run_token=run_token, run_id=run_id)
            return {
                "ok": True, "deterministic": True,
                "source_artifact_id": "art-docx-1", "duration_ms": 12,
                "artifacts": [{
                    "artifact_id": "art-pdf-1",
                    "name": "数据库连接压力事件根因分析报告_模拟数据.pdf",
                    "filename": "数据库连接压力事件根因分析报告_模拟数据.pdf",
                    "size": 1234, "content_type": "application/pdf",
                    "download_url": "/api/v1/agent-artifacts/art-pdf-1/download",
                }],
            }

    monkeypatch.setitem(cmod._contract_impls, "artifact", _FakeContract())
    monkeypatch.setattr(G.contracts, "resolve_model_gateway", lambda: None)
    executor = _Executor()
    events: list[tuple[str, dict]] = []
    ctx = _context(73, "把这个文件转换成pdf")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    node = G.ArtifactGenerateNode(executor=executor, memory=_Memory())
    anyio.run(node.execute, ctx)

    assert calls["run_id"] == 73
    assert calls["run_token"] == "tok"
    assert executor.calls == []
    assert ctx.state["artifact_converted"] is True
    assert ctx.state["artifact_source_artifact_id"] == "art-docx-1"
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-pdf-1"
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifact_result"]["converted"] is True
    assert ctx.state["artifact_attempts"][0]["conversion"] is True
    assert any(e == "files.ready" for e, _ in events)
    assert not ctx.state.get("artifact_fallback")


def test_graph_conversion_no_source_falls_back_to_write_code(monkeypatch):
    import backend.shared.contracts.contracts as cmod

    class _NoSourceContract:
        def convert_docx_to_pdf(self, args, run_token, run_id=None):
            return {
                "ok": False, "error_reason": "no_source_docx",
                "message": "未找到可转换的 docx 文件",
                "artifacts": [], "artifact_count": 0,
            }

    monkeypatch.setitem(cmod._contract_impls, "artifact", _NoSourceContract())
    gateway = _CodeGateway()
    monkeypatch.setattr(
        G.contracts, "resolve_model_gateway", lambda: gateway)
    executor = _Executor()
    events: list[tuple[str, dict]] = []
    ctx = _context(74, "把这个文件转换成pdf")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    node = G.ArtifactGenerateNode(executor=executor, memory=_Memory())
    anyio.run(node.execute, ctx)

    assert gateway.calls == 1
    assert len(executor.calls) == 1
    assert ctx.state.get("artifact_conversion_fallback") is True
    assert not ctx.state.get("artifact_converted")
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-fallback"
    assert any(e == "files.ready" for e, _ in events)


def test_graph_conversion_contract_error_falls_back_to_write_code(monkeypatch):
    import backend.shared.contracts.contracts as cmod

    class _BrokenContract:
        def convert_docx_to_pdf(self, args, run_token, run_id=None):
            raise RuntimeError("convert crashed")

    monkeypatch.setitem(cmod._contract_impls, "artifact", _BrokenContract())
    gateway = _CodeGateway()
    monkeypatch.setattr(
        G.contracts, "resolve_model_gateway", lambda: gateway)
    executor = _Executor()
    ctx = _context(75, "把这个文件转换成pdf")
    node = G.ArtifactGenerateNode(executor=executor, memory=_Memory())
    anyio.run(node.execute, ctx)

    assert gateway.calls == 1
    assert len(executor.calls) == 1
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifacts"]
