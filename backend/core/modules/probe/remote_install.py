"""探针 SSH 直装（M4-22，紧急通道）。

设计边界：
- 平台只在管理员显式触发时连接目标机，不常驻 SSH 会话、不保存密码；
- 密码/私钥优先来自密钥库 `credential_id`，也允许一次性传入（仅本次请求使用）；
- 默认拒绝未知主机指纹；内网首次安装需显式勾选 `allow_unknown_host_key`；
- 目标机需要 root 或免密 sudo；需要密码时用 `sudo -S` 传入，不写日志；
- 每台主机独立执行、独立返回结果，单台失败不阻断其它主机；
- 平台只上传部署包并执行安装脚本，不在目标机执行任意用户命令。

Linux only：Windows 目标机请用安装包手动安装（探针服务模板是 systemd）。
"""

from __future__ import annotations

import io
import shlex
import socket
import tarfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from backend.core.modules.probe.bundle import BundleSpec, build_bundle

MAX_HOSTS = 100
MAX_CONCURRENCY = 5
DEFAULT_TIMEOUT_S = 180
# 吊销要“点完就走”：连接失败/目标不可达时最多等这么久，不让页面一直转圈
CONNECT_TIMEOUT_S = 10
# 卸载只需停服务 + 删几个目录；给 60 秒足够，避免 systemd 卡住时页面长时间等待
UNINSTALL_TIMEOUT_S = 60


@dataclass
class RemoteTarget:
    probe_id: int
    public_id: str
    host: str
    port: int = 22
    username: str = "root"
    password: str | None = field(default=None, repr=False)
    private_key: str | None = field(default=None, repr=False)
    passphrase: str | None = field(default=None, repr=False)
    sudo_password: str | None = field(default=None, repr=False)
    allow_unknown_host_key: bool = False
    timeout_s: int = DEFAULT_TIMEOUT_S
    token: str | None = field(default=None, repr=False)
    arch: str = "x86_64"
    platform_base_url: str = ""
    environment: str = "prod"
    overwrite_config: bool = False


def _load_private_key(text: str, passphrase: str | None):
    import paramiko

    stream = io.StringIO(text)
    last: Exception | None = None
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        stream.seek(0)
        try:
            return cls.from_private_key(stream, password=passphrase or None)
        except Exception as exc:  # noqa: BLE001 —— 换下一种密钥类型
            last = exc
    raise ValueError(f"无法解析私钥（支持 ed25519/ecdsa/rsa）：{last}")


def _connect(target: RemoteTarget):
    import paramiko

    client = paramiko.SSHClient()
    try:
        client.load_system_host_keys()
    except OSError:
        pass
    if target.allow_unknown_host_key:
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    else:
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    kwargs = {
        "hostname": target.host,
        "port": int(target.port),
        "username": target.username,
        "timeout": CONNECT_TIMEOUT_S,
        "banner_timeout": CONNECT_TIMEOUT_S,
        "auth_timeout": CONNECT_TIMEOUT_S,
        "allow_agent": False,
        "look_for_keys": False,
    }
    if target.private_key:
        kwargs["pkey"] = _load_private_key(target.private_key, target.passphrase)
    else:
        kwargs["password"] = target.password or ""
    client.connect(**kwargs)
    return client


def _run(client, cmd: str, *, timeout: int, sudo_password: str | None = None):
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout, get_pty=False)
    if sudo_password:
        try:
            stdin.write(sudo_password + "\n")
            stdin.flush()
        except OSError:
            pass
    try:
        stdin.channel.shutdown_write()
    except OSError:
        pass
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    code = stdout.channel.recv_exit_status()
    return code, out, err


def _run_root(client, script: str, *, target: RemoteTarget, timeout: int):
    """以 root 执行一段脚本：root 直接 bash -c，非 root 用一次 sudo 包住整段。"""
    if target.username == "root":
        return _run(client, "bash -c " + shlex.quote(script), timeout=timeout)
    if target.sudo_password:
        cmd = "sudo -S -p '' bash -c " + shlex.quote(script)
        return _run(client, cmd, timeout=timeout, sudo_password=target.sudo_password)
    cmd = "sudo -n bash -c " + shlex.quote(script)
    return _run(client, cmd, timeout=timeout)


def _tail(text: str, limit: int = 400) -> str:
    value = (text or "").strip()
    return value[-limit:]


def bundle_mode(bundle: bytes) -> str:
    """部署包类型：含 `ywprobe-runtime-*.tar.gz` 即便携运行时，否则原生二进制。"""
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tar:
            for name in tar.getnames():
                if name.startswith("ywprobe-runtime-") and name.endswith(".tar.gz"):
                    return "runtime"
    except (tarfile.TarError, OSError):
        pass
    return "native"


UNINSTALL_SCRIPT = r"""
set +e
systemctl disable --now ywprobe >/dev/null 2>&1
systemctl stop ywprobe >/dev/null 2>&1
rm -f /etc/systemd/system/ywprobe.service
systemctl daemon-reload >/dev/null 2>&1
systemctl reset-failed ywprobe >/dev/null 2>&1
rm -f /usr/local/bin/ywprobe
rm -rf /opt/ywprobe /etc/ywprobe /var/lib/ywprobe
echo YWPROBE_UNINSTALLED
"""


def uninstall_one(target: RemoteTarget) -> dict:
    """远程卸载（吊销时调用）：停服务、删 unit/程序/配置/缓冲。

    返回结构化结果，不回传任何凭据；失败时 stage 指明卡在哪一步。
    """
    result = {
        "probe_id": target.probe_id, "public_id": target.public_id,
        "host": target.host, "ok": False, "stage": "connect",
        "exit_code": None, "message": "", "output": "",
    }
    client = None
    try:
        client = _connect(target)
        result["stage"] = "uninstall"
        code, out, err = _run_root(
            client, UNINSTALL_SCRIPT, target=target,
            timeout=min(target.timeout_s, UNINSTALL_TIMEOUT_S))
        text = ((out or "") + (err or "")).strip()
        result["output"] = _tail(text, 800)
        result["exit_code"] = code
        result["ok"] = code == 0 and "YWPROBE_UNINSTALLED" in (out or "")
        result["message"] = "已卸载服务器上的探针" if result["ok"] else f"卸载失败：{_tail(err or out)}"
        result["stage"] = "done"
        return result
    except Exception as exc:  # noqa: BLE001 —— 单台失败返回给页面
        result["message"] = f"{type(exc).__name__}: {_tail(str(exc), 300)}"
        return result
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


def install_one(target: RemoteTarget, bundle: bytes, *, selftest: bool = False) -> dict:
    """单台安装；返回不含任何密钥/令牌的结构化结果。

    selftest=True 时安装完成后额外执行 `ywprobe --once`，把采集/上报的真实
    输出（含异常 traceback）一并返回，便于在页面直接定位“在线但无指标”。
    """
    result = {
        "probe_id": target.probe_id,
        "public_id": target.public_id,
        "host": target.host,
        "ok": False,
        "stage": "connect",
        "exit_code": None,
        "message": "",
        "check_output": "",
    }
    client = None
    remote_dir = f"/tmp/ywprobe-install-{target.probe_id}"
    try:
        client = _connect(target)
        sftp = client.open_sftp()
        try:
            try:
                sftp.mkdir(remote_dir)
            except OSError:
                pass
            remote_tar = f"{remote_dir}/bundle.tar.gz"
            sftp.putfo(io.BytesIO(bundle), remote_tar)
        finally:
            sftp.close()

        result["stage"] = "extract"
        code, out, err = _run(
            client, f"tar -xzf {shlex.quote(remote_tar)} -C {shlex.quote(remote_dir)}",
            timeout=target.timeout_s)
        if code != 0:
            result.update(exit_code=code, message=f"解压失败：{_tail(err or out)}")
            return result

        # 顺序很关键：install.sh 首次安装时会写入 `--config` 指定的配置；
        # 必须先把平台下发的 probe.yaml 交给它，否则它会先落样例配置，
        # 后续 overwrite_config=False 时平台地址永远不生效。
        result["stage"] = "install"
        bundle_config = f"{remote_dir}/probe.yaml"
        mode = bundle_mode(bundle)
        if mode == "runtime":
            artifact_arg = (
                f"--runtime {shlex.quote(f'{remote_dir}/ywprobe-runtime-{target.arch}.tar.gz')}")
        else:
            artifact_arg = f"--binary {shlex.quote(f'{remote_dir}/ywprobe-{target.arch}')}"
        code, out, err = _run_root(
            client,
            f"bash {shlex.quote(remote_dir + '/packaging/install.sh')} "
            f"{artifact_arg} --config {shlex.quote(bundle_config)}",
            target=target, timeout=target.timeout_s)
        if code != 0:
            result.update(exit_code=code, message=f"安装脚本失败：{_tail(err or out)}")
            return result

        if target.overwrite_config:
            # 目标机已有配置时，install.sh 会保留旧文件；显式覆盖才替换。
            result["stage"] = "config"
            config_script = (
                "install -d -m 0755 /etc/ywprobe; "
                f"install -m 0640 -o ywprobe -g ywprobe "
                f"{shlex.quote(bundle_config)} /etc/ywprobe/probe.yaml"
            )
            code, out, err = _run_root(
                client, config_script, target=target, timeout=60)
            if code != 0:
                result.update(exit_code=code, message=f"写入配置失败：{_tail(err or out)}")
                return result

        # sudo 可能不存在（精简镜像），回退 runuser；脚本内已是 root。
        def probe_as_user(args: str) -> str:
            return (
                "if command -v sudo >/dev/null 2>&1; then "
                f"sudo -u ywprobe /usr/local/bin/ywprobe {args}"
                "; else runuser -u ywprobe -- /usr/local/bin/ywprobe "
                f"{args}; fi"
            )

        if target.token:
            result["stage"] = "register"
            code, out, err = _run_root(
                client,
                f"printf '%s\\n' {shlex.quote(target.token)} | "
                + probe_as_user("--register"),
                target=target, timeout=60)
            if code != 0:
                # 重装/升级：/var/lib/ywprobe/credential 还在时，服务仍能用原身份工作；
                # 注册失败（令牌过期/已消费等）不应把已装好的探针判成失败。
                _c, cred_out, _e = _run_root(
                    client,
                    "test -s /var/lib/ywprobe/credential && echo HAS_CRED || echo NO_CRED",
                    target=target, timeout=15)
                if "HAS_CRED" not in (cred_out or ""):
                    result.update(
                        exit_code=code,
                        message=f"注册失败（平台地址 {target.platform_base_url}）：{_tail(err or out)}")
                    return result
                result["register_warning"] = _tail(err or out, 300)
                result["reused_identity"] = True

        result["stage"] = "start"
        code, out, err = _run_root(
            client, "systemctl restart ywprobe", target=target, timeout=60)
        if code != 0:
            result.update(exit_code=code, message=f"启动失败：{_tail(err or out)}")
            return result

        result["stage"] = "check"
        code, out, err = _run_root(
            client, probe_as_user("--check"), target=target, timeout=30)
        result["check_output"] = _tail(out or err, 800)
        selftest_code: int | None = None
        if selftest:
            result["stage"] = "selftest"
            once_code, once_out, once_err = _run_root(
                client, probe_as_user("--once"), target=target, timeout=60)
            selftest_code = once_code
            result["selftest_exit_code"] = once_code
            result["selftest_output"] = _tail(
                (once_out or "") + (once_err or ""), 1500)
        # --check 只验连通性；--once 才真正跑一轮采集，采集失败必须让页面看到
        ok = code == 0 and (selftest_code in (None, 0))
        result["ok"] = ok
        result["exit_code"] = code if selftest_code in (None, 0) else selftest_code
        if ok:
            result["message"] = (
                "安装完成，探针已重启并沿用原有身份（注册令牌未使用）"
                if result.get("reused_identity") else "安装并注册成功，探针已重启"
            )
        elif code != 0:
            result["message"] = "自检未通过（服务可能仍在缓冲）"
        else:
            result["message"] = "已安装并重启，但采集自检失败（采集异常，见下方输出）"
        result["stage"] = "done"
        return result
    except Exception as exc:  # noqa: BLE001 —— 单台失败要返回给页面
        result["message"] = f"{type(exc).__name__}: {_tail(str(exc), 300)}"
        return result
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


def install_many(targets: list[RemoteTarget], *, concurrency: int = MAX_CONCURRENCY) -> list[dict]:
    """并发安装；部署包按 (arch, base_url, environment) 复用，避免重复打包。"""
    bundles: dict[tuple[str, str, str], bytes] = {}
    for t in targets:
        key = (t.arch, t.platform_base_url, t.environment)
        if key not in bundles:
            bundles[key] = build_bundle(BundleSpec(
                arch=t.arch, platform_base_url=t.platform_base_url,
                environment=t.environment))
    workers = max(1, min(int(concurrency), MAX_CONCURRENCY, len(targets)))
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(install_one, t, bundles[(t.arch, t.platform_base_url, t.environment)]): t
            for t in targets
        }
        for future in as_completed(futures):
            target = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001
                results.append({
                    "probe_id": target.probe_id, "public_id": target.public_id,
                    "host": target.host, "ok": False, "stage": "unknown",
                    "exit_code": None,
                    "message": f"{type(exc).__name__}: {_tail(str(exc), 300)}",
                    "check_output": "",
                })
    results.sort(key=lambda r: r["probe_id"])
    return results


def validate_host(host: str) -> str:
    value = (host or "").strip()
    if not value or len(value) > 255:
        raise ValueError("host 不能为空")
    try:
        socket.getaddrinfo(value, None)
    except OSError as exc:
        raise ValueError(f"host 无法解析：{value}") from exc
    return value
