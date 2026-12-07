"""结构化日志与 request_id 串联（README §4.6、01 §8.1）。

- 必含字段：ts, level, logger, msg, request_id, module。
- request_id 从 HTTP 头 X-Request-ID 进入 contextvars（app.py 中间件写入），
  Celery 任务从 job 记录恢复，SSE 事件回带。
- 脱敏正则清单（方案 §12.3）：密码、令牌/Bearer、password=、DSN 密码段、
  手机号、身份证；应用于 msg 与所有 extra 字段，redact() 可单测。
- 日志输出经 RequestContextFilter 注入 contextvars 取值。
"""

from __future__ import annotations

import logging
import re
import sys
from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

# 脱敏正则清单（方案 §12.3）。顺序敏感：先结构化键值，再裸敏感串。
_REDACT_RULES: list[tuple[re.Pattern[str], str]] = [
    # password=xxx / passwd=xxx / pwd=xxx（含 URL query 形式）
    (re.compile(r"(?i)\b(password|passwd|pwd)(\s*[:=]\s*)([^\s&\"']+)", ), r"\1\2***"),
    # Bearer / token 令牌
    (re.compile(r"(?i)\b(bearer|token|api[_-]?key|access[_-]?token|refresh[_-]?token)\b[:\s=]+([A-Za-z0-9._~+/=-]{6,})"), r"\1 ***"),
    # DSN 密码段：scheme://user:password@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s@]+:)([^@\s/]+)(@)"), r"\1***\3"),
    # 手机号（大陆 11 位，1 开头第二位 3-9）
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), r"1**********"),
    # 身份证（18 位含校验位 X，或 15 位）
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), r"***ID***"),
    (re.compile(r"(?<!\d)\d{15}(?!\d)"), r"***ID***"),
]

_REDACTED = "***"


def get_request_id() -> str:
    """当前请求的 request_id（无请求上下文为 '-'）。"""
    return request_id_var.get()


def redact(value: str) -> str:
    """对任意字符串应用脱敏正则清单（可单测）。"""
    for pattern, replacement in _REDACT_RULES:
        value = pattern.sub(replacement, value)
    return value


def sanitize(value: str) -> str:
    """日志脱敏钩子（redact 别名，兼容旧调用点）。"""
    return redact(value)


class RequestContextFilter(logging.Filter):
    """将 contextvars 取值注入每条 LogRecord（record.request_id）。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()  # noqa: B010 - 注入字段供 formatter 使用
        return True


class JsonFormatter(logging.Formatter):
    """结构化 JSON 行格式器：msg 与 extra 全量脱敏。"""

    def __init__(self) -> None:
        super().__init__()
        self._filter = RequestContextFilter()

    def format(self, record: logging.LogRecord) -> str:
        import json

        self._filter.filter(record)
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
            "request_id": getattr(record, "request_id", get_request_id()),
            "module": record.module,
        }
        # extra 字段（排除 logging 内部属性）一并脱敏
        std = set(
            logging.LogRecord(
                "n", logging.INFO, "p", 1, "m", None, None, "f"
            ).__dict__.keys()
        ) | {"taskName", "request_id", "exc"}
        for key, val in record.__dict__.items():
            if key not in std:
                payload[key] = redact(str(val))
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    """bootstrap 步骤 2：结构化日志 + contextvars 初始化。"""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("uvicorn.access", "uvicorn.error", "uvicorn"):
        logging.getLogger(noisy).handlers[:] = [handler]
        logging.getLogger(noisy).propagate = False
