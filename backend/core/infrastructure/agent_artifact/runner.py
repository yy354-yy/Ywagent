"""受控 Python 沙箱子进程执行器（Item68）。

安全基线：
- 不在宿主进程 exec 模型代码；每次执行启动独立子进程（`python -I <worker> <script>`）；
- 每任务独立临时目录（脚本/临时文件/产物/输出日志全部隔离），结束清理；
- 子进程环境变量白名单重建，不继承 DB/Redis/JWT/MinIO 等敏感变量；
- 默认超时 120s、硬上限 300s（环境变量可配）；并发上限 1-2；
- Windows 用 Job Object（挂进程树 + 内存/CPU 限制 + 超时 TerminateJobObject），
  失败回退 psutil/taskkill；Linux 用新会话 + setrlimit(RLIMIT_AS/RLIMIT_CPU) +
  killpg(SIGKILL) 强杀整个进程组；
- 产物只收集白名单扩展名，经 collector 校验大小/数量/路径安全后返回内存字节；
- 不使用 shell=True；stdout/stderr 写任务目录文件并只回传尾部有限长度。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .collector import ArtifactData, ArtifactLimits, collect_artifacts

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 120.0
MAX_TIMEOUT_S = 300.0
HARD_MAX_TIMEOUT_S = 300.0
DEFAULT_MEMORY_MB = 512
MAX_MEMORY_MB = 4096
DEFAULT_MAX_CONCURRENCY = 1
MAX_CONCURRENCY_HARD = 2
MAX_SCRIPT_BYTES = 200 * 1024
MAX_OUTPUT_CHARS = 8 * 1024
_WORKER_PATH = Path(__file__).with_name("sandbox_worker.py")
_RUNNER_DIR = ".runner"
_TMP_DIR = ".tmp"


class SandboxError(RuntimeError):
    """执行器基础设施错误（启动失败/目录创建失败等）。"""


@dataclass(frozen=True)
class SandboxSettings:
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_timeout_s: float = MAX_TIMEOUT_S
    memory_mb: int = DEFAULT_MEMORY_MB
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    limits: ArtifactLimits = ArtifactLimits()

    @classmethod
    def from_env(cls) -> "SandboxSettings":
        def _float(name: str, default: float, low: float, high: float) -> float:
            raw = os.environ.get(name)
            if not raw:
                return default
            try:
                value = float(raw)
            except (TypeError, ValueError):
                return default
            if value <= 0:
                return default
            return max(low, min(value, high))

        def _int(name: str, default: int, low: int, high: int) -> int:
            raw = os.environ.get(name)
            if not raw:
                return default
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return default
            if value <= 0:
                return default
            return max(low, min(value, high))

        max_timeout = _float("OPS_AGENT_PY_MAX_TIMEOUT_S", MAX_TIMEOUT_S, 1.0,
                             HARD_MAX_TIMEOUT_S)
        timeout = _float("OPS_AGENT_PY_TIMEOUT_S", DEFAULT_TIMEOUT_S, 1.0,
                         max_timeout)
        return cls(
            timeout_s=timeout,
            max_timeout_s=max_timeout,
            memory_mb=_int("OPS_AGENT_PY_MEMORY_MB", DEFAULT_MEMORY_MB, 64,
                           MAX_MEMORY_MB),
            max_concurrency=_int(
                "OPS_AGENT_PY_MAX_CONCURRENCY", DEFAULT_MAX_CONCURRENCY, 1,
                MAX_CONCURRENCY_HARD),
            limits=ArtifactLimits.from_env(),
        )

    def effective_timeout(self, requested: float | None = None) -> float:
        value = self.timeout_s if requested is None else requested
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = self.timeout_s
        if value <= 0:
            value = self.timeout_s
        return max(1.0, min(value, self.max_timeout_s, HARD_MAX_TIMEOUT_S))


@dataclass
class ExecutionResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int
    artifacts: list[ArtifactData]
    workdir_cleaned: bool
    error_reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.error_reason is None


def _read_tail(path: Path, limit: int = MAX_OUTPUT_CHARS) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            if size > limit:
                handle.seek(size - limit)
            data = handle.read(limit)
        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _minimal_path() -> str:
    if sys.platform == "win32":
        parts = [str(Path(sys.executable).parent)]
        system_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR")
        if system_root:
            parts.append(os.path.join(system_root, "System32"))
            parts.append(system_root)
        return os.pathsep.join(parts)
    return os.pathsep.join(
        p for p in (str(Path(sys.executable).parent), "/usr/local/bin", "/usr/bin", "/bin")
        if os.path.isdir(p))


def _detect_cjk_font() -> str | None:
    """发现可用的中文字体文件路径（只给沙箱传路径，不传任何 OPS_* 配置）。"""
    configured = os.environ.get("OPS_AGENT_CJK_FONT")
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    if sys.platform == "win32":
        fonts_dir = os.path.join(
            os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT") or r"C:\Windows",
            "Fonts")
        candidates.extend([
            os.path.join(fonts_dir, "msyh.ttc"),
            os.path.join(fonts_dir, "msyhbd.ttc"),
            os.path.join(fonts_dir, "simhei.ttf"),
            os.path.join(fonts_dir, "simsun.ttc"),
        ])
    else:
        candidates.extend([
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ])
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def build_sandbox_env(workdir: str, tmpdir: str) -> dict[str, str]:
    """重建干净环境变量：只保留运行 Python/字体/绘图必需项，绝不透传密钥。"""
    env: dict[str, str] = {
        "PATH": _minimal_path(),
        "HOME": workdir,
        "USERPROFILE": workdir,
        "TEMP": tmpdir,
        "TMP": tmpdir,
        "TMPDIR": tmpdir,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": os.path.join(tmpdir, "matplotlib"),
        # OpenBLAS 默认按宿主逻辑核数创建线程，沙箱 Job Object 下会因线程栈/内存
        # 预留在导入 numpy/matplotlib 时随机失败（OpenBLAS error: Memory allocation）。
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "BLIS_NUM_THREADS": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        # 精确的沙箱约定键名（不使用宽泛 AGENT_* 透传）
        "AGENT_OUTPUT_DIR": workdir,
        "AGENT_INPUT_DIR": os.path.join(workdir, _RUNNER_DIR, "input"),
    }
    font = _detect_cjk_font()
    if font:
        env["AGENT_CJK_FONT"] = font
    if sys.platform == "win32":
        # Windows Python 启动依赖系统目录（SYSTEMROOT/WINDIR），仅白名单复制
        for key in (
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "OS",
        ):
            value = os.environ.get(key)
            if value:
                env[key] = value
    return env


# ---- Windows Job Object -----------------------------------------------------

_JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9


def _create_windows_job(
    process: subprocess.Popen[bytes], memory_bytes: int, cpu_seconds: float,
) -> Any:
    """创建并绑定 Job Object；失败返回 None（由调用方回退进程树强杀）。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimit),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimit()
        flags = (_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                 | _JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION)
        if memory_bytes > 0:
            flags |= _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info.ProcessMemoryLimit = int(memory_bytes)
        if cpu_seconds > 0:
            flags |= _JOB_OBJECT_LIMIT_JOB_TIME
            info.BasicLimitInformation.PerJobUserTimeLimit = int(
                max(1.0, cpu_seconds) * 10_000_000)
        info.BasicLimitInformation.LimitFlags = flags
        ok = kernel32.SetInformationJobObject(
            job, _JobObjectExtendedLimitInformation, ctypes.byref(info),
            ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None
        handle = getattr(process, "_handle", None)
        if handle is None:
            kernel32.CloseHandle(job)
            return None
        if not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(handle))):
            kernel32.CloseHandle(job)
            return None
        return (kernel32, job)
    except Exception:  # noqa: BLE001 —— Job Object 不可用时回退 psutil/taskkill
        logger.debug("create windows job failed, fallback to tree kill", exc_info=True)
        return None


def _terminate_windows_job(job_info: Any) -> None:
    kernel32, job = job_info
    try:
        kernel32.TerminateJobObject(job, 1)
    except Exception:  # noqa: BLE001
        logger.warning("TerminateJobObject failed", exc_info=True)


def _close_windows_job(job_info: Any) -> None:
    try:
        kernel32, job = job_info
        kernel32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _psutil_kill_tree(pid: int) -> bool:
    try:
        import psutil

        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.kill()
            except psutil.Error:
                pass
        try:
            parent.kill()
        except psutil.Error:
            pass
        try:
            psutil.wait_procs([parent, *children], timeout=3)
        except Exception:  # noqa: BLE001
            pass
        return True
    except Exception:  # noqa: BLE001
        return False


def _taskkill_tree(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            check=False,
        )
    except Exception:  # noqa: BLE001
        logger.warning("taskkill process tree failed pid=%s", pid, exc_info=True)


def _kill_tree(process: subprocess.Popen[bytes], job_info: Any) -> None:
    if sys.platform == "win32":
        if job_info is not None:
            _terminate_windows_job(job_info)
        if process.poll() is None:
            if not _psutil_kill_tree(process.pid):
                _taskkill_tree(process.pid)
    else:
        try:
            os.killpg(process.pid, 9)  # SIGKILL 整个进程组
        except (ProcessLookupError, PermissionError):
            try:
                process.kill()
            except OSError:
                pass
    try:
        process.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def _posix_preexec(memory_bytes: int, cpu_seconds: float):
    def _apply() -> None:
        try:
            import resource

            if memory_bytes > 0:
                resource.setrlimit(
                    resource.RLIMIT_AS, (memory_bytes, memory_bytes))
            if cpu_seconds > 0:
                cpu = max(1, int(cpu_seconds) + 1)
                resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        except Exception:  # noqa: BLE001 —— rlimit 不可用不阻断执行
            pass

    return _apply


class SandboxRunner:
    """受控 Python 脚本执行器（并发上限 1-2，进程树强杀，产物收集+清理）。"""

    def __init__(self, settings: SandboxSettings | None = None) -> None:
        self.settings = settings or SandboxSettings.from_env()
        self._semaphore = threading.BoundedSemaphore(
            max(1, min(self.settings.max_concurrency, MAX_CONCURRENCY_HARD)))

    def run(
        self, script: str, *, timeout_s: float | None = None,
        limits: ArtifactLimits | None = None,
    ) -> ExecutionResult:
        if not isinstance(script, str) or not script.strip():
            raise SandboxError("script_empty")
        if len(script.encode("utf-8")) > MAX_SCRIPT_BYTES:
            raise SandboxError("script_too_large")
        with self._semaphore:
            return self._run(script, timeout_s=timeout_s, limits=limits)

    def _run(
        self, script: str, *, timeout_s: float | None,
        limits: ArtifactLimits | None,
    ) -> ExecutionResult:
        timeout = self.settings.effective_timeout(timeout_s)
        artifact_limits = limits or self.settings.limits
        root = os.environ.get("OPS_AGENT_PY_WORKSPACE_ROOT") or os.path.join(
            tempfile.gettempdir(), "yw-agent-artifacts")
        os.makedirs(root, exist_ok=True)
        workdir = tempfile.mkdtemp(prefix="task-", dir=root)
        runner_dir = os.path.join(workdir, _RUNNER_DIR)
        tmpdir = os.path.join(workdir, _TMP_DIR)
        input_dir = os.path.join(runner_dir, "input")
        os.makedirs(runner_dir, exist_ok=True)
        os.makedirs(tmpdir, exist_ok=True)
        os.makedirs(input_dir, exist_ok=True)
        Path(input_dir, "data.json").write_text("{}", encoding="utf-8")
        script_path = os.path.join(runner_dir, "main.py")
        stdout_path = os.path.join(runner_dir, "stdout.log")
        stderr_path = os.path.join(runner_dir, "stderr.log")
        Path(script_path).write_text(script, encoding="utf-8")

        env = build_sandbox_env(workdir, tmpdir)
        command = [sys.executable, "-I", str(_WORKER_PATH), script_path]
        started = time.monotonic()
        process: subprocess.Popen[bytes] | None = None
        job_info: Any = None
        timed_out = False
        exit_code: int | None = None
        error_reason: str | None = None
        artifacts: list[ArtifactData] = []
        cleaned = False
        try:
            with open(stdout_path, "wb") as out_handle, \
                    open(stderr_path, "wb") as err_handle:
                popen_kwargs: dict[str, Any] = {
                    "cwd": workdir,
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": out_handle,
                    "stderr": err_handle,
                    "shell": False,
                    "close_fds": True,
                }
                if sys.platform == "win32":
                    popen_kwargs["creationflags"] = getattr(
                        subprocess, "CREATE_NO_WINDOW", 0)
                else:
                    popen_kwargs["start_new_session"] = True
                    popen_kwargs["preexec_fn"] = _posix_preexec(
                        self.settings.memory_mb * 1024 * 1024, timeout)
                process = subprocess.Popen(command, **popen_kwargs)
                if sys.platform == "win32":
                    job_info = _create_windows_job(
                        process, self.settings.memory_mb * 1024 * 1024, timeout)
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    error_reason = "timeout"
                    _kill_tree(process, job_info)
                    exit_code = process.poll()
                    if exit_code is None:
                        exit_code = -9
                try:
                    artifacts = collect_artifacts(
                        workdir, artifact_limits,
                        internal_prefix=_RUNNER_DIR + os.sep)
                except Exception as exc:  # noqa: BLE001 —— 收集失败按结构化错误回传
                    artifacts = []
                    error_reason = getattr(exc, "reason", type(exc).__name__)
                    stderr_tail = _read_tail(Path(stderr_path))
                    stderr_tail = (stderr_tail + "\n" +
                                   f"artifact_collection_error: {exc}").strip()
                    Path(stderr_path).write_text(stderr_tail, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            error_reason = error_reason or type(exc).__name__
            logger.warning("sandbox run failed", exc_info=True)
            if process is not None:
                _kill_tree(process, job_info)
            raise SandboxError(f"sandbox_run_failed: {type(exc).__name__}") from exc
        finally:
            if job_info is not None:
                _close_windows_job(job_info)
            duration_ms = int((time.monotonic() - started) * 1000)
            stdout = _read_tail(Path(stdout_path))
            stderr = _read_tail(Path(stderr_path))
            try:
                shutil.rmtree(workdir, ignore_errors=False)
                cleaned = not os.path.exists(workdir)
            except Exception:  # noqa: BLE001
                logger.warning("cleanup sandbox workdir failed: %s", workdir,
                               exc_info=True)
                shutil.rmtree(workdir, ignore_errors=True)
                cleaned = not os.path.exists(workdir)

        return ExecutionResult(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            duration_ms=duration_ms,
            artifacts=artifacts,
            workdir_cleaned=cleaned,
            error_reason=error_reason,
        )


_default_runner: SandboxRunner | None = None
_default_lock = threading.Lock()


def get_default_runner() -> SandboxRunner:
    global _default_runner
    with _default_lock:
        if _default_runner is None:
            _default_runner = SandboxRunner()
        return _default_runner


def run_python_script(
    script: str, *, timeout_s: float | None = None,
    limits: ArtifactLimits | None = None,
    settings: SandboxSettings | None = None,
) -> ExecutionResult:
    """便捷入口：未显式传 settings 时复用进程级默认 Runner（共享并发信号量）。"""
    runner = SandboxRunner(settings) if settings is not None else get_default_runner()
    return runner.run(script, timeout_s=timeout_s, limits=limits)
