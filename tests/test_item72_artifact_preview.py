"""Item72：产物鉴权预览（docx 正文/表格/内嵌图、图片/文本、权限与安全）。"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from docx import Document
from docx.shared import Inches

from backend.core.modules.agent_artifact import preview as P
from backend.core.modules.agent_artifact.service import AgentArtifactService
from backend.shared.common.errors import ApiError

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQ"
    "DwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


def _make_docx() -> bytes:
    doc = Document()
    doc.add_heading("2024年1-3月文章发布分析报告", level=1)
    doc.add_paragraph("本季度共发布文章 1286 篇。")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "指标"
    table.cell(0, 1).text = "数值"
    table.cell(1, 0).text = "发布量"
    table.cell(1, 1).text = "1286"
    doc.add_picture(io.BytesIO(TINY_PNG), width=Inches(0.2))
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _docx_with_parts(document_xml: str, rels_xml: str = "",
                     extra: dict[str, bytes] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", document_xml)
        if rels_xml:
            zf.writestr("word/_rels/document.xml.rels", rels_xml)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return out.getvalue()


def test_docx_preview_body_table_image_in_order():
    data = _make_docx()
    view = P.build_artifact_preview(
        filename="2024年1-3月文章发布分析报告.docx",
        extension=".docx", content_type=DOCX_MIME, data=data)
    assert view["previewable"] is True
    assert view["preview_type"] == "docx"
    assert view["extension"] == ".docx"
    assert view["message"] == ""
    blocks = view["blocks"]
    assert [b["type"] for b in blocks] == [
        "heading", "paragraph", "table", "image"]
    assert blocks[0]["text"] == "2024年1-3月文章发布分析报告"
    assert "1286" in blocks[1]["text"]
    assert blocks[2]["rows"] == [["指标", "数值"], ["发布量", "1286"]]
    image = blocks[3]
    assert image["src"].startswith("data:image/png;base64,")
    assert base64.b64decode(image["src"].split(",", 1)[1]) == TINY_PNG
    assert image["alt"]


def test_docx_preview_ignores_external_and_non_raster_relationships():
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<w:body><w:p><w:r><w:t>仅正文</w:t></w:r>'
        '<w:r><w:drawing><a:blip r:embed="rId1"/></w:drawing></w:r>'
        '<w:r><w:drawing><a:blip r:embed="rId2"/></w:drawing></w:r>'
        '<w:r><w:drawing><a:blip r:embed="rId3"/></w:drawing></w:r>'
        '</w:p></w:body></w:document>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="http://evil.example/a.png"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../secret.png"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image3.emf"/>'
        '</Relationships>')
    data = _docx_with_parts(
        xml, rels, {"word/media/image3.emf": b"emf-bytes"})
    blocks, truncated = P.parse_docx_blocks(data)
    assert truncated is False
    assert blocks == [{"type": "paragraph", "text": "仅正文"}]


def test_docx_preview_rejects_doctype_and_corrupt_docx():
    bad_xml = (
        '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>')
    data = _docx_with_parts(bad_xml)
    with pytest.raises(P.PreviewParseError):
        P.parse_docx_blocks(data)
    view = P.build_artifact_preview(
        filename="bad.docx", extension=".docx", content_type=DOCX_MIME, data=data)
    assert view["previewable"] is False
    assert view["blocks"] == []
    assert view["message"] == "文档解析失败，请下载查看"

    corrupt = P.build_artifact_preview(
        filename="bad.docx", extension=".docx", content_type=DOCX_MIME,
        data=b"not-a-zip")
    assert corrupt["previewable"] is False
    assert corrupt["message"] == "文档解析失败，请下载查看"


def test_image_text_and_unsupported_preview():
    image = P.build_artifact_preview(
        filename="chart.png", extension=".png",
        content_type="image/png", data=TINY_PNG)
    assert image["previewable"] is True and image["preview_type"] == "image"
    assert image["blocks"][0]["type"] == "image"
    assert image["blocks"][0]["src"].startswith("data:image/png;base64,")
    assert image["blocks"][0]["alt"] == "chart.png"

    text = P.build_artifact_preview(
        filename="notes.md", extension=".md", content_type="text/markdown",
        data="第一行\n第二行".encode())
    assert text["previewable"] is True and text["preview_type"] == "text"
    assert text["blocks"] == [{"type": "paragraph", "text": "第一行\n第二行"}]

    for ext in ("pdf", "xlsx", "pptx"):
        unsupported = P.build_artifact_preview(
            filename=f"report.{ext}", extension=f".{ext}",
            content_type="application/octet-stream", data=b"binary")
        assert unsupported["previewable"] is False
        assert unsupported["preview_type"] == ext
        assert unsupported["blocks"] == []
        assert "下载" in unsupported["message"]


def test_preview_service_ownership_and_api(monkeypatch):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from backend.core.api.v1 import agent_artifacts as api

    data = _make_docx()
    row = SimpleNamespace(
        public_id="art-1", filename="2024年1-3月文章发布分析报告.docx",
        extension=".docx", content_type=DOCX_MIME, size_bytes=len(data))

    def fake_download(artifact_id, user_id):
        if artifact_id != "art-1" or user_id != 42:
            raise ApiError("COMMON-0404", details={"resource": "agent_artifact"})
        return row, data

    svc = AgentArtifactService()
    monkeypatch.setattr(svc, "download", fake_download)
    view = svc.preview("art-1", 42)
    assert view["artifact_id"] == "art-1"
    assert view["name"] == row.filename and view["filename"] == row.filename
    assert view["extension"] == ".docx"
    assert view["previewable"] is True and len(view["blocks"]) == 4
    assert view["download_url"] == "/api/v1/agent-artifacts/art-1/download"
    assert view["preview_url"] == "/api/v1/agent-artifacts/art-1/preview"
    assert "http" not in json.dumps(
        {k: v for k, v in view.items() if k != "blocks"}, ensure_ascii=False)
    with pytest.raises(ApiError) as exc:
        svc.preview("art-1", 99)
    assert exc.value.code == "COMMON-0404"

    class FakeService:
        def preview(self, artifact_id, user_id):
            if artifact_id != "art-1" or user_id != 42:
                raise ApiError(
                    "COMMON-0404", details={"resource": "agent_artifact"})
            return {"artifact_id": "art-1", "filename": row.filename,
                    "blocks": [{"type": "paragraph", "text": "ok"}]}

    fake = FakeService()
    monkeypatch.setattr(api, "_service", lambda: fake)
    user = SimpleNamespace(user_id=42)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1")
    app.dependency_overrides[api._chat] = lambda: user
    app.add_exception_handler(ApiError, lambda req, e: JSONResponse(
        e.envelope(), status_code=e.status_code))
    client = TestClient(app)
    try:
        resp = client.get("/api/v1/agent-artifacts/art-1/preview")
        assert resp.status_code == 200
        payload = resp.json()["data"]
        assert payload["artifact_id"] == "art-1"
        assert payload["blocks"] == [{"type": "paragraph", "text": "ok"}]
        assert resp.headers["Cache-Control"] == "private, no-store"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"

        missing = client.get("/api/v1/agent-artifacts/nope/preview")
        assert missing.status_code == 404
        assert missing.json()["code"] == "COMMON-0404"

        app.dependency_overrides[api._chat] = lambda: SimpleNamespace(user_id=99)
        other = client.get("/api/v1/agent-artifacts/art-1/preview")
        assert other.status_code == 404
        assert other.json()["code"] == "COMMON-0404"
    finally:
        client.close()
        app.dependency_overrides.clear()
