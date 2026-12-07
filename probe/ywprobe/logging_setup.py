"""探针日志配置：stdout（systemd/journald）或按大小轮转的本地文件。

轮转策略（M4-01）：
- `log_file` 为空：只写 stdout，由 systemd/journald 负责持久化与轮转；
- `log_file` 非空：`RotatingFileHandler(maxBytes=log_max_bytes, backupCount=log_backup_count)`，
  同时保留 stdout，便于 `journalctl` 与服务前台运行排查；
- 目录不存在时自动创建（systemd 部署需在 ReadWritePaths 内，默认 /var/lib/ywprobe）。
"""

from __future__ import annotations

import logging
import logging.handlers
import pathlib

from .config import Config

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging(cfg: Config) -> None:
    """按配置重建 root handler（幂等；重复调用不会叠加 handler）。"""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(getattr(logging, cfg.log_level, logging.INFO))
    formatter = logging.Formatter(LOG_FORMAT)

    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    root.addHandler(stream)

    if cfg.log_file:
        path = pathlib.Path(cfg.log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            str(path),
            maxBytes=cfg.log_max_bytes,
            backupCount=cfg.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
