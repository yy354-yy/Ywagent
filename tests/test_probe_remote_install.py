"""M4-22 探针 SSH 直装编排测试（不连真机、不连库）。

覆盖：成功链路（安装脚本带 --config、注册用绝对路径、自检）、
原生/运行时两种部署包的分支选择、overwrite_config 语义、
阶段失败短路、_run_root 的 root/sudo 分支、
install_many 的部署包复用与单台异常隔离、返回结果不含密钥。
"""

from __future__ import annotations

import io
import tarfile

from backend.core.modules.probe import remote_install as ri


def _runtime_bundle(arch: str = "x86_64") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        data = b"rt!"
        info = tarfile.TarInfo(f"ywprobe-runtime-{arch}.tar.gz")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class _FakeSFTP:
    def __init__(self) -> None:
        self.uploads: list[str] = []
        self.dirs: list[str] = []

    def mkdir(self, path):
        self.dirs.append(path)

    def putfo(self, stream, path):
        self.uploads.append(path)

    def close(self):
        pass


class _FakeClient:
    def __init__(self) -> None:
        self.sftp = _FakeSFTP()
        self.closed = False

    def open_sftp(self):
        return self.sftp

    def close(self):
        self.closed = True


def _target(**overrides) -> ri.RemoteTarget:
    data = dict(
        probe_id=7, public_id="prb-test-7", host="10.0.0.11", username="root",
        password="secret-pass", token="one-time-token", arch="x86_64",
        platform_base_url="http://10.0.0.5:8000", environment="prod",
        overwrite_config=True,
    )
    data.update(overrides)
    return ri.RemoteTarget(**data)


def test_install_one_success_and_config_ordering(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)
    calls: list[tuple[str, str]] = []

    def fake_run_root(cli, script, *, target, timeout):
        calls.append(("root", script))
        if "--check" in script:
            return 0, "status: OK", ""
        return 0, "", ""

    monkeypatch.setattr(ri, "_run_root", fake_run_root)
    monkeypatch.setattr(ri, "_run", lambda *a, **k: (0, "", ""))

    result = ri.install_one(_target(), b"bundle-bytes")

    assert result["ok"] is True
    assert result["stage"] == "done"
    assert client.sftp.uploads == ["/tmp/ywprobe-install-7/bundle.tar.gz"]
    assert client.closed is True
    scripts = [s for _, s in calls]
    install = next(s for s in scripts if "packaging/install.sh" in s)
    # 平台下发的配置必须在首次安装时交给 install.sh
    assert "--config" in install and "bundle-bytes" not in install
    register = next(s for s in scripts if "--register" in s)
    assert "one-time-token" in register
    assert "/usr/local/bin/ywprobe" in register
    # if/else 分支各自带参数，不能拼成 `fi --register`
    assert "fi --register" not in register
    assert register.count("--register") == 2
    # 返回结构不含任何凭据
    assert "one-time-token" not in str(result)
    assert "secret-pass" not in str(result)


def test_bundle_mode_detects_runtime_and_native():
    assert ri.bundle_mode(_runtime_bundle("aarch64")) == "runtime"
    assert ri.bundle_mode(b"not-a-tar") == "native"


def test_install_one_uses_runtime_flag_for_runtime_bundle(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)
    calls: list[str] = []

    def fake_run_root(cli, script, *, target, timeout):
        calls.append(script)
        return 0, "status: OK", ""

    monkeypatch.setattr(ri, "_run_root", fake_run_root)
    monkeypatch.setattr(ri, "_run", lambda *a, **k: (0, "", ""))

    result = ri.install_one(_target(arch="aarch64"), _runtime_bundle("aarch64"))
    assert result["ok"] is True
    install = next(s for s in calls if "packaging/install.sh" in s)
    assert "--runtime" in install
    assert "ywprobe-runtime-aarch64.tar.gz" in install
    assert "--binary" not in install
    assert "--config" in install


def test_install_one_keeps_existing_config_when_overwrite_off(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)
    calls: list[str] = []

    def fake_run_root(cli, script, *, target, timeout):
        calls.append(script)
        return (0, "", "")

    monkeypatch.setattr(ri, "_run_root", fake_run_root)
    monkeypatch.setattr(ri, "_run", lambda *a, **k: (0, "", ""))

    result = ri.install_one(_target(overwrite_config=False), b"b")
    assert result["ok"] is True
    # 只有 install.sh 的 --config 一次，不再有额外覆盖写入
    assert sum(1 for s in calls if "/etc/ywprobe/probe.yaml" in s) == 0
    assert sum(1 for s in calls if "--config" in s) == 1


def test_install_one_stops_at_register_failure(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)

    def fake_run_root(cli, script, *, target, timeout):
        if "--register" in script:
            return 1, "", "register denied"
        return 0, "", ""

    monkeypatch.setattr(ri, "_run_root", fake_run_root)
    monkeypatch.setattr(ri, "_run", lambda *a, **k: (0, "", ""))

    result = ri.install_one(_target(), b"b")
    assert result["ok"] is False
    assert result["stage"] == "register"
    assert "register denied" in result["message"]


def test_install_one_reports_extract_failure(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)
    monkeypatch.setattr(ri, "_run", lambda *a, **k: (2, "", "tar: bad archive"))
    monkeypatch.setattr(ri, "_run_root", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("解压失败后不应继续执行")))

    result = ri.install_one(_target(), b"b")
    assert result["ok"] is False
    assert result["stage"] == "extract"
    assert "解压失败" in result["message"]


def test_run_root_branches(monkeypatch):
    seen: list[tuple[str, str | None]] = []

    def fake_run(client, cmd, *, timeout, sudo_password=None):
        seen.append((cmd, sudo_password))
        return 0, "", ""

    monkeypatch.setattr(ri, "_run", fake_run)

    ri._run_root(None, "echo hi", target=_target(username="root"), timeout=5)
    assert seen[-1][0].startswith("bash -c ") and seen[-1][1] is None

    ri._run_root(None, "echo hi", target=_target(username="ops"), timeout=5)
    assert seen[-1][0].startswith("sudo -n bash -c ")

    ri._run_root(
        None, "echo hi",
        target=_target(username="ops", sudo_password="sudo-pass"), timeout=5)
    assert seen[-1][0].startswith("sudo -S -p '' bash -c ")
    assert seen[-1][1] == "sudo-pass"


def test_install_many_reuses_bundle_and_isolates_failures(monkeypatch):
    built: list[tuple[str, str, str]] = []

    def fake_build(spec):
        built.append((spec.arch, spec.platform_base_url, spec.environment))
        return b"bundle"

    def fake_install_one(target, bundle):
        if target.probe_id == 2:
            raise RuntimeError("boom")
        return {
            "probe_id": target.probe_id, "public_id": target.public_id,
            "host": target.host, "ok": True, "stage": "done",
            "exit_code": 0, "message": "ok", "check_output": "",
        }

    monkeypatch.setattr(ri, "build_bundle", fake_build)
    monkeypatch.setattr(ri, "install_one", fake_install_one)

    targets = [
        _target(probe_id=3, public_id="p3", host="10.0.0.13"),
        _target(probe_id=1, public_id="p1", host="10.0.0.11"),
        _target(probe_id=2, public_id="p2", host="10.0.0.12"),
    ]
    results = ri.install_many(targets)

    # 同样 (arch, base_url, environment) 只打包一次
    assert len(built) == 1
    assert [r["probe_id"] for r in results] == [1, 2, 3]
    assert results[1]["ok"] is False
    assert "boom" in results[1]["message"]


def test_validate_host_rejects_blank():
    try:
        ri.validate_host("  ")
    except ValueError as exc:
        assert "host" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("空 host 应当报错")


def test_install_one_selftest_captures_once_output(monkeypatch):
    """重装时 selftest=True 要带回 `--once` 的真实输出，且不泄漏凭据。"""
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)

    def fake_run_root(cli, script, *, target, timeout):
        if "--check" in script:
            return 0, "overall: OK", ""
        if "--once" in script:
            return 1, "{'host': 'h1'}Traceback: boom", ""
        return 0, "", ""

    monkeypatch.setattr(ri, "_run_root", fake_run_root)
    monkeypatch.setattr(ri, "_run", lambda *a, **k: (0, "", ""))

    result = ri.install_one(_target(), b"bundle-bytes", selftest=True)

    assert result["selftest_exit_code"] == 1
    assert "Traceback: boom" in result["selftest_output"]
    assert "secret-pass" not in str(result)


def test_uninstall_one_runs_full_cleanup(monkeypatch):
    """吊销即卸载：必须停服务并删 unit/程序/运行时/配置/缓冲。"""
    client = _FakeClient()
    calls: list[str] = []

    def fake_run_root(cli, script, *, target, timeout):
        calls.append(script)
        return 0, "YWPROBE_UNINSTALLED", ""

    monkeypatch.setattr(ri, "_connect", lambda target: client)
    monkeypatch.setattr(ri, "_run_root", fake_run_root)

    result = ri.uninstall_one(_target())

    assert result["ok"] is True and result["stage"] == "done"
    script = calls[0]
    assert "systemctl disable --now ywprobe" in script
    assert "/etc/systemd/system/ywprobe.service" in script
    assert "rm -rf /opt/ywprobe /etc/ywprobe /var/lib/ywprobe" in script
    assert "secret-pass" not in str(result)
    assert client.closed is True


def test_uninstall_one_failure_is_reported(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(ri, "_connect", lambda target: client)
    monkeypatch.setattr(ri, "_run_root", lambda *a, **k: (1, "", "rm: denied"))

    result = ri.uninstall_one(_target())

    assert result["ok"] is False
    assert result["stage"] == "done"
    assert "卸载失败" in result["message"]
