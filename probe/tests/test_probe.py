"""探针骨架测试：config / buffer / 阈值判断 / seq 补传语义。"""

from __future__ import annotations

import os
import sys
import tempfile
import pathlib

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from ywprobe.buffer import Buffer  # noqa: E402
from ywprobe.collector import ThresholdState, evaluate  # noqa: E402
from ywprobe.config import Config, ConfigError, load_config  # noqa: E402
from ywprobe.logging_setup import configure_logging  # noqa: E402


def test_config_allows_http_by_default(tmp_path):
    """内网 HTTP 是默认可用形态：不写任何开关也能加载。"""
    path = tmp_path / "probe.yaml"
    path.write_text("platform_base_url: http://192.168.27.129:8000\n", encoding="utf-8")
    cfg = load_config(str(path))
    assert cfg.platform_base_url == "http://192.168.27.129:8000"
    assert cfg.allow_insecure_http is True
    assert cfg.insecure_http is True


def test_config_can_force_https(tmp_path):
    """需要强制加密时显式写 allow_insecure_http: false，http 地址被拒绝。"""
    path = tmp_path / "probe.yaml"
    path.write_text(
        "platform_base_url: http://192.168.27.129:8000\n"
        "allow_insecure_http: false\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        load_config(str(path))


def test_config_https_is_not_insecure(tmp_path):
    path = tmp_path / "probe.yaml"
    path.write_text("platform_base_url: https://ops.example.com\n", encoding="utf-8")
    cfg = load_config(str(path))
    assert cfg.allow_insecure_http is True      # 默认值；https 下无影响
    assert cfg.insecure_http is False


def test_config_rejects_missing_scheme(tmp_path):
    path = tmp_path / "probe.yaml"
    path.write_text("platform_base_url: ops.example.com\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(path))


def test_config_ignores_ca_file_on_http(tmp_path):
    """http 下证书校验不生效：ca_file 置空而不是报错，避免内网部署被卡住。"""
    ca = tmp_path / "ca.pem"
    ca.write_text("x", encoding="utf-8")
    path = tmp_path / "probe.yaml"
    path.write_text(
        "platform_base_url: http://192.168.27.129:8000\n"
        f"ca_file: {ca}\n",
        encoding="utf-8",
    )
    cfg = load_config(str(path))
    assert cfg.ca_file is None
    assert cfg.insecure_http is True


def test_config_ok_with_metrics(tmp_path):
    good = tmp_path / "probe.yaml"
    good.write_text(
        "platform_base_url: https://ops.example.com\n"
        "collect_interval_s: 15\n"
        "metrics:\n  cpu_percent: {warn_pct: 80}\n",
        encoding="utf-8",
    )
    cfg = load_config(str(good))
    assert cfg.collect_interval_s == 15
    assert cfg.platform_base_url == "https://ops.example.com"
    assert cfg.metrics["cpu_percent"]["warn_pct"] == 80


def test_buffer_seq_monotonic_and_trim():
    b = Buffer(os.path.join(tempfile.mkdtemp(), "b.db"), max_rows=3)
    for i in range(5):
        b.append("REPORT", f"2026-12-01T00:00:0{i}Z", {"i": i})
    assert b.pending_count() == 3          # 超限丢最旧
    assert b.dropped_count == 2            # 累计 dropped_count
    batch = b.take_ascending(500, batch_no=0)
    assert [r["seq"] for r in batch.rows] == sorted(r["seq"] for r in batch.rows)
    b.delete_seqs(batch.seqs)
    assert b.pending_count() == 0
    b.close()


def test_evaluate_alert_then_recovery():
    cfg = type("C", (), {"metrics": {"cpu_percent": {"warn_pct": 80}}})()
    states: dict[str, ThresholdState] = {}
    alert = evaluate({"cpu_percent": 90, "mem_percent": None, "disk_percent": None,
                      "disk_inode_percent": None}, cfg, states)
    assert alert == [{"kind": "ALERT", "metric": "cpu_percent", "value": 90, "limit": 80}]
    rec = evaluate({"cpu_percent": 50, "mem_percent": None, "disk_percent": None,
                    "disk_inode_percent": None}, cfg, states)
    assert rec == [{"kind": "RECOVERY", "metric": "cpu_percent", "value": 50, "limit": 80}]


def test_config_log_rotation_fields(tmp_path):
    path = tmp_path / "probe.yaml"
    path.write_text(
        "platform_base_url: https://ops.example.com\n"
        "log_file: /var/lib/ywprobe/ywprobe.log\n"
        "log_level: debug\n"
        "log_max_bytes: 1024\n"
        "log_backup_count: 3\n",
        encoding="utf-8",
    )
    cfg = load_config(str(path))
    assert cfg.log_file == "/var/lib/ywprobe/ywprobe.log"
    assert cfg.log_level == "DEBUG"
    assert cfg.log_max_bytes == 1024 and cfg.log_backup_count == 3


def test_config_rejects_bad_log_settings(tmp_path):
    path = tmp_path / "probe.yaml"
    path.write_text("platform_base_url: https://ops.example.com\nlog_level: LOUD\n",
                    encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(path))
    path.write_text("platform_base_url: https://ops.example.com\nlog_max_bytes: 0\n",
                    encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(path))
    path.write_text("platform_base_url: https://ops.example.com\nlog_backup_count: 0\n",
                    encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(path))


def test_logging_rotates_by_size(tmp_path):
    import logging

    log_path = tmp_path / "ywprobe.log"
    cfg = Config(platform_base_url="https://ops.example.com", ca_file=None, log_file=str(log_path),
                 log_max_bytes=256, log_backup_count=2)
    configure_logging(cfg)
    logger = logging.getLogger("ywprobe.rotation-test")
    for i in range(40):
        logger.info("line-%03d %s", i, "x" * 30)
    for handler in logging.getLogger().handlers:
        handler.flush()
    backups = sorted(p.name for p in tmp_path.glob("ywprobe.log.*"))
    assert log_path.is_file()
    assert backups, "超过 max_bytes 应生成轮转文件"
    assert len(backups) <= 2
    for handler in list(logging.getLogger().handlers):
        logging.getLogger().removeHandler(handler)
        handler.close()
