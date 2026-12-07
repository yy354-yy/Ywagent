"""入口：ywprobe [--config PATH] [--check]（03 §10.2 自检）。"""

from __future__ import annotations

import argparse
import getpass
import socket
import sys

from .config import CREDENTIAL_PATH, DEFAULT_CONFIG_PATH, ConfigError, load_config
from .logging_setup import configure_logging


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ywprobe", description="YW Agent Python 探针")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="配置文件路径")
    parser.add_argument("--check", action="store_true", help="自检：配置/凭证/缓冲状态")
    parser.add_argument("--version", action="store_true", help="输出版本号后退出")
    parser.add_argument("--buffer-db", default="/var/lib/ywprobe/buffer.db")
    parser.add_argument("--credential", default=CREDENTIAL_PATH)
    parser.add_argument("--once", action="store_true", help="跑一轮采集后退出（调试用）")
    parser.add_argument("--register", action="store_true", help="输入一次性凭证，注册本机探针")
    args = parser.parse_args(argv)

    if args.version:
        from . import __version__

        print(f"ywprobe {__version__}")
        return 0

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    configure_logging(cfg)

    from .agent import ProbeAgent  # 延迟导入：--check 不需要 psutil 初始化失败敏感

    agent = ProbeAgent(cfg, args.buffer_db, args.credential, config_path=args.config)
    if args.register:
        try:
            token = getpass.getpass("一次性注册凭证: ")
            data = agent.client.register(token, str(cfg.raw.get("asset_id") or ""), socket.gethostname())
            print(f"探针已注册（ID {data['probe_id']}）")
            return 0
        finally:
            agent.buffer.close()
            agent.client.close()
    if args.check:
        return _check(agent, cfg)
    if args.once:
        agent.heartbeat_once()
        agent.collect_once()
        return 0
    agent.run_forever()
    return 0


def _check(agent, cfg) -> int:
    """自检输出：配置、凭证、连通性、缓冲状态（安装验收）。"""
    ok = True
    if cfg.insecure_http:
        ca_note = "(http 明文，不校验证书)"
    else:
        ca_note = cfg.ca_file or "(系统信任库)"
    print(f"config: {cfg.platform_base_url} ca={ca_note} "
          f"collect={cfg.collect_interval_s}s heartbeat={cfg.heartbeat_interval_s}s")
    if cfg.insecure_http:
        print("security: WARNING 明文 http（不加密/不校验证书），仅限受信内网；"
              "需要加密请改用 https 并设 allow_insecure_http: false")
    if cfg.log_file:
        print(f"log: file={cfg.log_file} level={cfg.log_level} "
              f"max={cfg.log_max_bytes}B backups={cfg.log_backup_count}")
    else:
        print(f"log: journald/stdout level={cfg.log_level}")
    if agent.client.token():
        print("credential: 已配置")
    else:
        print("credential: 缺失（等待注册）")
    try:
        data = agent.client.heartbeat({"pending": agent.buffer.pending_count()})
        print(f"connectivity: OK（clock_skew_s={data.get('clock_skew_s', '?')}）")
    except Exception as exc:  # noqa: BLE001 — 自检需容忍任意底层异常
        ok = False
        print(f"connectivity: FAIL {exc}")
    print(f"buffer: pending={agent.buffer.pending_count()} "
          f"dropped={agent.buffer.dropped_count}")
    print("overall:", "OK" if ok else "DEGRADED")
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
