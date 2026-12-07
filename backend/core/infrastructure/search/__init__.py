"""分词与精确项抽取（KeywordChannel / ExactChannel 共用，02 §4.3）。

- jieba 预分词：入库写 chunk.lexemes（空格分隔），查询侧同词典分词。
- 用户词典：config/userdict.txt（一行一词，可选词频与词性），首次分词时加载。
- 精确项正则（登记集，02 §4.3 ExactChannel）：错误码 / IPv4 / 版本号。
"""

from __future__ import annotations

import re
from pathlib import Path

# 精确项抽取正则集（登记于 02 §4.3；查询侧用同一集合）
ERROR_CODE_RE = re.compile(r"\b[A-Z]{2,}[-_]\d{2,}\b")
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
VERSION_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)?\b")

_TERM_KINDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (ERROR_CODE_RE, "ERROR_CODE"),
    (IPV4_RE, "IP"),
    (VERSION_RE, "VERSION"),
)

# 用户词典路径（项目根 / config / userdict.txt；不存在则跳过）
_USERDICT_PATH = Path(__file__).resolve().parents[4] / "config" / "userdict.txt"
_userdict_loaded = False


def _ensure_userdict() -> None:
    """首次调用加载用户词典（幂等；文件不存在则跳过）。"""
    global _userdict_loaded
    if _userdict_loaded:
        return
    _userdict_loaded = True
    if not _USERDICT_PATH.is_file():
        return
    try:
        import jieba

        jieba.load_userdict(str(_USERDICT_PATH))
    except Exception:  # noqa: BLE001 — 词典格式错误不阻断服务
        pass


def userdict_path() -> Path:
    """返回用户词典文件路径（管理接口用）。"""
    return _USERDICT_PATH


def read_userdict() -> list[dict[str, str]]:
    """读取用户词典条目 → [{word, freq, tag}]（跳过注释与空行）。"""
    if not _USERDICT_PATH.is_file():
        return []
    out: list[dict[str, str]] = []
    for line in _USERDICT_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        entry = {"word": parts[0], "freq": parts[1] if len(parts) > 1 else "",
                 "tag": parts[2] if len(parts) > 2 else ""}
        out.append(entry)
    return out


def write_userdict(entries: list[dict[str, str]]) -> int:
    """覆写用户词典文件 → 写入条数。"""
    _USERDICT_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# jieba 用户词典（一行一词 [词频] [词性]；# 开头为注释）"]
    for e in entries:
        parts = [e.get("word", "").strip()]
        if e.get("freq"):
            parts.append(str(e["freq"]))
        if e.get("tag"):
            parts.append(e["tag"])
        if parts[0]:
            lines.append(" ".join(parts))
    _USERDICT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # 热加载（无需重启）
    global _userdict_loaded
    if entries:
        try:
            import jieba

            jieba.load_userdict(str(_USERDICT_PATH))
        except Exception:  # noqa: BLE001
            pass
    return len(entries)


def tokenize(text: str) -> list[str]:
    """jieba 分词（去空白与单字符标点；小写化拉丁词；首次调用加载用户词典）。"""
    import jieba

    _ensure_userdict()
    jieba.setLogLevel(60)  # 静默初始化日志
    out: list[str] = []
    for tok in jieba.lcut(text or ""):
        tok = tok.strip()
        if not tok or re.fullmatch(r"[\s\W_]+", tok):
            continue
        out.append(tok.lower())
    return out


def lexemes_text(text: str) -> str:
    """chunk.lexemes 预分词列文本（空格分隔；02 §4.3 KeywordChannel）。"""
    return " ".join(tokenize(text))


def extract_exact_terms(text: str) -> list[tuple[str, str]]:
    """抽取精确项 → [(term, term_kind)]（去重保序）。"""
    seen: dict[str, str] = {}
    for pat, kind in _TERM_KINDS:
        for m in pat.finditer(text or ""):
            term = m.group(0).upper() if kind == "ERROR_CODE" else m.group(0)
            seen.setdefault(term, kind)
    return list(seen.items())
