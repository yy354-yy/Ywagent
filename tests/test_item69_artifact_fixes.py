"""Item69：artifact 误触发路由守卫、写码解析/提示与文字先行/失败降级契约。"""

from __future__ import annotations

import json

import anyio

from backend.agent.runtime import decision as D
from backend.agent.runtime.graph import (
    ArtifactGenerateNode,
    ComposeNode,
    RunContext,
    extract_python_code,
    is_artifact_output_truncated,
)


class _CodeGateway:
    def __init__(self, outputs: list[str]):
        self.outputs = outputs
        self.calls: list[list[dict]] = []
        self.max_tokens: list[int | None] = []

    async def chat_stream(self, messages, *, route_key=None, max_tokens=None):
        self.calls.append(messages)
        self.max_tokens.append(max_tokens)
        yield self.outputs[min(len(self.calls) - 1, len(self.outputs) - 1)]


class _Executor:
    def __init__(self, responses: list[dict]):
        self.responses = responses
        self.calls: list[dict] = []

    async def execute(self, name, args, run_token, run_id=None, *, enabled=True):
        self.calls.append({"name": name, "args": args})
        return self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]


class _TextGateway:
    def __init__(self, pieces: list[str]):
        self.pieces = pieces
        self.calls: list[list[dict]] = []

    async def chat_stream_parts(self, messages, *, route_key=None):
        self.calls.append(messages)
        for piece in self.pieces:
            yield "text", piece

    async def chat_stream(self, messages, *, route_key=None, max_tokens=None):
        self.calls.append(messages)
        yield "".join(self.pieces)


def _bind_model(monkeypatch, gateway):
    import backend.shared.contracts.contracts as cmod

    monkeypatch.setitem(cmod._contract_impls, "model", gateway)


def _ok_result(artifact_id: str = "art-1") -> dict:
    return {
        "status": "OK", "summary": "已生成 1 个文件", "duration_ms": 10,
        "result": {
            "ok": True, "message": "已生成 1 个文件", "exit_code": 0,
            "timed_out": False, "stderr": "", "artifact_count": 1,
            "artifacts": [{
                "artifact_id": artifact_id, "name": "巡检报告.docx",
                "filename": "巡检报告.docx", "size": 123,
                "content_type": "application/vnd.openxmlformats-officedocument."
                                "wordprocessingml.document",
                "download_url": f"/api/v1/agent-artifacts/{artifact_id}/download",
            }],
        },
    }


def _fail_result() -> dict:
    return {
        "status": "OK", "summary": "文件生成：失败", "duration_ms": 10,
        "result": {
            "ok": False, "message": "文件生成脚本执行失败", "exit_code": 1,
            "timed_out": False, "stderr": "ValueError: bad", "artifacts": [],
            "artifact_count": 0,
        },
    }


# ---------------------------------------------------------------------------
# 1. 路由误触发：原句归普通 CHAT/GENERATION，明确文件诉求才允许 artifact
# ---------------------------------------------------------------------------


def test_explicit_artifact_request_guard_cases():
    ambiguous = [
        "我生成一组模拟数据用图表也表示出来，给我个报告",
        "用图表表示出来",
        "给我个报告",
        "帮我生成一份本周巡检报告",
        "画个折线图看看趋势",
    ]
    for text in ambiguous:
        assert not D.is_explicit_artifact_request(text), text
    explicit = [
        "帮我生成一份本周数据库巡检报告的 Word 文档",
        "帮我生成一份数据库巡检汇报 PPT",
        "帮我生成一份数据库巡检指标 Excel 表格",
        "导出成 PDF",
        "给我下载链接",
        "把结果保存为 CSV 文件",
        "生成一份可下载的报告.docx",
    ]
    for text in explicit:
        assert D.is_explicit_artifact_request(text), text


def test_decision_guard_downgrades_ambiguous_phrase_to_generation(monkeypatch):
    async def fake_model(_messages):
        return json.dumps({
            "action": "TOOL_QUERY", "tool": D.ARTIFACT_TOOL,
            "params": {"instruction": "生成报告"}, "confidence": 0.9,
            "reason": "误判为文件生成",
        }, ensure_ascii=False)

    async def run_decide(text: str) -> dict:
        return await D.decide(
            text, gateway_stream=None, route_key=None,
            assistant={"tool_enabled": {D.ARTIFACT_TOOL: True}},
            decision_fn=fake_model,
        )

    phrase = "我生成一组模拟数据用图表也表示出来，给我个报告"
    downgraded = anyio.run(run_decide, phrase)
    assert downgraded["action"] == "GENERATION"
    assert "tool" not in downgraded and "params" not in downgraded
    assert downgraded["fallback_reason"] == "artifact_guard:not_explicit_file_request"
    assert D.capability_for_decision(downgraded) == "GENERATION"

    explicit = anyio.run(run_decide, "帮我生成一份巡检报告 Word 文档")
    assert explicit["action"] == "TOOL_QUERY"
    assert explicit["tool"] == D.ARTIFACT_TOOL
    assert D.capability_for_decision(explicit) == "ARTIFACT"


def test_decision_prompt_excludes_ambiguous_chart_report():
    msgs = D.build_decision_messages(
        "我生成一组模拟数据用图表也表示出来，给我个报告",
        assistant={"tool_enabled": {D.ARTIFACT_TOOL: True}})
    system = msgs[0]["content"]
    assert D.ARTIFACT_TOOL in system
    assert "仅当用户明确要求可下载文件载体" in system
    assert "不要调用 artifact" in system
    assert "反例（不调用文件工具）" in system
    assert "我生成一组模拟数据用图表也表示出来，给我个报告" in system
    assert "图片/图表" not in system


# ---------------------------------------------------------------------------
# 2. 写码解析：fence / 裸代码 / 带说明文字 / 空内容
# ---------------------------------------------------------------------------


def test_extract_python_code_variants():
    assert extract_python_code("```python\nprint(1)\n```") == "print(1)"
    assert extract_python_code("说明\n```python\nx = 1\n```\n结束") == "x = 1"
    assert extract_python_code("```python\nprint(1)") == "print(1)"
    assert extract_python_code("```python print(1)```") == "print(1)"
    assert extract_python_code("x = 1\nprint(x)") == "x = 1\nprint(x)"
    assert extract_python_code("import os\nos.makedirs('.')") == "import os\nos.makedirs('.')"
    assert extract_python_code(
        "好的，下面是代码：\nx = 1\nprint(x)\n希望有帮助。"
    ) == "x = 1\nprint(x)"
    assert extract_python_code("没有代码块") == ""
    assert extract_python_code("   ") == ""
    assert extract_python_code("```python\n\n```") == ""
    # 截断检测：未闭合围栏为截断；完整闭合/裸代码/空内容不算截断
    assert is_artifact_output_truncated("```python\nprint(1)") is True
    assert is_artifact_output_truncated("说明\n```python\nx = 1\n") is True
    assert is_artifact_output_truncated("```python\nprint(1)\n```") is False
    assert is_artifact_output_truncated("x = 1\nprint(x)") is False
    assert is_artifact_output_truncated("   ") is False


# ---------------------------------------------------------------------------
# 3. 先文字后文件卡片 + 历史正文前缀
# ---------------------------------------------------------------------------


def test_artifact_intro_text_precedes_files_ready_and_history(monkeypatch):
    _bind_model(monkeypatch, _CodeGateway(["```python\nprint(1)\n```"]))
    executor = _Executor([_ok_result()])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(21, "run-pub", "sess", "AUTO", "ARTIFACT",
                     "生成巡检报告 docx", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"action": "TOOL_QUERY", "tool": D.ARTIFACT_TOOL,
                             "params": {"instruction": "生成巡检报告", "title": "巡检报告"}}
    ctx.state["assistant"] = {"tool_enabled": {D.ARTIFACT_TOOL: True}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    names = [e for e, _ in events]
    intro_deltas = [(i, p) for i, (e, p) in enumerate(events)
                    if e == "text.delta" and "巡检报告" in p["text"]]
    ready_index = names.index("files.ready")
    assert intro_deltas and intro_deltas[0][0] < ready_index
    assert "file.failed" not in names
    assert ctx.state["artifact_intro"].startswith("好的，我将为你生成")
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-1"

    _bind_model(monkeypatch, _TextGateway(["报告已生成。"]))
    compose_events: list[tuple[str, dict]] = []
    ctx.emit = lambda event, payload, restricted=True: compose_events.append((event, payload))
    anyio.run(ComposeNode().execute, ctx)
    text = ctx.state["text"]
    assert text.startswith(ctx.state["artifact_intro"])
    assert "报告已生成。" in text
    assert text.index("报告已生成。") < text.index("[巡检报告.docx]")
    assert ctx.state["explanation_mode"] == "LLM"
    assert any(e == "text.delta" and "巡检报告.docx" in p["text"]
               for e, p in compose_events)
    # 历史正文（content.text）以文字开头，artifacts 独立作为顶层卡片数据
    assert text.strip() and ctx.state["artifacts"]


# ---------------------------------------------------------------------------
# 4. 空代码/无 fence 重试提示区分 + 失败优雅降级无失败卡片
# ---------------------------------------------------------------------------


def test_artifact_no_code_retries_distinct_prompts_and_text_fallback(monkeypatch):
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "3")
    code_gateway = _CodeGateway(["没有代码块", "还是纯文字说明", "我无法提供代码"])
    _bind_model(monkeypatch, code_gateway)
    executor = _Executor([_fail_result()])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(22, "r", "s", "AUTO", "ARTIFACT", "生成文件", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"params": {"instruction": "生成一份文件", "title": "巡检表"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    assert len(executor.calls) == 0
    assert len(code_gateway.calls) == 3
    prompts = [call[1]["content"] for call in code_gateway.calls]
    assert "上一轮回复未包含可执行代码" in prompts[1]
    assert "已连续 2 轮没有拿到可执行代码" in prompts[2]
    assert prompts[1] != prompts[2]
    errors = [a["error"] for a in ctx.state["artifact_attempts"]]
    assert len(set(errors)) == 3
    assert "模型未返回可执行代码" == errors[0]
    assert not any(e == "file.failed" for e, _ in events)

    # 失败后 Compose 走模型文字回答（可用文字，不出现失败卡片/死文案）
    text_gateway = _TextGateway(["这是文字版报告：", "模拟数据与图表说明如下。"])
    _bind_model(monkeypatch, text_gateway)
    anyio.run(ComposeNode().execute, ctx)
    assert text_gateway.calls, "失败降级应尝试文字回答模型"
    text = ctx.state["text"]
    assert text.startswith(ctx.state["artifact_intro"])
    assert "这是文字版报告：" in text and "模拟数据与图表说明如下。" in text
    assert "文件生成失败" not in text
    assert "模型未返回可执行代码" not in text
    assert ctx.state["artifacts"] == []
    assert ctx.state["explanation_mode"] == "LLM"


# ---------------------------------------------------------------------------
# 5. 写码输出上限/截断检测/长代码（B 场景根因修复）
# ---------------------------------------------------------------------------


def test_artifact_code_max_tokens_env_default_and_clamps(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    assert D.artifact_code_max_tokens() == 8192
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "12288")
    assert D.artifact_code_max_tokens() == 12288
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "10")
    assert D.artifact_code_max_tokens() == 1024
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "999999")
    assert D.artifact_code_max_tokens() == 32768
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "abc")
    assert D.artifact_code_max_tokens() == 8192


def test_artifact_write_code_passes_configurable_max_tokens(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    gateway = _CodeGateway(["```python\nprint(1)\n```"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    ctx = RunContext(24, "r", "s", "AUTO", "ARTIFACT", "生成报告 docx", run_token="tok")
    ctx.state["decision"] = {"params": {"instruction": "生成报告", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)
    assert gateway.max_tokens == [8192]

    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "12000")
    gateway2 = _CodeGateway(["```python\nprint(1)\n```"])
    _bind_model(monkeypatch, gateway2)
    executor2 = _Executor([_ok_result()])
    ctx2 = RunContext(25, "r", "s", "AUTO", "ARTIFACT", "生成报告 docx", run_token="tok")
    ctx2.state["decision"] = {"params": {"instruction": "生成报告", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor2).execute, ctx2)
    assert gateway2.max_tokens == [12000]


def test_artifact_truncated_output_not_executed_and_retry_prompt(monkeypatch):
    """未闭合围栏/截断输出不送沙箱，下一轮收到明确的截断修正提示并成功。"""
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "3")
    gateway = _CodeGateway([
        "说明\n```python\nprint('first')",
        "```python\nprint('second')\n```",
    ])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(26, "r", "s", "AUTO", "ARTIFACT", "生成巡检报告 docx", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"params": {"instruction": "生成巡检报告", "title": "巡检报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    assert len(executor.calls) == 1
    assert executor.calls[0]["args"]["code"] == "print('second')"
    retry_prompt = gateway.calls[1][1]["content"]
    assert "上一轮输出被截断" in retry_prompt
    assert "未送沙箱执行" in retry_prompt
    assert "完整闭合" in retry_prompt and "调用生成函数" in retry_prompt
    assert "请根据错误信息修正代码" not in retry_prompt
    first_attempt = ctx.state["artifact_attempts"][0]
    assert first_attempt["truncated"] is True
    assert first_attempt["error"] == "模型输出被截断，未能得到完整代码"
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-1"
    names = [e for e, _ in events]
    assert names.count("files.ready") == 1
    assert names.count("tool.completed") == 1  # 仅第二轮真正执行工具
    assert "file.failed" not in names


def test_artifact_all_rounds_truncated_never_executes(monkeypatch):
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "2")
    gateway = _CodeGateway(["```python\nprint(1)"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_fail_result()])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(27, "r", "s", "AUTO", "ARTIFACT", "生成报告 docx", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"params": {"instruction": "生成报告", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    assert executor.calls == []
    assert len(gateway.calls) == 2
    assert ctx.state["artifact_result"]["ok"] is False
    assert ctx.state["artifact_result"]["rounds"] == 2
    assert "截断" in ctx.state["artifact_result"]["error"]
    assert all(a.get("truncated") for a in ctx.state["artifact_attempts"])
    names = [e for e, _ in events]
    assert "files.ready" not in names
    assert "file.failed" not in names
    assert "tool.completed" not in names


def test_artifact_retry_prompts_distinguish_no_artifacts_and_exec_failure(monkeypatch):
    """修正提示区分“未产出/执行失败/截断/无代码”四类。"""
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "3")
    no_artifacts = {
        "status": "OK", "summary": "文件生成：脚本未生成可交付文件", "duration_ms": 10,
        "result": {
            "ok": False, "message": "脚本未生成可交付文件", "exit_code": 0,
            "timed_out": False, "error_reason": "no_artifacts",
            "stderr": "脚本执行成功但未在当前工作目录生成白名单产物",
            "artifacts": [], "artifact_count": 0},
    }
    gateway = _CodeGateway([
        "```python\nprint(1)\n```",
        "```python\nprint(2)\n```",
        "```python\nprint(3)\n```",
    ])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([no_artifacts, _fail_result(), _ok_result()])
    ctx = RunContext(29, "r", "s", "AUTO", "ARTIFACT", "生成报告 docx", run_token="tok")
    ctx.state["decision"] = {"params": {"instruction": "生成报告", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    no_art_prompt = gateway.calls[1][1]["content"]
    exec_prompt = gateway.calls[2][1]["content"]
    assert "未产出" in no_art_prompt and "顶层相对路径" in no_art_prompt
    assert "执行或产物校验失败" in exec_prompt
    assert "顶层相对路径" not in exec_prompt
    assert no_art_prompt != exec_prompt
    assert len(executor.calls) == 3
    assert ctx.state["artifact_result"]["ok"] is True


def test_artifact_long_closed_code_executes_normally(monkeypatch):
    """完整闭合的长代码不误判截断，正常送沙箱并成功。"""
    long_code = "data = [" + ",".join(str(i) for i in range(2500)) + "]\nprint(len(data))"
    assert len(long_code) > 8000
    gateway = _CodeGateway([f"```python\n{long_code}\n```"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    ctx = RunContext(28, "r", "s", "AUTO", "ARTIFACT", "生成长报告 docx", run_token="tok")
    ctx.state["decision"] = {"params": {"instruction": "生成长报告", "title": "长报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    assert len(executor.calls) == 1
    assert executor.calls[0]["args"]["code"] == long_code
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifacts"]
    assert gateway.max_tokens == [8192]


def test_artifact_failure_deterministic_fallback_is_useful_text(monkeypatch):
    """模型文字降级也不可用时：确定性兜底给出可用文字整理，不是“生成失败”死文案。"""
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "1")
    _bind_model(monkeypatch, _CodeGateway(["没有代码块"]))  # 无 chat_stream_parts 能力
    executor = _Executor([_fail_result()])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(23, "r", "s", "AUTO", "ARTIFACT",
                     "生成巡检指标表", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"params": {
        "instruction": "生成巡检指标表，包含 CPU、内存、磁盘使用率", "title": "巡检指标表"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)
    assert not any(e == "file.failed" for e, _ in events)
    anyio.run(ComposeNode().execute, ctx)
    text = ctx.state["text"]
    assert text.startswith(ctx.state["artifact_intro"])
    assert "我先用文字为你整理「巡检指标表」" in text
    assert "CPU、内存、磁盘使用率" in text
    assert "需求要点" in text and "Markdown 表格" in text
    for dead in ("文件生成失败", "生成失败", "无法生成文件"):
        assert dead not in text
    assert ctx.state["explanation_mode"] == "FALLBACK_SUMMARY"
    assert ctx.state["artifacts"] == []
