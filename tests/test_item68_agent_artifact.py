"""Item68 受控 Python 文件生成工具后端单测。

覆盖：独立执行器（成功/超时/强杀/环境隔离/临时目录清理/并发与超时钳制）、
产物收集（白名单/数量大小上限/重复与路径安全）、Service（落库/MinIO/关联/鉴权下载/
临时签名/失败与超时回传 stderr）、智能体循环（stderr 回传重试/最大轮次/最终消息与
files.ready 事件/Markdown 链接；Item69 失败不发 file.failed 见新测试）、决策路由、ToolExecutor run_id 关联、
API 鉴权下载与签名参数、迁移链 head。
"""

from __future__ import annotations

import json
import os
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.infrastructure.agent_artifact import (
    ALLOWED_EXTENSIONS,
    ArtifactCollectionError,
    ArtifactData,
    ArtifactLimits,
    ExecutionResult,
    SandboxRunner,
    SandboxSettings,
    build_sandbox_env,
    collect_artifacts,
)

# ---------------------------------------------------------------------------
# 1. 产物收集
# ---------------------------------------------------------------------------


def _valid_docx_bytes() -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


def _valid_png_bytes() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (255, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


def test_collector_whitelist_and_limits(tmp_path):
    (tmp_path / "报告.docx").write_bytes(_valid_docx_bytes())
    (tmp_path / "chart.png").write_bytes(_valid_png_bytes())
    (tmp_path / "skip.exe").write_bytes(b"bad")
    (tmp_path / ".hidden.txt").write_bytes(b"hidden")
    nested = tmp_path / ".runner"
    nested.mkdir()
    (nested / "main.py").write_text("print(1)", encoding="utf-8")
    items = collect_artifacts(str(tmp_path), ArtifactLimits())
    assert [a.filename for a in items] == ["chart.png", "报告.docx"]
    assert {a.extension for a in items} == {".png", ".docx"}
    assert all(a.sha256 and a.data for a in items)

    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path), ArtifactLimits(max_files=1))
    assert ei.value.reason == "too_many_files"
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path), ArtifactLimits(max_file_bytes=2))
    assert ei.value.reason == "file_too_large"
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path), ArtifactLimits(max_total_bytes=4))
    assert ei.value.reason == "total_too_large"


def test_collector_duplicate_names_and_extension_whitelist(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "same.txt").write_text("a", encoding="utf-8")
    (tmp_path / "b" / "same.txt").write_text("b", encoding="utf-8")
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path))
    assert ei.value.reason == "duplicate_filename"
    assert set(ALLOWED_EXTENSIONS) == {
        ".docx", ".pptx", ".xlsx", ".csv", ".pdf", ".png", ".jpg", ".jpeg",
        ".md", ".txt"}


def test_collector_limits_env_clamped(monkeypatch):
    monkeypatch.setenv("OPS_AGENT_ARTIFACT_MAX_FILES", "9999")
    monkeypatch.setenv("OPS_AGENT_ARTIFACT_MAX_FILE_BYTES", "abc")
    limits = ArtifactLimits.from_env()
    assert limits.max_files == 100
    assert limits.max_file_bytes == 20 * 1024 * 1024


def test_collector_rejects_invalid_content_and_unsafe_names(tmp_path):
    (tmp_path / "fake.docx").write_bytes(b"not a zip")
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path))
    assert ei.value.reason == "invalid_ooxml"
    (tmp_path / "fake.docx").unlink()
    (tmp_path / "fake.png").write_bytes(b"not a png")
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path))
    assert ei.value.reason == "invalid_image"
    (tmp_path / "fake.png").unlink()
    (tmp_path / "bad.pdf").write_bytes(b"not pdf")
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path))
    assert ei.value.reason == "invalid_pdf"
    (tmp_path / "bad.pdf").unlink()
    from backend.core.infrastructure.agent_artifact.collector import _safe_filename

    with pytest.raises(ArtifactCollectionError) as ei:
        _safe_filename("CON.txt")
    assert ei.value.reason == "reserved_filename"
    for bad_name in ("trail.txt ", "trail.", "a:b.txt", "line\nbreak.txt"):
        with pytest.raises(ArtifactCollectionError) as ei:
            _safe_filename(bad_name)
        assert ei.value.reason == "invalid_filename"

    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("word/vbaProject.bin", b"macro")
    (tmp_path / "macro.docx").write_bytes(buf.getvalue())
    with pytest.raises(ArtifactCollectionError) as ei:
        collect_artifacts(str(tmp_path))
    assert ei.value.reason == "ooxml_macro_or_ole"


def test_sanitize_error_tail_redacts_secrets():
    from backend.core.infrastructure.agent_artifact.sanitize import sanitize_text

    text = ("password=hunter2 token: abcdef123456 Authorization: Bearer "
            "abcdefghijklmnop sk-abcdef123456 postgresql://u:p@host/db\x07")
    out = sanitize_text(text, 200)
    assert "hunter2" not in out and "abcdef123456" not in out
    assert "sk-abcdef123456" not in out and "u:p@" not in out
    assert "\x07" not in out


# ---------------------------------------------------------------------------
# 2. 沙箱执行器
# ---------------------------------------------------------------------------


def test_runner_success_env_isolation_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_AGENT_PY_WORKSPACE_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("OPS_DB_PASSWORD", "super-secret")
    monkeypatch.setenv("OPS_JWT_SECRET", "jwt-secret")
    runner = SandboxRunner(SandboxSettings.from_env())
    script = (
        "import os, pathlib\n"
        "pathlib.Path('hello.txt').write_text('ok', encoding='utf-8')\n"
        "print('DB=' + str(os.environ.get('OPS_DB_PASSWORD')))\n"
        "print('JWT=' + str(os.environ.get('OPS_JWT_SECRET')))\n"
        "print('OPS_KEYS=' + ','.join(k for k in os.environ if k.startswith('OPS_')))\n"
        "print('OUT=' + str(os.environ.get('AGENT_OUTPUT_DIR')))\n"
        "print('IN=' + str(os.environ.get('AGENT_INPUT_DIR')))\n"
        "print('FONT=' + str(os.environ.get('AGENT_CJK_FONT')))\n"
    )
    result = runner.run(script)
    assert result.ok and result.exit_code == 0 and result.timed_out is False
    assert [a.filename for a in result.artifacts] == ["hello.txt"]
    assert result.artifacts[0].data == b"ok"
    assert "DB=None" in result.stdout and "JWT=None" in result.stdout
    assert "OPS_KEYS=\n" in result.stdout or "OPS_KEYS=\r\n" in result.stdout
    assert "OUT=" in result.stdout and "IN=" in result.stdout
    assert "FONT=" in result.stdout
    assert result.workdir_cleaned is True
    assert not list((tmp_path / "root").iterdir())


def test_build_sandbox_env_drops_secrets():
    env = build_sandbox_env("C:/work", "C:/tmp")
    assert env["HOME"] == "C:/work" and env["TEMP"] == "C:/tmp"
    assert not any(k.startswith(("OPS_", "DB_", "JWT_", "AWS_")) for k in env)
    assert "PYTHONPATH" not in env


def test_runner_timeout_force_kill_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_AGENT_PY_WORKSPACE_ROOT", str(tmp_path))
    runner = SandboxRunner(SandboxSettings(timeout_s=1.0, max_timeout_s=5.0))
    started = time.monotonic()
    result = runner.run("import time\ntime.sleep(30)\n", timeout_s=1)
    elapsed = time.monotonic() - started
    assert result.timed_out is True
    assert result.ok is False
    assert result.error_reason == "timeout"
    assert elapsed < 10
    assert result.workdir_cleaned is True
    assert not list(tmp_path.iterdir())


def test_runner_script_error_returns_stderr(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_AGENT_PY_WORKSPACE_ROOT", str(tmp_path))
    runner = SandboxRunner(SandboxSettings())
    result = runner.run("raise ValueError('boom-xyz')\n")
    assert result.ok is False and result.exit_code != 0
    assert "ValueError: boom-xyz" in result.stderr
    assert result.workdir_cleaned is True


def test_runner_timeout_and_concurrency_clamped(monkeypatch):
    monkeypatch.setenv("OPS_AGENT_PY_TIMEOUT_S", "9999")
    monkeypatch.setenv("OPS_AGENT_PY_MAX_TIMEOUT_S", "9999")
    monkeypatch.setenv("OPS_AGENT_PY_MAX_CONCURRENCY", "99")
    monkeypatch.setenv("OPS_AGENT_PY_MEMORY_MB", "999999")
    settings = SandboxSettings.from_env()
    assert settings.max_timeout_s == 300
    assert settings.timeout_s == 300
    assert settings.max_concurrency == 2
    assert settings.memory_mb <= 4096
    assert settings.effective_timeout(9999) == 300
    assert settings.effective_timeout(-1) == settings.timeout_s


def test_runner_process_tree_kill_branches(monkeypatch):
    from backend.core.infrastructure.agent_artifact import runner as mod

    killed: list[str] = []

    class FakeProc:
        pid = 4321

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            killed.append("kill")

    fake_proc = FakeProc()
    # Windows 失败兜底：psutil 优先，失败再 taskkill
    monkeypatch.setattr(mod.sys, "platform", "win32")
    monkeypatch.setattr(mod.os, "name", "nt")
    monkeypatch.setattr(mod, "_terminate_windows_job", lambda info: 1)
    monkeypatch.setattr(mod, "_psutil_kill_tree", lambda pid: True)
    monkeypatch.setattr(mod, "_taskkill_tree", lambda pid: killed.append("taskkill"))
    mod._kill_tree(fake_proc, {"job": None})
    assert "kill" not in killed

    monkeypatch.setattr(mod, "_psutil_kill_tree", lambda pid: False)
    mod._kill_tree(fake_proc, {"job": None})
    assert "taskkill" in killed

    # POSIX：killpg(pid, 9)
    pg: list[tuple[int, int]] = []
    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod.os, "killpg", lambda pid, sig: pg.append((pid, sig)),
                        raising=False)
    mod._kill_tree(fake_proc, None)
    assert pg == [(4321, 9)]


def test_posix_preexec_exists_and_applies_limits():
    from backend.core.infrastructure.agent_artifact import runner as mod

    fn = mod._posix_preexec(64 * 1024 * 1024, 2.0)
    assert callable(fn)
    if os.name != "nt":
        fn()  # 不应抛出


# ---------------------------------------------------------------------------
# 3. Service（存储/DB/关联/鉴权）
# ---------------------------------------------------------------------------


class FakeStore:
    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.urls: list[tuple[str, int]] = []
        self.removed: list[str] = []
        self.fail_put = False

    def put_bytes(self, key, data, content_type="application/octet-stream"):
        if self.fail_put:
            raise OSError("minio down")
        self.objects[key] = (bytes(data), content_type)

    def get_bytes(self, key):
        return self.objects[key][0]

    def remove_object(self, key):
        self.removed.append(key)
        self.objects.pop(key, None)

    def presigned_get_url(self, key, expires_seconds=300):
        self.urls.append((key, expires_seconds))
        return f"http://minio.local/agent-artifacts/{key}?X-Amz-Expires={expires_seconds}"


class FakeRunner:
    def __init__(self, result: ExecutionResult):
        self.result = result
        self.calls: list[tuple[str, float | None]] = []

    def run(self, script, *, timeout_s=None):
        self.calls.append((script, timeout_s))
        return self.result


class FakeResultProxy:
    def __init__(self, first_row=None, scalar=None):
        self._first = first_row
        self._scalar = scalar

    def first(self):
        return self._first

    def scalar_one_or_none(self):
        return self._scalar


class FakeSession:
    def __init__(self, rows: list | None = None):
        self.rows = rows if rows is not None else []
        self._next = 1
        self.fail_flush = False
        self.messages = {("m-public",): (77, 9)}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def begin(self):
        return nullcontext()

    def add(self, row):
        if row not in self.rows:
            self.rows.append(row)

    def flush(self):
        if self.fail_flush:
            raise RuntimeError("db down")
        for row in self.rows:
            if getattr(row, "artifact_id", None) is None:
                row.artifact_id = self._next
                self._next += 1

    def execute(self, stmt, params=None):
        text_stmt = str(stmt)
        compiled = None
        try:
            compiled = stmt.compile()
        except Exception:  # noqa: BLE001
            compiled = None
        bound = dict(getattr(compiled, "params", {}) or {})
        if params:
            bound.update(params)
        if "FROM agent_run" in text_stmt:
            return FakeResultProxy(first_row=(5, 6))
        if "FROM message" in text_stmt:
            return FakeResultProxy(first_row=(77, 9))
        if "UPDATE agent_artifact" in text_stmt:
            for row in self.rows:
                if "tool_invocation_id" in bound and row.tool_invocation_id is None:
                    if bound.get("run_id_1", row.run_id) == row.run_id:
                        row.tool_invocation_id = bound["tool_invocation_id"]
                if "message_id" in bound and row.message_id is None:
                    if bound.get("run_id_1", row.run_id) == row.run_id:
                        row.message_id = bound["message_id"]
                        row.conversation_id = bound.get("conversation_id", row.conversation_id)
            return FakeResultProxy()
        if "FROM agent_artifact" in text_stmt:
            target = (bound.get("public_id_1") or list(bound.values())[0]
                      if bound else None)
            found = next((r for r in self.rows if r.public_id == target), None)
            return FakeResultProxy(scalar=found)
        return FakeResultProxy()


class FakeSessionMaker:
    def __init__(self, session: FakeSession):
        self.session = session

    def __call__(self):
        return self.session


def _artifact(name="report.docx", data=b"hello"):
    import hashlib

    return ArtifactData(
        filename=name, extension=Path(name).suffix.lower(),
        content_type="application/octet-stream", size=len(data),
        sha256=hashlib.sha256(data).hexdigest(), data=data)


def test_service_generate_success_persist_and_associations():
    from backend.core.modules.agent_artifact.service import AgentArtifactService

    fake_session = FakeSession()
    store = FakeStore()
    runner = FakeRunner(ExecutionResult(
        exit_code=0, stdout="done", stderr="", timed_out=False, duration_ms=12,
        artifacts=[_artifact("report.docx", b"xyz"), _artifact("chart.png", b"png")],
        workdir_cleaned=True))
    svc = AgentArtifactService(
        sessionmaker=FakeSessionMaker(fake_session), store=store, runner=runner)
    out = svc.generate_python({"code": "print(1)", "title": "报告"}, user_id=42, run_id=9)
    assert out["ok"] is True and out["artifact_count"] == 2
    assert [a["name"] for a in out["artifacts"]] == ["report.docx", "chart.png"]
    assert all(a["download_url"].startswith("/api/v1/agent-artifacts/") for a in out["artifacts"])
    assert len(store.objects) == 2
    for key, (data, _ct) in store.objects.items():
        assert key.startswith("agent-artifacts/42/9/")
        assert data in (b"xyz", b"png")
    rows = fake_session.rows
    assert len(rows) == 2
    assert all(r.run_id == 9 and r.conversation_id == 5 and r.user_id == 42 for r in rows)
    assert all(r.bucket == "agent-artifacts" and r.status == "ACTIVE" for r in rows)
    assert rows[0].tool_invocation_id is None

    svc.link_invocation(9, 321)
    assert all(r.tool_invocation_id == 321 for r in rows)
    svc.bind_message(9, "m-public")
    assert all(r.message_id == 77 for r in rows)

    # 下载/签名鉴权
    artifact_id = rows[0].public_id
    row, data = svc.download(artifact_id, 42)
    assert row.public_id == artifact_id and data in (b"xyz", b"png")
    signed = svc.signed_url(artifact_id, 42)
    assert signed["url"].startswith("http://minio.local/") and signed["expires_in"] == 300
    assert store.urls[-1][1] == 300
    with pytest.raises(Exception) as ei:
        svc.download(artifact_id, 99)
    assert getattr(ei.value, "code", "") == "COMMON-0404"
    with pytest.raises(Exception):
        svc.signed_url("missing-id", 42)
    assert "UTF-8''" in svc.content_disposition("巡检 报告.docx")


def test_service_failure_timeout_no_artifacts_and_persist_cleanup():
    from backend.core.modules.agent_artifact.service import AgentArtifactService

    fake_session = FakeSession()
    store = FakeStore()
    fail_runner = FakeRunner(ExecutionResult(
        exit_code=1, stdout="", stderr="ValueError: boom", timed_out=False,
        duration_ms=3, artifacts=[], workdir_cleaned=True))
    svc = AgentArtifactService(
        sessionmaker=FakeSessionMaker(fake_session), store=store, runner=fail_runner)
    out = svc.generate_python({"code": "raise ValueError()"}, user_id=42, run_id=1)
    assert out["ok"] is False and out["artifact_count"] == 0
    assert "boom" in out["stderr"] and out["artifacts"] == []
    assert fake_session.rows == [] and store.objects == {}

    timeout_runner = FakeRunner(ExecutionResult(
        exit_code=None, stdout="", stderr="", timed_out=True, duration_ms=1000,
        artifacts=[], workdir_cleaned=True, error_reason="timeout"))
    svc2 = AgentArtifactService(
        sessionmaker=FakeSessionMaker(fake_session), store=store, runner=timeout_runner)
    out2 = svc2.generate_python({"code": "sleep", "timeout_s": 1}, user_id=42, run_id=1)
    assert out2["ok"] is False and out2["timed_out"] is True
    assert "超时" in out2["message"]

    no_art_runner = FakeRunner(ExecutionResult(
        exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=1,
        artifacts=[], workdir_cleaned=True))
    svc3 = AgentArtifactService(
        sessionmaker=FakeSessionMaker(fake_session), store=store, runner=no_art_runner)
    out3 = svc3.generate_python({"code": "pass"}, user_id=42, run_id=1)
    assert out3["ok"] is False and out3["error_reason"] == "no_artifacts"
    assert "白名单产物" in out3["stderr"]

    # 参数缺失不启动执行器
    assert fail_runner.calls == [("raise ValueError()", None)]
    out4 = svc3.generate_python({}, user_id=42)
    assert out4["ok"] is False and out4["error_reason"] == "missing_code"

    # 存储失败：不留下 DB 行，且清理已上传对象
    ok_runner = FakeRunner(ExecutionResult(
        exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=1,
        artifacts=[_artifact("a.txt", b"a"), _artifact("b.txt", b"b")],
        workdir_cleaned=True))
    store.fail_put = False
    fake_session.fail_flush = True
    svc4 = AgentArtifactService(
        sessionmaker=FakeSessionMaker(fake_session), store=store, runner=ok_runner)
    out5 = svc4.generate_python({"code": "x"}, user_id=42, run_id=1)
    assert out5["ok"] is False and out5["error_reason"] == "artifact_save_failed"
    assert len(store.removed) == 1  # 第一条已上传，flush 失败后清理


# ---------------------------------------------------------------------------
# 4. 智能体循环（写码 → 执行 → stderr 回传重试 → 最大轮次 / 事件 / 链接；Item69 见新测试文件）
# ---------------------------------------------------------------------------


class FakeCodeGateway:
    def __init__(self, outputs: list[str]):
        self.outputs = outputs
        self.calls: list[list[dict]] = []

    async def chat_stream(self, messages, *, route_key=None, max_tokens=None):
        self.calls.append(messages)
        text = self.outputs[min(len(self.calls) - 1, len(self.outputs) - 1)]
        yield text


class FakeArtifactExecutor:
    def __init__(self, responses: list[dict | Exception]):
        self.responses = responses
        self.calls: list[dict] = []

    async def execute(self, name, args, run_token, run_id=None, *, enabled=True):
        self.calls.append({"name": name, "args": args, "run_token": run_token,
                           "run_id": run_id, "enabled": enabled})
        response = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(response, Exception):
            raise response
        return response


def _ok_executor_result(artifacts: list[dict]) -> dict:
    return {
        "status": "OK", "result": {
            "ok": True, "message": "已生成 1 个文件", "exit_code": 0,
            "timed_out": False, "stdout": "", "stderr": "",
            "artifacts": artifacts, "artifact_count": len(artifacts)},
        "summary": "文件生成：已生成 1 个文件", "duration_ms": 20,
    }


def _fail_executor_result(stderr: str, *, timed_out=False) -> dict:
    return {
        "status": "OK", "result": {
            "ok": False, "message": "文件生成超时" if timed_out else "文件生成脚本执行失败",
            "exit_code": None if timed_out else 1, "timed_out": timed_out,
            "stdout": "", "stderr": stderr, "error_reason": "timeout" if timed_out else None,
            "artifacts": [], "artifact_count": 0},
        "summary": "文件生成：失败", "duration_ms": 20,
    }


def _bind_model(monkeypatch, gateway):
    import backend.shared.contracts.contracts as cmod

    monkeypatch.setitem(cmod._contract_impls, "model", gateway)


def test_artifact_node_retries_with_stderr_and_emits_ready(monkeypatch):
    from backend.agent.runtime.graph import ArtifactGenerateNode, RunContext

    gateway = FakeCodeGateway([
        "```python\nprint('first')\n```",
        "修正后：\n```python\nprint('second')\n```",
    ])
    _bind_model(monkeypatch, gateway)
    executor = FakeArtifactExecutor([
        _fail_executor_result("Traceback...\nValueError: bad column"),
        _ok_executor_result([{
            "artifact_id": "art-1", "name": "巡检报告.docx", "filename": "巡检报告.docx",
            "size": 123, "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "download_url": "/api/v1/agent-artifacts/art-1/download"}]),
    ])
    node = ArtifactGenerateNode(executor=executor)
    events: list[tuple[str, dict]] = []
    ctx = RunContext(9, "run-pub", "sess", "AUTO", "ARTIFACT", "生成巡检报告 docx",
                     run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"action": "TOOL_QUERY", "tool": "artifact.python_generate",
                             "params": {"instruction": "生成巡检报告", "title": "巡检报告"}}
    ctx.state["assistant"] = {"tool_enabled": {"artifact.python_generate": True}}
    import anyio

    anyio.run(node.execute, ctx)
    assert len(executor.calls) == 2
    assert executor.calls[0]["run_id"] == 9 and executor.calls[0]["run_token"] == "tok"
    assert "print('second')" in executor.calls[1]["args"]["code"]
    # 第二轮模型确实看到了上一轮 stderr
    assert "ValueError: bad column" in json.dumps(gateway.calls[1], ensure_ascii=False)
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-1"
    event_names = [e[0] for e in events]
    assert "files.ready" in event_names
    ready = next(p for e, p in events if e == "files.ready")
    assert ready["files"][0]["status"] == "READY"
    assert ready["files"][0]["artifact_id"] == "art-1"


def test_artifact_node_max_rounds_failure_and_compose_fallback(monkeypatch):
    from backend.agent.runtime.graph import ArtifactGenerateNode, ComposeNode, RunContext

    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "2")
    gateway = FakeCodeGateway(["```python\nprint(1)\n```"])
    _bind_model(monkeypatch, gateway)
    executor = FakeArtifactExecutor([
        _fail_executor_result("ErrorA"),
        _fail_executor_result("ErrorB", timed_out=True),
    ])
    node = ArtifactGenerateNode(executor=executor)
    events: list[tuple[str, dict]] = []
    ctx = RunContext(11, "run-pub", "sess", "AUTO", "ARTIFACT", "生成表格",
                     run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"action": "TOOL_QUERY", "params": {"instruction": "生成表格"}}
    ctx.state["assistant"] = {"tool_enabled": {"artifact.python_generate": True}}
    import anyio

    anyio.run(node.execute, ctx)
    assert len(executor.calls) == 2
    assert ctx.state["artifacts"] == []
    result = ctx.state["artifact_result"]
    assert result["ok"] is False and result["rounds"] == 2
    assert "超时" in result["error"]
    # Item69：失败不再发射失败卡片事件；最终由 Compose 文字降级。
    assert not any(e == "file.failed" for e, _ in events)
    assert any(e == "text.delta" for e, _ in events)

    # ComposeNode 对最终失败优雅降级为可用文字整理（模型无文字流能力时走确定性说明）
    anyio.run(ComposeNode().execute, ctx)
    assert ctx.state["text"].startswith("好的，我将为你生成")
    assert "我先用文字为你整理" in ctx.state["text"] and "需求要点" in ctx.state["text"]
    assert "文件生成失败" not in ctx.state["text"]
    assert "无法生成" not in ctx.state["text"]
    assert ctx.state["explanation_mode"] == "FALLBACK_SUMMARY"


def test_artifact_node_respects_max_rounds_env_and_missing_code(monkeypatch):
    from backend.agent.runtime.graph import ArtifactGenerateNode, RunContext

    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "99")
    gateway = FakeCodeGateway(["没有代码块"])
    _bind_model(monkeypatch, gateway)
    executor = FakeArtifactExecutor([_fail_executor_result("x")])
    node = ArtifactGenerateNode(executor=executor)
    ctx = RunContext(12, "r", "s", "AUTO", "ARTIFACT", "生成文件", run_token="tok")
    ctx.state["decision"] = {"params": {"instruction": "生成文件"}}
    import anyio

    anyio.run(node.execute, ctx)
    assert len(executor.calls) == 0  # 未产出代码不调用工具
    assert ctx.state["artifact_result"]["ok"] is False
    assert ctx.state["artifact_result"]["rounds"] == 5  # 硬顶 5


def test_compose_success_appends_markdown_links_and_emits_delta(monkeypatch):
    from backend.agent.runtime.graph import ComposeNode, RunContext

    class ComposeGateway:
        async def chat_stream_parts(self, messages, *, route_key=None):
            yield "text", "报告已生成。"

    _bind_model(monkeypatch, ComposeGateway())
    events: list[tuple[str, dict]] = []
    ctx = RunContext(1, "r", "s", "AUTO", "ARTIFACT", "生成报告", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["assistant"] = {}
    ctx.state["artifacts"] = [{
        "artifact_id": "a1", "name": "巡检报告.docx", "size": 10,
        "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "download_url": "/api/v1/agent-artifacts/a1/download"}]
    import anyio

    anyio.run(ComposeNode().execute, ctx)
    text = ctx.state["text"]
    assert "报告已生成。" in text
    assert "[巡检报告.docx](/api/v1/agent-artifacts/a1/download)" in text
    assert any(e == "text.delta" and "巡检报告.docx" in p["text"] for e, p in events)


# ---------------------------------------------------------------------------
# 5. 决策/白名单/工具执行器关联
# ---------------------------------------------------------------------------


def test_decision_artifact_routing_and_prompt(monkeypatch):
    from backend.agent.runtime import decision as D

    assert D.ARTIFACT_TOOL in D.TOOL_WHITELIST
    d = D.validate_decision({
        "action": "TOOL_QUERY", "tool": D.ARTIFACT_TOOL,
        "params": {"instruction": "生成 Word 报告"}, "reason": "文件生成"})
    assert d["tool"] == D.ARTIFACT_TOOL
    assert D.capability_for_decision(d) == "ARTIFACT"
    # 单步 artifact plan 归一化为单工具（走 ARTIFACT 写码循环）
    d2 = D.validate_decision({
        "action": "TOOL_QUERY",
        "plan": [{"tool": D.ARTIFACT_TOOL, "params": {"instruction": "生成 PPT"},
                  "why": "生成文件"}], "reason": "文件生成"})
    assert d2.get("tool") == D.ARTIFACT_TOOL and "plan" not in d2
    assert D.capability_for_decision(d2) == "ARTIFACT"

    msgs = D.build_decision_messages("帮我生成 Word 报告", assistant={
        "tool_enabled": {D.ARTIFACT_TOOL: True}})
    system = msgs[0]["content"]
    assert D.ARTIFACT_TOOL in system and "文件生成流程" in system
    disabled = D.build_decision_messages("帮我生成 Word 报告", assistant={
        "tool_enabled": {D.ARTIFACT_TOOL: False}})
    assert D.ARTIFACT_TOOL not in disabled[0]["content"]
    cont = D.build_continuation_messages("目标", [{"tool": D.ARTIFACT_TOOL}], 2, 1,
                                         assistant={"tool_enabled": {D.ARTIFACT_TOOL: True}})
    assert "stderr" in cont[0]["content"] and D.ARTIFACT_TOOL in cont[0]["content"]

    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "0")
    assert D.artifact_max_rounds() == 1
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "9")
    assert D.artifact_max_rounds() == 5
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_ROUNDS", raising=False)
    assert D.artifact_max_rounds() == 3


def test_tool_executor_passes_run_id_and_links_invocation(monkeypatch):
    from backend.agent.tools.executor import (
        ToolExecutor,
        bind_default_tools,
        declare_default_tools,
    )
    from backend.agent.tools.registry import ToolRegistry
    import backend.shared.contracts.contracts as cmod
    from backend.shared.contracts import AuthContext

    class AuditSession:
        def __init__(self):
            self.added: list = []
            self.counter = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def begin(self):
            return nullcontext()

        def add(self, row):
            self.added.append(row)

        def flush(self):
            for row in self.added:
                if getattr(row, "invocation_id", None) is None:
                    self.counter += 1
                    row.invocation_id = 500 + self.counter

    session = AuditSession()
    auth_ctx = AuthContext(user_id=42, roles=("CHAT_USER",),
                           permission_codes=frozenset({"agent:chat"}))
    links: list[tuple] = []
    calls: list[dict] = []

    class FakeArtifactContract:
        def python_generate(self, args, run_token, run_id=None):
            calls.append({"args": args, "run_token": run_token, "run_id": run_id})
            return {"ok": True, "message": "完成", "artifact_count": 1,
                    "artifacts": [{"artifact_id": "a1"}]}

        def link_invocation(self, run_id, invocation_id):
            links.append((run_id, invocation_id))

        def bind_message(self, run_id, message_public_id):
            pass

    monkeypatch.setattr(cmod, "_authorization_impl", lambda token: auth_ctx)
    monkeypatch.setitem(cmod._contract_impls, "artifact", FakeArtifactContract())
    monkeypatch.setitem(cmod._contract_impls, "authorized_assistant",
                        lambda user_id, tool=None: {"tool_enabled": {tool: True}})
    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    executor = ToolExecutor(registry, sessionmaker=lambda: session)
    import anyio

    out = anyio.run(executor.execute, "artifact.python_generate",
                    {"code": "print(1)"}, "tok", 9)
    assert out["status"] == "OK"
    assert calls == [{"args": {"code": "print(1)"}, "run_token": "tok", "run_id": 9}]
    assert links == [(9, 501)]
    assert session.added[0].tool_name == "artifact.python_generate"
    assert session.added[0].status == "OK"


# ---------------------------------------------------------------------------
# 6. API 鉴权下载 / 临时签名
# ---------------------------------------------------------------------------


def test_api_download_signed_url_and_errors(monkeypatch):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from backend.core.api.v1 import agent_artifacts as api
    from backend.shared.common.errors import ApiError

    class FakeService:
        def __init__(self):
            self.owner = 42
            self.row = SimpleNamespace(
                public_id="art-1", filename="巡检 报告.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

        def _check(self, artifact_id, user_id):
            if artifact_id != "art-1" or user_id != self.owner:
                raise ApiError("COMMON-0404", details={"resource": "agent_artifact"})

        def get_artifact(self, artifact_id, user_id):
            self._check(artifact_id, user_id)
            return self.row

        def artifact_view(self, row):
            return {"artifact_id": row.public_id, "name": row.filename,
                    "size": 10, "download_url": "/api/v1/agent-artifacts/art-1/download"}

        def download(self, artifact_id, user_id):
            self._check(artifact_id, user_id)
            return self.row, b"file-bytes"

        def signed_url(self, artifact_id, user_id, expires_s=None):
            self._check(artifact_id, user_id)
            ttl = 120 if expires_s is None else expires_s
            return {"artifact_id": "art-1", "filename": self.row.filename,
                    "url": f"http://minio/signed?ttl={ttl}", "expires_in": ttl,
                    "expires_at": "2026-01-01T00:00:00+00:00"}

        def content_disposition(self, filename):
            return "attachment; filename=\"report.docx\"; filename*=UTF-8''report.docx"

    svc = FakeService()
    monkeypatch.setattr(api, "_service", lambda: svc)
    user = SimpleNamespace(user_id=42)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1")
    app.dependency_overrides[api._chat] = lambda: user
    app.add_exception_handler(ApiError, lambda req, e: JSONResponse(
        e.envelope(), status_code=e.status_code))
    client = TestClient(app)
    try:
        resp = client.get("/api/v1/agent-artifacts/art-1/download")
        assert resp.status_code == 200 and resp.content == b"file-bytes"
        assert "no-store" in resp.headers["Cache-Control"]
        assert "UTF-8''" in resp.headers["Content-Disposition"]
        assert resp.headers["X-Content-Type-Options"] == "nosniff"

        view = client.get("/api/v1/agent-artifacts/art-1")
        assert view.status_code == 200 and view.json()["data"]["artifact_id"] == "art-1"

        signed = client.post("/api/v1/agent-artifacts/art-1/signed-url", json={"expiresS": 90})
        assert signed.status_code == 200
        assert signed.json()["data"]["expires_in"] == 90
        signed_default = client.post("/api/v1/agent-artifacts/art-1/signed-url", json={})
        assert signed_default.json()["data"]["expires_in"] == 120

        missing = client.get("/api/v1/agent-artifacts/nope/download")
        assert missing.status_code == 404 and missing.json()["code"] == "COMMON-0404"
        forbidden = client.post("/api/v1/agent-artifacts/nope/signed-url", json={})
        assert forbidden.status_code == 404
    finally:
        client.close()
        app.dependency_overrides.clear()


def test_conversation_history_includes_artifacts_passthrough():
    from backend.core.modules.conversation import service as conv

    # 直接验证 list_messages 的序列化分支（不依赖真实 DB）
    import inspect

    src = inspect.getsource(conv.ConversationService.list_messages)
    assert 'saved.get("artifacts")' in src and 'view["artifacts"]' in src


# ---------------------------------------------------------------------------
# 7. 迁移链与默认工具清单
# ---------------------------------------------------------------------------


def test_migration_chain_single_head_and_down_revision():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == ["m4_0034_agent_artifacts"]
    rev = script.get_revision("m4_0034_agent_artifacts")
    assert rev is not None
    assert rev.down_revision == "m4_0033_knowledge_pipeline"
    # 迁移文件本身可编译且仅新增 agent_artifact 表
    text = Path("backend/core/migrations/versions/m4_0034_agent_artifacts.py").read_text(
        encoding="utf-8")
    assert '"agent_artifact"' in text and "sa.Identity()" in text
    assert "op.drop_table(\"agent_artifact\"" in text


def test_default_tool_catalog_contains_artifact():
    from backend.agent.tools.executor import default_tool_names
    from backend.shared.contracts.contracts import DEFAULT_TOOL_NAMES

    names = default_tool_names()
    assert "artifact.python_generate" in names
    assert set(names) == set(DEFAULT_TOOL_NAMES)
