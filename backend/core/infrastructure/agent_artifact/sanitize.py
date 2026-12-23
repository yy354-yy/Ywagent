"""错误/日志尾部清洗与凭据脱敏（Item68）。"""

from __future__ import annotations

import re

# 凭据模式：只替换为固定占位符，避免把密钥/stderr 原样写入消息或审计。
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bsk-[A-Za-z0-9_-]{8,}\b"), "sk-***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)"
                r"(\s*[=:]\s*)(['\"]?)[^\s'\",;]{4,}"), r"\1\2\3***"),
    (re.compile(r"(?i)(postgresql|mysql|kingbase|redis|amqp|mongodb)(\+\w+)?://"
                r"[^\s:@/]+:[^\s@/]+@"), r"\1\2://***:***@"),
    (re.compile(r"(?i)\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"),
     "jwt-***"),
)

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
DEFAULT_STDERR_CHARS = 1500
DEFAULT_DETAIL_CHARS = 2048


def sanitize_text(value: object, limit: int = DEFAULT_STDERR_CHARS) -> str:
    """清控制字符、脱敏凭据并截断到 limit 字符。"""
    if value is None:
        return ""
    text = str(value)
    text = _CONTROL_RE.sub("", text)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    if limit > 0 and len(text) > limit:
        text = text[-limit:]
    return text
