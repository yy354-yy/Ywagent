"""配置加载与校验：/etc/ywprobe/probe.yaml（03 §10.2）。"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field

import yaml

DEFAULT_CONFIG_PATH = "/etc/ywprobe/probe.yaml"
CREDENTIAL_PATH = "/var/lib/ywprobe/credential"


class ConfigError(Exception):
    """配置不合法（--check 输出原因，退出码 2）。"""


@dataclass
class Config:
    platform_base_url: str          # 平台地址（http 明文可用；https 时校验证书）
    ca_file: str | None             # 平台 CA（自签时必填；http 下自动置空）
    allow_insecure_http: bool = True    # 默认允许 http://；收紧为 false 即强制 https
    collect_interval_s: int = 30    # 采集周期
    heartbeat_interval_s: int = 30  # 心跳周期
    buffer_max_rows: int = 10000    # 缓冲上限（03 §10.2：10000 条/500MB 可配）
    buffer_max_bytes: int = 500 * 1024 * 1024
    metrics: dict = field(default_factory=dict)   # 采集项与阈值（cpu/mem/disk/...）
    log_keywords: list[str] = field(default_factory=list)  # 可选日志关键字
    log_file: str | None = None      # 探针运行日志文件；None = 仅 stdout（systemd → journald）
    log_level: str = "INFO"          # DEBUG/INFO/WARNING/ERROR/CRITICAL
    log_max_bytes: int = 10 * 1024 * 1024   # 单文件上限，超过即轮转
    log_backup_count: int = 5        # 保留历史文件数
    raw: dict = field(default_factory=dict)

    @property
    def insecure_http(self) -> bool:
        """True = 明文 http 链路（默认允许；allow_insecure_http: false 时不允许 http）。"""
        return self.platform_base_url.startswith("http://")


_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def load_config(path: str = DEFAULT_CONFIG_PATH) -> Config:
    """读取并校验配置；不合法抛 ConfigError。"""
    p = pathlib.Path(path)
    if not p.is_file():
        raise ConfigError(f"配置文件不存在: {path}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 解析失败: {exc}") from exc
    base = str(data.get("platform_base_url", "")).strip()
    if not base:
        raise ConfigError("platform_base_url 不能为空")
    # 内网部署以明文 http 为常态，默认放行；需要强制加密时显式写 false。
    allow_http = bool(data.get("allow_insecure_http", True))
    if base.startswith("https://"):
        pass
    elif base.startswith("http://"):
        if not allow_http:
            raise ConfigError(
                "platform_base_url 是 http://，但 allow_insecure_http: false 已禁止明文链路；"
                "请改用 https:// 或删除该开关"
            )
    else:
        raise ConfigError("platform_base_url 必须以 http:// 或 https:// 开头")
    ca = data.get("ca_file")
    if ca and not pathlib.Path(ca).is_file():
        raise ConfigError(f"ca_file 不存在: {ca}")
    if base.startswith("http://"):
        # 明文链路不校验证书：ca_file 置空，避免误以为链路已被校验
        ca = None
    interval = int(data.get("collect_interval_s", 30))
    if interval <= 0:
        raise ConfigError("collect_interval_s 必须 > 0")
    log_level = str(data.get("log_level", "INFO")).upper()
    if log_level not in _LOG_LEVELS:
        raise ConfigError(f"log_level 不合法: {log_level}（可选 {sorted(_LOG_LEVELS)}）")
    log_file = data.get("log_file")
    log_file = str(log_file) if log_file else None
    log_max_bytes = int(data.get("log_max_bytes", 10 * 1024 * 1024))
    log_backup_count = int(data.get("log_backup_count", 5))
    if log_max_bytes <= 0:
        raise ConfigError("log_max_bytes 必须 > 0")
    if log_backup_count < 1:
        raise ConfigError("log_backup_count 必须 >= 1")
    cfg = Config(
        platform_base_url=base.rstrip("/"),
        ca_file=ca,
        allow_insecure_http=allow_http,
        collect_interval_s=interval,
        heartbeat_interval_s=int(data.get("heartbeat_interval_s", 30)),
        buffer_max_rows=int(data.get("buffer_max_rows", 10000)),
        buffer_max_bytes=int(data.get("buffer_max_bytes", 500 * 1024 * 1024)),
        metrics=dict(data.get("metrics") or {}),
        log_keywords=[str(k) for k in (data.get("log_keywords") or [])],
        log_file=log_file,
        log_level=log_level,
        log_max_bytes=log_max_bytes,
        log_backup_count=log_backup_count,
        raw=data,
    )
    return cfg
