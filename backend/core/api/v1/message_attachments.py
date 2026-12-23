"""Private, immutable originals for a chat user message (not knowledge documents)."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Response, UploadFile
from sqlalchemy import text

from backend.core.api.v1.conversation import (
    _CHAT_ATTACH_TYPES, _CHAT_MAX_BYTES, _CHAT_PDF_MAX_PAGES, _attachment_error,
)
from backend.core.infrastructure.minio import ORIGINALS_BUCKET, ArtifactStore
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix='/conversations/{conversation_id}/messages/{message_id}/attachments',
                   tags=['conversation'])
_chat = require_permission('agent:chat')
_MARKER = re.compile(r'^【附件：([^\r\n]+)】(（图片）)?\r?$', re.M)


def _owned_message(conversation_id: str, message_id: str, user_id: int, *, write: bool):
    # Scope the lookup and lock to the actual joined row; never key storage from URL input.
    sql = """
        SELECT m.public_id, m.content FROM message m
        JOIN session_state s ON s.session_id = m.session_id
        WHERE s.public_id = :conversation AND s.user_id = :owner
          AND s.dynamic_state_json->>'deleted_at' IS NULL
          AND m.public_id = :message AND m.role = 'user'
    """
    if write:
        sql += ' FOR UPDATE OF m'
    row = current_session().execute(text(sql), {
        'conversation': conversation_id, 'owner': user_id, 'message': message_id,
    }).one_or_none()
    if row is None:
        raise ApiError('COMMON-0404')
    key = hashlib.sha256(f'{user_id}:{row.public_id}'.encode()).hexdigest()
    return f'chat-originals/v1/{key}', row.content or ''


def _validate_names(content: str, files: list[UploadFile]) -> None:
    if not 1 <= len(files) <= 6:
        raise ApiError('COMMON-0422', '每条消息可保存 1 至 6 个文件')
    _, opening, remainder = content.partition('<user_attachments>')
    body, closing, trailing = remainder.rpartition('</user_attachments>')
    if not opening or not closing or trailing.strip():
        raise ApiError('COMMON-0422', '消息缺少有效的附件记录')
    markers = _MARKER.findall(body)
    pos = 0
    for file in files:
        name = file.filename or ''
        if not name or len(name) > 255 or re.search(r'[\x00-\x1f\x7f/\\:]', name):
            raise ApiError('COMMON-0422', '附件名称无效')
        kind = _CHAT_ATTACH_TYPES.get('.' + name.rsplit('.', 1)[-1].lower()) if '.' in name else None
        if not kind:
            raise ApiError('COMMON-0422', '不支持的文件类型')
        if pos < len(markers) and markers[pos] == (name, '（图片）' if kind == 'IMAGE' else ''):
            pos += 1
            continue
        # Extraction represents one scanned PDF by sequential rendered pages and an optional note.
        start = pos
        if kind == 'PDF':
            for page in range(1, _CHAT_PDF_MAX_PAGES + 1):
                if pos >= len(markers) or markers[pos] != (f'{name[:248]} 第{page}页', '（图片）'):
                    break
                pos += 1
            if pos > start and pos < len(markers) and markers[pos] == (f'{name}（说明）', ''):
                pos += 1
        if pos == start:
            raise ApiError('COMMON-0422', '原件与消息中的附件名称或顺序不符')
    if pos != len(markers):
        raise ApiError('COMMON-0422', '附件数量与消息不符')


def _manifest(store: ArtifactStore, key: str) -> list[dict] | None:
    try:
        return json.loads(store.get_bytes(key))
    except Exception as exc:
        # ArtifactStore.exists masks all S3 errors. Treat only a genuine absence as writable.
        if getattr(exc, 'code', None) in ('NoSuchKey', 'NoSuchBucket'):
            return None
        raise


def _save(store: ArtifactStore, prefix: str, files: list[UploadFile], existing: list[dict] | None) -> list[dict]:
    manifest = []
    for index, file in enumerate(files):
        name = file.filename or ''
        ext = '.' + name.rsplit('.', 1)[-1].lower()
        data = file.file.read(_CHAT_MAX_BYTES + 1)
        problem = _attachment_error(ext, _CHAT_ATTACH_TYPES[ext], file.content_type, data)
        if problem:
            raise ApiError('COMMON-0422', problem, details={'index': index})
        manifest.append(dict(index=index, name=name, size=len(data), digest=hashlib.sha256(data).hexdigest()))
    if existing is not None:
        if existing != manifest:
            raise ApiError('COMMON-0409', '已保存的附件不可替换')
        return existing
    # All validations precede writes. A failed attempt leaves no visible partial list;
    # retrying the same bytes uses the same content-derived object keys.
    for file, item in zip(files, manifest, strict=True):
        file.file.seek(0)
        store.put_bytes(f"{prefix}/{item['digest']}", file.file.read(_CHAT_MAX_BYTES), 'application/octet-stream')
    store.put_bytes(f'{prefix}/manifest.json', json.dumps(manifest, ensure_ascii=False).encode())
    return manifest


@transactional()
def _access(conversation_id: str, message_id: str, user_id: int, *,
            files: list[UploadFile] | None = None, index: int | None = None):
    prefix, content = _owned_message(conversation_id, message_id, user_id, write=files is not None)
    if files is not None:
        _validate_names(content, files)
    try:
        store = ArtifactStore(ORIGINALS_BUCKET)
        rows = _manifest(store, f'{prefix}/manifest.json')
        if files is not None:
            rows = _save(store, prefix, files, rows)
        rows = rows or []
        if index is None:
            return {'data': [{k: row[k] for k in ('index', 'name', 'size')} for row in rows]}
        if not 0 <= index < len(rows):
            raise ApiError('COMMON-0404')
        item = rows[index]
        data = store.get_bytes(f"{prefix}/{item['digest']}")
        if len(data) != item['size'] or hashlib.sha256(data).hexdigest() != item['digest']:
            raise ApiError('COMMON-0503', '原件校验失败')
        return Response(data, media_type='application/octet-stream', headers={
            'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(item['name'], safe=''),
        })
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError('COMMON-0503', '附件存储暂不可用，请稍后重试') from exc


@router.post('')
def save_originals(conversation_id: str, message_id: str, files: list[UploadFile] = File(...),
                   user: AuthContext = Depends(_chat)) -> dict:
    return _access(conversation_id, message_id, user.user_id, files=files)


@router.get('')
def list_originals(conversation_id: str, message_id: str, response: Response,
                   user: AuthContext = Depends(_chat)) -> dict:
    response.headers['Cache-Control'] = 'private, no-store'
    return _access(conversation_id, message_id, user.user_id)


@router.get('/{index}')
def download_original(conversation_id: str, message_id: str, index: int,
                      user: AuthContext = Depends(_chat)) -> Response:
    return _access(conversation_id, message_id, user.user_id, index=index)
