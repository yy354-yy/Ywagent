"""会话查询与对话策略端点（07 §2.0；M4-13 对话策略契约）。

- GET /conversations                          会话列表（当前用户）
- GET /conversations/{id}                     会话详情
- GET /conversations/{id}/messages            消息（当前用户）
- GET /conversations/{id}/policy              生效策略（默认 ← 助手发布 ← 会话覆盖）
- PUT /conversations/{id}/policy              更新会话覆盖（state_revision CAS）

历史会话留存（管理中心 → 历史会话，权限码 audit:read，跨用户只读）：
- GET /audit/conversations                    跨用户会话列表（按用户/关键词筛选）
- GET /audit/conversations/{id}               审计视角会话详情 + 生效策略
- GET /audit/conversations/{id}/messages      审计视角会话消息
"""

from __future__ import annotations

import base64
import io
import zipfile
from threading import Lock

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field

from backend.core.modules.conversation.service import ConversationService
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/conversations", tags=["conversation"])
audit_router = APIRouter(prefix="/audit/conversations", tags=["conversation-audit"])


class PolicyOverrideIn(BaseModel):
    """单会话覆盖；不提交的字段保持不变，clear_keys 用于回落到助手默认。"""

    memory_enabled: bool | None = None
    long_term_memory_enabled: bool | None = None
    short_term_window: int | None = Field(default=None, ge=1, le=50)
    clear_keys: list[str] = Field(default_factory=list)
    expected_revision: int = Field(ge=1)


@router.get("")
def list_conversations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    """当前用户的会话列表（按最近活跃倒序）。

    每项含 `conversation_id`、`created_at`、`last_active_at`、`message_count`，
    以及 `title`（取该会话首条用户提问，连续空白压缩为单个空格，超过 40 字截断加省略号；
    没有任何提问的会话 `title` 为空串）。
    """
    return ConversationService().list_conversations(user.user_id, page, page_size)


@router.delete("/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    """从本人历史中移除会话，保留审计记录。"""
    return {"data": ConversationService().delete_conversation(conversation_id, user.user_id)}


@router.get("/{conversation_id}")
def get_conversation(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().get_conversation(conversation_id, user.user_id)}


_CHAT_ATTACH_TYPES = {
    ".pdf": "PDF", ".docx": "WORD", ".xlsx": "EXCEL", ".xlsm": "EXCEL",
    ".png": "IMAGE", ".jpg": "IMAGE", ".jpeg": "IMAGE", ".webp": "IMAGE",
    ".md": "MD", ".txt": "MD", ".log": "MD", ".html": "HTML", ".htm": "HTML",
}
_CHAT_ATTACH_PER_FILE_CAP = 96000   # 单文件抽取文本上限（字符）
_CHAT_IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_CHAT_ATTACH_TOTAL_CAP = 192000     # 全部附件文本总上限
_CHAT_MAX_IMAGES = 12               # 单轮随消息发送的图片总数上限（含扫描 PDF 逐页渲染）
_CHAT_PDF_MAX_PAGES = 6             # 单个无文本层 PDF 最多渲染页数
_CHAT_PDF_RENDER_SCALE = 2.0        # PDF 页渲染倍率（约 144 DPI）


_CHAT_PDF_LOCK = Lock()  # PDFium 不支持并发调用；单文件队列可能同时提交多份扫描件。
_CHAT_MAX_BYTES = 20 * 1024 * 1024
_CHAT_MIME = {
    'PDF': {'application/pdf'},
    'WORD': {'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'application/zip'},
    'EXCEL': {'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
              'application/vnd.ms-excel.sheet.macroenabled.12', 'application/zip'},
    'MD': {'text/plain', 'text/markdown', 'text/x-markdown', 'text/x-log'},
    'HTML': {'text/plain', 'text/html'},
}


def _attachment_error(ext: str, kind: str, content_type: str | None, data: bytes) -> str | None:
    if not data:
        return '文件为空'
    if len(data) > _CHAT_MAX_BYTES:
        return '文件超过 20 MB 上限'
    mime = (content_type or '').partition(';')[0].strip().lower()
    expected = {_CHAT_IMAGE_MIME[ext]} if kind == 'IMAGE' else _CHAT_MIME[kind]
    if mime and mime != 'application/octet-stream' and mime not in expected:
        return '文件声明类型与扩展名不匹配'
    if kind == 'IMAGE':
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as img:
                if Image.MIME.get(img.format) != _CHAT_IMAGE_MIME[ext]:
                    return '图片内容与扩展名不匹配'
                if img.width * img.height > 32_000_000:
                    return '图片超过 3200 万像素'
                img.verify()
            with Image.open(io.BytesIO(data)) as img:
                img.load()
        except Exception:
            return '图片损坏或格式错误'
    elif kind == 'PDF':
        if not data.startswith(b'%PDF-'):
            return '文件不是有效 PDF'
    elif kind in ('WORD', 'EXCEL'):
        main = 'word/document.xml' if kind == 'WORD' else 'xl/workbook.xml'
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if main not in archive.namelist() or '[Content_Types].xml' not in archive.namelist():
                    return '文档结构与扩展名不匹配'
                if sum(entry.file_size for entry in archive.infolist()) > 128 * 1024 * 1024:
                    return '文档展开后超过 128 MB'
        except zipfile.BadZipFile:
            return '文档损坏或已加密'
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            return '文本编码错误，请使用 UTF-8'
        if '\x00' in text or data.startswith((b'%PDF-', b'PK\x03\x04')):
            return '文件内容不是普通文本'
        if not text.strip():
            return '文件没有有效文本'
    return None


def _pdf_page_entries(data: bytes, name: str, max_pages: int) -> tuple[list[dict], int]:
    """无文本层 PDF（扫描件）逐页渲染为 PNG，作为图片交给多模态模型。返回 (entries, 总页数)。"""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        total = len(pdf)
        entries: list[dict] = []
        for idx in range(min(total, max_pages)):
            page = pdf[idx]
            width, height = page.get_size()
            if width * height * _CHAT_PDF_RENDER_SCALE ** 2 > 32_000_000:
                raise ValueError('页面像素过多')
            bitmap = page.render(scale=_CHAT_PDF_RENDER_SCALE)
            buf = io.BytesIO()
            bitmap.to_pil().save(buf, format="PNG", optimize=True)
            if buf.tell() > _CHAT_MAX_BYTES:
                raise ValueError('页面过大')
            entries.append({
                "name": f"{name} 第{idx + 1}页",
                "doc_type": "IMAGE",
                "chars": 0,
                "truncated": False,
                "text": "",
                "mime": "image/png",
                "data_url": f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}",
            })
        return entries, total
    finally:
        pdf.close()


@router.post("/attachments/extract")
def extract_chat_attachments(
    files: list[UploadFile] = File(...),
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    """聊天附件抽取：PDF/Word/Excel 解析为文本；图片直接返回 data URL 交给多模态模型。

    抽出的纯文本/图片 data URL 随响应返回，由前端随消息发送；平台不落库附件。
    限制：单文件 ≤20MB、最多 6 个、单文件文本 ≤96000 字、总计 ≤192000 字。
    """
    from backend.core.modules.knowledge.pipeline import parse_document
    from backend.shared.common.errors import ApiError

    if len(files) > 6:
        raise ApiError('COMMON-0422', details={'field': 'files', 'reason': '最多上传 6 个文件'})
    attachments: list[dict] = []
    total = 0
    images_used = 0
    for f in files:
        name = f.filename or 'attachment'
        ext = ('.' + name.rsplit('.', 1)[-1].lower()) if '.' in name else ''
        doc_type = _CHAT_ATTACH_TYPES.get(ext)
        entry: dict = {'name': name, 'doc_type': doc_type or 'unsupported',
                       'chars': 0, 'truncated': False, 'text': ''}
        if not doc_type:
            entry['error'] = '不支持的文件类型'
        elif len(name) > 255 or any(c in name for c in '\r\n\x00'):
            entry['error'] = '文件名过长或包含无效字符'
        else:
            data = f.file.read(_CHAT_MAX_BYTES + 1)
            problem = _attachment_error(ext, doc_type, f.content_type, data)
            if problem:
                entry['error'] = problem
        if 'error' in entry:
            attachments.append(entry)
            continue
        if doc_type == 'IMAGE':
            if images_used >= _CHAT_MAX_IMAGES:
                entry['error'] = '图片总数超过 12 张'
                attachments.append(entry)
                continue
            mime = _CHAT_IMAGE_MIME[ext]
            entry["mime"] = mime
            entry["data_url"] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
            images_used += 1
            attachments.append(entry)
            continue
        try:
            sections = parse_document(doc_type, data, filename=name)
            body = "\n\n".join(sec.text for sec in sections)
        except ApiError as exc:
            reason = str((exc.details or {}).get("reason") or "")
            if doc_type == "PDF" and reason == "no extractable text":
                # 扫描件/纯图片 PDF：无文本层，逐页渲染成图片交给多模态模型
                budget = min(_CHAT_PDF_MAX_PAGES, _CHAT_MAX_IMAGES - images_used)
                if budget <= 0:
                    entry['error'] = '图片总数超过 12 张'
                    attachments.append(entry)
                    continue
                try:
                    with _CHAT_PDF_LOCK:
                        page_entries, total_pages = _pdf_page_entries(data, name[:248], budget)
                    if not page_entries:
                        raise ValueError('empty PDF')
                except Exception:
                    entry['error'] = 'PDF 页面渲染失败，请检查页面尺寸或文件是否损坏'
                    attachments.append(entry)
                    continue
                if total_pages > len(page_entries):
                    note = f'（PDF 共 {total_pages} 页，仅发送了前 {len(page_entries)} 页的页面图片）'
                    if total + len(note) > _CHAT_ATTACH_TOTAL_CAP:
                        entry['error'] = '附件总量超过 192000 字'
                        attachments.append(entry)
                        continue
                    total += len(note)
                    attachments.extend(page_entries)
                    attachments.append({'name': f'{name}（说明）', 'doc_type': 'MD',
                                        'chars': len(note), 'truncated': True, 'text': note})
                else:
                    attachments.extend(page_entries)
                images_used += len(page_entries)
                continue
            entry['error'] = '文档没有可提取文本' if reason in ('no extractable text', 'empty document') else '解析失败，请检查文档是否损坏或加密'
            attachments.append(entry)
            continue
        except Exception:
            entry['error'] = '文档解析异常，请检查文件后重试'
            attachments.append(entry)
            continue
        if len(body) > _CHAT_ATTACH_PER_FILE_CAP:
            marker = '\n…（内容过长，已截断）'
            body = body[:_CHAT_ATTACH_PER_FILE_CAP - len(marker)] + marker
            entry['truncated'] = True
        if not body.strip():
            entry['error'] = '文档没有可提取文本'
        elif total + len(body) > _CHAT_ATTACH_TOTAL_CAP:
            entry['error'] = '附件总量超过 192000 字'
        else:
            entry['text'] = body
            entry['chars'] = len(body)
            total += len(body)
        attachments.append(entry)

    return {"data": {"attachments": attachments, "total_chars": total}}


@router.get("/{conversation_id}/messages")
def list_messages(
    conversation_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    """会话消息（仅本人可读）。

    按 `message_id` 倒序返回（最新在前）；前端按时间正序渲染前需自行反转。
    assistant 消息仅在 `perm_version` 与当前用户权限版本一致时返回，权限变更后旧回答隐藏。
    """
    return {"data": ConversationService().read_messages(conversation_id, user.user_id, limit)}


@router.get("/{conversation_id}/policy")
def get_policy(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().effective_policy(conversation_id, user.user_id)}


@router.put("/{conversation_id}/policy")
def update_policy(
    conversation_id: str,
    body: PolicyOverrideIn,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    values = {
        key: value
        for key, value in body.model_dump(exclude_unset=True).items()
        if key not in ("clear_keys", "expected_revision") and value is not None
    }
    return {"data": ConversationService().update_policy_overrides(
        conversation_id, user.user_id, values,
        clear_keys=body.clear_keys, expected_revision=body.expected_revision,
        operator=user.username or "api",
    )}


# ---- 历史会话留存（审计只读，跨用户） ---------------------------------------
@audit_router.get("")
def list_all_conversations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user_id: int | None = Query(default=None, ge=1),
    keyword: str | None = Query(default=None, max_length=64),
    user: AuthContext = Depends(require_permission("audit:read")),
) -> dict:
    """跨用户会话留存列表；keyword 匹配会话标识 / 用户名 / 显示名。"""
    return ConversationService().list_all_conversations(
        page, page_size, user_id=user_id, keyword=keyword)


@audit_router.get("/{conversation_id}")
def get_conversation_audit(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("audit:read")),
) -> dict:
    """审计视角会话详情（含生效策略），不做归属校验。"""
    service = ConversationService()
    return {"data": {
        "conversation": service.get_conversation_admin(conversation_id),
        "policy": service.effective_policy(conversation_id, audit=True),
    }}


@audit_router.get("/{conversation_id}/messages")
def list_messages_audit(
    conversation_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    user: AuthContext = Depends(require_permission("audit:read")),
) -> dict:
    """审计视角会话消息（只读，不做归属校验）。"""
    return {"data": ConversationService().list_messages(conversation_id, limit, audit=True)}
