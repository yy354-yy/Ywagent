"""M4-22 探针部署包 / Ansible 模板单元测试（不连库）。

覆盖：架构与平台地址校验、二进制缺失时的明确错误、tar.gz 成员与
probe.yaml 内容（http 自动 allow_insecure_http）、playbook 令牌变量与
no_log、inventory 示例。
"""

from __future__ import annotations

import io
import tarfile

import pytest

from backend.core.modules.probe import bundle as bundle_mod
from backend.shared.common.errors import ApiError


@pytest.fixture()
def fake_dist(tmp_path, monkeypatch):
    """伪造 probe/dist，避免依赖真实构建产物。"""
    monkeypatch.setattr(bundle_mod, "DIST_DIR", tmp_path)
    (tmp_path / "ywprobe-x86_64").write_bytes(b"\x7fELF-fake")
    return tmp_path


def _members(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return {
            m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()
        }


def test_build_bundle_members_and_config(fake_dist):
    data = bundle_mod.build_bundle(bundle_mod.BundleSpec(
        arch="x86_64", platform_base_url="http://10.0.0.5:8000/",
        environment="test"))
    files = _members(data)
    assert set(files) >= {
        "README.txt", "probe.yaml", "install-probe.sh", "ywprobe-x86_64",
        "packaging/install.sh", "packaging/uninstall.sh", "packaging/ywprobe.service",
    }
    config = files["probe.yaml"].decode("utf-8")
    assert "platform_base_url: http://10.0.0.5:8000" in config
    assert "allow_insecure_http: true" in config
    assert "environment: test" in config
    assert files["ywprobe-x86_64"] == b"\x7fELF-fake"


def test_build_bundle_https_has_strict_flag(fake_dist):
    files = _members(bundle_mod.build_bundle(bundle_mod.BundleSpec(
        arch="x86_64", platform_base_url="https://ops.example.com")))
    assert "allow_insecure_http: false" in files["probe.yaml"].decode("utf-8")


def test_missing_binary_reports_actionable_reason(fake_dist):
    (fake_dist / "ywprobe-x86_64").unlink()
    with pytest.raises(ApiError) as exc:
        bundle_mod.build_bundle(bundle_mod.BundleSpec(
            arch="x86_64", platform_base_url="http://10.0.0.5:8000"))
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["reason"] == "probe_binary_missing"


def test_invalid_arch_and_base_url(fake_dist):
    with pytest.raises(ApiError) as exc:
        bundle_mod.build_bundle(bundle_mod.BundleSpec(
            arch="mips", platform_base_url="http://10.0.0.5:8000"))
    assert exc.value.details["field"] == "arch"

    with pytest.raises(ApiError) as exc:
        bundle_mod.build_bundle(bundle_mod.BundleSpec(
            arch="x86_64", platform_base_url="ftp://10.0.0.5"))
    assert exc.value.details["field"] == "platform_base_url"


def test_ansible_playbook_and_inventory(fake_dist):
    playbook = bundle_mod.ansible_playbook("x86_64")
    assert "hosts: ywprobes" in playbook
    # 包内 install-probe.sh 自己处理原生/运行时，playbook 不再区分 probe_arch
    assert "bash ./install-probe.sh" in playbook
    assert "no_log: true" in playbook
    assert 'TOKEN="{{ probe_token' in playbook
    assert "probe_arch" not in playbook
    assert "creates:" not in playbook

    inventory = bundle_mod.ansible_inventory_example("aarch64")
    assert "[ywprobes]" in inventory
    assert "probe_token=REPLACE_ME" in inventory
    assert "probe_arch" not in inventory
    assert bundle_mod.bundle_filename("aarch64") == "ywprobe-bundle-aarch64.tar.gz"


def test_resolve_artifact_prefers_native(fake_dist):
    (fake_dist / "ywprobe-runtime-x86_64.tar.gz").write_bytes(b"runtime")
    mode, path = bundle_mod.resolve_artifact("x86_64")
    assert mode == "native"
    assert path == fake_dist / "ywprobe-x86_64"


def _fake_runtime(dist, arch: str) -> None:
    (dist / f"ywprobe-runtime-{arch}.tar.gz").write_bytes(b"fake-runtime-tar")


def test_bundle_falls_back_to_runtime(fake_dist):
    (fake_dist / "ywprobe-x86_64").unlink()
    _fake_runtime(fake_dist, "x86_64")

    data = bundle_mod.build_bundle(bundle_mod.BundleSpec(
        arch="x86_64", platform_base_url="http://10.0.0.5:8000"))
    files = _members(data)
    assert set(files) >= {"README.txt", "probe.yaml", "install-probe.sh",
                          "ywprobe-runtime-x86_64.tar.gz"}
    assert "ywprobe-x86_64" not in files
    script = files["install-probe.sh"].decode("utf-8")
    assert "--runtime" in script
    assert "ywprobe-runtime-x86_64.tar.gz" in script
    assert "--binary" not in script
    # 便携运行时不需要目标机预装 Python，README 要讲清楚
    assert "无需预装 Python" in files["README.txt"].decode("utf-8")
    assert files["ywprobe-runtime-x86_64.tar.gz"] == b"fake-runtime-tar"


def test_missing_both_artifacts_hints_two_build_commands(fake_dist):
    (fake_dist / "ywprobe-x86_64").unlink()
    with pytest.raises(ApiError) as exc:
        bundle_mod.resolve_artifact("aarch64")
    details = exc.value.details
    assert details["reason"] == "probe_binary_missing"
    assert "packaging/build.sh" in details["hint"]
    assert "packaging/build_runtime.py" in details["hint"]
    assert "aarch64" in details["hint"]
