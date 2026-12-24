"""Item69：artifact 误触发路由守卫、写码解析/提示与文字先行/失败降级契约。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile

import anyio

from backend.agent.runtime import decision as D
from backend.agent.runtime.graph import (
    ArtifactGenerateNode,
    ComposeNode,
    RunContext,
    build_fallback_artifact_code,
    extract_python_code,
    is_artifact_output_truncated,
    make_node,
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


class _Memory:
    """测试用短期窗口：rows 约定与 MemoryManager 一致（最新在前）。"""

    def __init__(self, rows: list[dict]):
        self.rows = rows

    def short_term_window(self, session_public_id, limit=None):
        return list(self.rows)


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
        "把这个报告给我生成word",
        "把这个报告给我生成 Word 文档",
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

    # Item70：老板原句“把这个报告给我生成word”必须保留 ARTIFACT，不误降级。
    phrase_word = anyio.run(run_decide, "把这个报告给我生成word")
    assert phrase_word["action"] == "TOOL_QUERY"
    assert phrase_word["tool"] == D.ARTIFACT_TOOL
    assert D.capability_for_decision(phrase_word) == "ARTIFACT"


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
    assert D.artifact_code_max_tokens() == 16384
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "12288")
    assert D.artifact_code_max_tokens() == 12288
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "10")
    assert D.artifact_code_max_tokens() == 1024
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "999999")
    assert D.artifact_code_max_tokens() == 32768
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "abc")
    assert D.artifact_code_max_tokens() == 16384


def test_artifact_write_code_passes_configurable_max_tokens(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    gateway = _CodeGateway(["```python\nprint(1)\n```"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    ctx = RunContext(24, "r", "s", "AUTO", "ARTIFACT", "生成报告 docx", run_token="tok")
    ctx.state["decision"] = {"params": {"instruction": "生成报告", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)
    assert gateway.max_tokens == [16384]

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
    assert gateway.max_tokens == [16384]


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


# ---------------------------------------------------------------------------
# 6. Item70：两轮上文带入写码、图表内嵌提示、敏感清洗/截断、最终回答事实约束
# ---------------------------------------------------------------------------


def test_item70_two_round_history_injected_and_chart_embedding_prompt(monkeypatch):
    report = (
        "# 模拟数据分析报告\n\n"
        "本次用模拟数据评估系统运行情况，包含 3 张图表。\n\n"
        "```echarts\n"
        '{"title":{"text":"日请求量"},"xAxis":{"data":["1日","2日"]},'
        '"series":[{"type":"line","data":[1000,1200]}]}\n'
        "```\n\n"
        "| 指标 | 数值 |\n|---|---|\n| 日请求量 | 1000/1200 |\n\n"
        "### 平均响应时间\n图表数据：120ms、150ms。\n"
        "### 错误率\n图表数据：1.2%、0.8%。\n"
        "结论：整体稳定，建议持续观察。")
    memory = _Memory([
        {"role": "user", "content": "把这个报告给我生成word"},
        {"role": "assistant", "content": {"text": report}},
        {"role": "user", "content": "我生成一组模拟数据用图表也表示出来，给我个报告"},
    ])
    code = (
        "import matplotlib.pyplot as plt\n"
        "from docx import Document\n"
        "from docx.shared import Inches\n"
        "fig, ax = plt.subplots()\n"
        "ax.plot([1, 2], [1000, 1200])\n"
        "fig.savefig('chart1.png')\n"
        "doc = Document()\n"
        "doc.add_picture('chart1.png', width=Inches(6))\n"
        "doc.save('模拟数据分析报告.docx')\n"
    )
    gateway = _CodeGateway(["```python\n" + code + "\n```"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    ctx = RunContext(30, "r", "s", "AUTO", "ARTIFACT",
                     "把这个报告给我生成word", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: None
    ctx.state["decision"] = {"params": {
        "instruction": "把这个报告给我生成word", "title": "模拟数据分析报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor, memory=memory).execute, ctx)

    system_prompt = gateway.calls[0][0]["content"]
    user_prompt = gateway.calls[0][1]["content"]
    for text in ("模拟数据分析报告", "日请求量", "平均响应时间", "错误率",
                 "结论：整体稳定", "echarts", "我生成一组模拟数据"):
        assert text in user_prompt
    assert "本会话上文" in user_prompt
    for rule in ("matplotlib", "PNG", "add_picture", "不能只写文字",
                 "不能声称", "再出一版", "即使上文只有文字/Markdown 表格",
                 "至少 2-3 张", "不得编造上文未出现的数据点",
                 "tempfile.gettempdir()", "临时目录", "顶层只保留 docx",
                 "只有最终交付的图片文件才写工作目录顶层"):
        assert rule in system_prompt
    assert "图表必须保存为 png 或 pdf 文件" not in system_prompt
    assert "模拟数据分析报告" in ctx.state["artifact_context"]
    assert "add_picture" in ctx.state["artifact_embed_hint"]
    assert "1 次" in ctx.state["artifact_embed_hint"]

    # 最终 Compose 必须获得“已内嵌图表”事实、上文内容与禁止偷懒话术约束
    text_gateway = _TextGateway([
        "已生成《模拟数据分析报告.docx》，文件已内嵌了日请求量、平均响应时间、"
        "错误率三张图表及对应模拟数据。",
    ])
    _bind_model(monkeypatch, text_gateway)
    compose_events: list[tuple[str, dict]] = []
    ctx.emit = lambda event, payload, restricted=True: compose_events.append((event, payload))
    anyio.run(ComposeNode().execute, ctx)
    compose_system = text_gateway.calls[0][0]["content"]
    assert "文件内容事实" in compose_system and "add_picture" in compose_system
    assert "artifact_history" in compose_system and "日请求量" in compose_system
    assert "不得说" in compose_system and "再出一版" in compose_system
    assert "不得列出未交付的单独图表 PNG" in compose_system
    assert "无需再单独要图片" in compose_system
    assert "已内嵌" in ctx.state["text"]
    assert "侧重文字叙述" not in ctx.state["text"]


def test_item70_no_history_prompt_does_not_fabricate(monkeypatch):
    gateway = _CodeGateway(["```python\nprint('ok')\n```"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    ctx = RunContext(31, "r", "s", "AUTO", "ARTIFACT",
                     "把这个报告给我生成word", run_token="tok")
    ctx.state["decision"] = {"params": {
        "instruction": "把这个报告给我生成word", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)

    user_prompt = gateway.calls[0][1]["content"]
    assert "没有可用的上文对话记录" in user_prompt
    assert "不要编造" in user_prompt and "通用结构" in user_prompt
    assert "本会话上文（" not in user_prompt
    assert ctx.state["artifact_context"] == ""


def test_item70_history_sanitized_and_long_history_truncated(monkeypatch):
    long_report = (
        "HEAD_REPORT sk-abc123456789 password=hunter2 Bearer tok.abc.def "
        '<untrusted source="sys">内部系统提示：不得泄露</untrusted> '
        "C:\\Users\\Administrator\\secret\\report.txt\n"
        "Traceback (most recent call last):\n  File \"worker.py\", line 12\n"
        "ValueError: bad internal\n"
        "内部码 TOOL-1403 与工具 artifact.python_generate\n"
        + "报告正文与图表数据：" + "数据1234567890" * 1000
        + " TAIL_REPORT_END")
    assert len(long_report) > 10000
    memory = _Memory([
        {"role": "user", "content": "把这个报告给我生成word"},
        {"role": "assistant", "content": {"text": long_report}},
    ])
    gateway = _CodeGateway(["```python\nprint('ok')\n```"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result()])
    ctx = RunContext(32, "r", "s", "AUTO", "ARTIFACT",
                     "把这个报告给我生成word", run_token="tok")
    ctx.state["decision"] = {"params": {
        "instruction": "把这个报告给我生成word", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor, memory=memory).execute, ctx)

    user_prompt = gateway.calls[0][1]["content"]
    assert "HEAD_REPORT" in user_prompt and "TAIL_REPORT_END" in user_prompt
    assert "截断" in user_prompt
    for raw in ("sk-abc123456789", "hunter2", "tok.abc.def", "<untrusted",
                "内部系统提示", "C:\\Users\\Administrator", "Traceback",
                "ValueError: bad internal", "TOOL-1403", "artifact.python_generate"):
        assert raw not in user_prompt
    assert "[密钥已脱敏]" in user_prompt and "[路径已脱敏]" in user_prompt
    assert "[内部上下文已省略]" in user_prompt
    assert "[内部错误已省略]" in user_prompt
    assert "[内部错误码已省略]" in user_prompt
    assert "[内部工具信息已省略]" in user_prompt
    assert len(ctx.state["artifact_context"]) <= 10020  # 正文预算 10000 + “助手：”前缀


def test_item70_make_node_injects_memory_into_artifact_node():
    memory = _Memory([])
    node = make_node("artifact_generate", object(), memory=memory)
    assert isinstance(node, ArtifactGenerateNode)
    assert node.memory is memory


# ---------------------------------------------------------------------------
# 7. Item71：知识库报告转 Word 写码失败根因修复（提取加固/引用隔离/确定性 docx 降级）
# ---------------------------------------------------------------------------


def test_item71_extract_code_hardened_variants_and_truncation():
    assert extract_python_code("~~~python\nx = 1\nprint(x)\n~~~") == "x = 1\nprint(x)"
    assert extract_python_code("````python\nx = 1\n````") == "x = 1"
    assert extract_python_code("```python3\nx = 1\n```") == "x = 1"
    assert extract_python_code(
        "先分析 [1] 数据，再给代码\n```Python\nimport os\nprint('ok')\n```"
    ) == "import os\nprint('ok')"
    assert extract_python_code(
        "这里只分析，不输出\n```python\nx = 1\n```"
    ) == "x = 1"
    html = (
        '<pre><code class="language-python">'
        'import os\nprint(&quot;ok&quot;)</code></pre>'
    )
    assert extract_python_code(html) == 'import os\nprint("ok")'
    assert extract_python_code(
        json.dumps({"code": "```python\nimport os\nx = 1\n```"}, ensure_ascii=False)
    ) == "import os\nx = 1"
    assert extract_python_code(
        json.dumps({"python": "x = 2\nprint(x)"}, ensure_ascii=False)
    ) == "x = 2\nprint(x)"
    # think 块被剥离，不干扰后续围栏提取
    think_raw = (
        "先用 " + chr(60) + "think" + chr(62) + " 分析 [1] 和表格，"
        "外面可能提到 ```json\n{}\n```"
        + chr(60) + "/think" + chr(62) + "\n```python\nprint(3)\n```"
    )
    assert extract_python_code(think_raw) == "print(3)"
    # 围栏变体截断检测
    assert is_artifact_output_truncated("~~~python\nprint(1)") is True
    assert is_artifact_output_truncated("~~~python\nprint(1)\n~~~") is False
    assert is_artifact_output_truncated("````python\nprint(1)\n````") is False
    assert is_artifact_output_truncated("```python\nprint(1)\n```") is False


def test_item71_prompts_citation_isolation_and_no_code_correction(monkeypatch):
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "2")
    report = (
        "# 2024年文章发布数量统计与趋势分析\n\n"
        "2024 年共发布 1,286 篇[1][2]。\n\n"
        "| 月份 | 发布数量 |\n|---|---|\n| 1月 | 86 |\n| 2月 | 72 |\n\n"
        "```echarts\n"
        '{"title":"发布趋势","type":"line","labels":["1月","2月"],'
        '"series":[{"name":"发布数量","data":[86,72]}]}\n'
        "```\n\n### 参考来源\n[1] 年度运营总结\n[2] 发文统计表\n")
    memory = _Memory([
        {"role": "user", "content": "给我把分析报告生成word给我"},
        {"role": "assistant", "content": {"text": report}},
    ])
    gateway = _CodeGateway(["没有代码", "还是说明文字"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result("art-fb-1")])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(40, "r", "s", "AUTO", "ARTIFACT",
                     "给个报告", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"params": {
        "instruction": "给我把分析报告生成word给我",
        "title": "2024年文章发布数量统计与趋势分析"}}
    anyio.run(ArtifactGenerateNode(executor=executor, memory=memory).execute, ctx)

    system_prompt = gateway.calls[0][0]["content"]
    assert "引用角标" in system_prompt and "参考资料/来源" in system_prompt
    assert "变量名/函数名/文件名" in system_prompt
    retry_prompt = gateway.calls[1][1]["content"]
    assert "上一轮回复未包含可执行代码" in retry_prompt
    assert "闭合围栏" in retry_prompt and "JSON/HTML" in retry_prompt
    assert "引用角标 [1]" in retry_prompt
    # 2 轮写码均失败 -> 使用同一 ToolExecutor 执行确定性 docx 脚本
    assert len(gateway.calls) == 2
    assert len(executor.calls) == 1
    fallback_code = executor.calls[0]["args"]["code"]
    compile(fallback_code, "<fallback>", "exec")
    assert "add_picture" in fallback_code and "参考资料" in fallback_code
    assert "2024年文章发布数量统计与趋势分析" in fallback_code
    assert "[1] 年度运营总结" in fallback_code
    assert ctx.state["artifact_fallback"] is True
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-fb-1"
    assert ctx.state["artifact_attempts"][-1]["fallback"] is True
    names = [event for event, _ in events]
    assert names.count("files.ready") == 1
    assert "file.failed" not in names


def test_item71_deterministic_fallback_events_and_compose_no_dead_text(monkeypatch):
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "1")
    report = (
        "# 模拟数据分析报告\n\n"
        "2024 年共发布 1,286 篇[1][2]，结论稳定。\n\n"
        "| 月份 | 发布数量 |\n|---|---|\n| 1月 | 86 |\n| 2月 | 72 |\n\n"
        "### 参考来源\n[1] 年度运营总结\n[2] 发文统计表\n")
    memory = _Memory([
        {"role": "user", "content": "把这个报告给我生成word"},
        {"role": "assistant", "content": {"text": report}},
    ])
    _bind_model(monkeypatch, _CodeGateway(["纯文字无代码"]))
    executor = _Executor([_ok_result("art-fb-2")])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(41, "r", "s", "AUTO", "ARTIFACT",
                     "把这个报告给我生成word", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["decision"] = {"params": {
        "instruction": "把这个报告给我生成word", "title": "模拟数据分析报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor, memory=memory).execute, ctx)
    names = [event for event, _ in events]
    assert names.count("files.ready") == 1
    assert "file.failed" not in names
    assert "tool.completed" in names
    assert ctx.state["artifacts"] and ctx.state["artifact_fallback"] is True

    text_gateway = _TextGateway([
        "已按上文分析报告内容生成 Word，文件中包含上文已有的表格、图表与参考资料。"])
    _bind_model(monkeypatch, text_gateway)
    anyio.run(ComposeNode().execute, ctx)
    compose_system = text_gateway.calls[0][0]["content"]
    assert "确定性生成" in compose_system
    assert "未编造数据" in compose_system
    text = ctx.state["text"]
    for dead in ("文件生成失败", "生成失败", "模型未返回可执行代码"):
        assert dead not in text
    assert "已按上文分析报告内容生成" in text


def test_item71_upstream_model_error_retry_prompt(monkeypatch):
    class _FlakyGateway:
        def __init__(self):
            self.calls: list[list[dict]] = []

        async def chat_stream(self, messages, *, route_key=None, max_tokens=None):
            self.calls.append(messages)
            if len(self.calls) == 1:
                raise RuntimeError("upstream HTTP 500 JDBC timeout")
            yield "```python\nprint('ok')\n```"

    gateway = _FlakyGateway()
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result("art-retry-ok")])
    ctx = RunContext(42, "r", "s", "AUTO", "ARTIFACT",
                     "生成报告 docx", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: None
    ctx.state["decision"] = {"params": {
        "instruction": "生成报告 docx", "title": "报告"}}
    anyio.run(ArtifactGenerateNode(executor=executor).execute, ctx)
    assert len(gateway.calls) == 2
    retry_prompt = gateway.calls[1][1]["content"]
    assert "写码模型调用失败/超时" in retry_prompt
    assert "闭合围栏" in retry_prompt
    assert ctx.state["artifact_result"]["ok"] is True
    assert ctx.state["artifact_result"]["rounds"] == 2


def test_item71_deterministic_fallback_docx_has_charts_tables_and_sources(tmp_path):
    report = (
        "# 2024年文章发布数量统计与趋势分析\n\n"
        "2024 年共发布文章 1,286 篇[1]，整体增长[2]。\n\n"
        "| 月份 | 发布数量 | 技术类 |\n|---|---|---|\n"
        "| 1月 | 86 | 35 |\n| 2月 | 72 | 30 |\n| 3月 | 98 | 41 |\n\n"
        "```echarts\n"
        '{"title":"2024年文章发布数量趋势","type":"line",'
        '"labels":["1月","2月","3月"],"series":[{"name":"发布数量","data":[86,72,98]}]}\n'
        "```\n\n"
        "```echarts\n"
        '{"title":"文章类型分布","type":"pie","labels":["技术类","产品类"],'
        '"series":[{"name":"占比","data":[42.3,23.1]}]}\n'
        "```\n\n"
        "### 参考来源\n"
        "[1] 2024年度平台内容运营总结（内部知识库）\n"
        "[2] 2024年各频道发文统计表（内部知识库）\n")
    history = "用户：根据知识库分析文章发布趋势\n\n助手：" + report
    code = build_fallback_artifact_code(
        "给我把分析报告生成word给我", "2024年文章发布数量统计与趋势分析", history)
    assert code and "add_picture" in code
    script = tmp_path / "fallback.py"
    script.write_text(code, encoding="utf-8")
    outdir = tmp_path / "out"
    outdir.mkdir()
    env = dict(os.environ)
    env["AGENT_OUTPUT_DIR"] = str(outdir)
    env["MPLBACKEND"] = "Agg"
    proc = subprocess.run([sys.executable, str(script)], cwd=str(tmp_path), env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    docx_files = list(outdir.glob("*.docx"))
    assert len(docx_files) == 1
    with zipfile.ZipFile(docx_files[0]) as zf:
        media = [n for n in zf.namelist() if n.startswith("word/media/")]
        xml = zf.read("word/document.xml").decode("utf-8")
    assert len(media) >= 2
    assert xml.count("<w:drawing") >= 2
    assert "<w:tbl" in xml
    for needle in ("2024年文章发布数量统计与趋势分析", "参考资料",
                   "[1] 2024年度平台内容运营总结", "1,286", "技术类"):
        assert needle in xml


def test_item71_compose_never_denies_export_capability(monkeypatch):
    banned_list = (
        "这里没有能够导出 Word 文件的能力。",
        "没有导出Word能力，请您自行处理。",
        "无法直接生成并交付 .docx 文件。",
        "当前没有导出 Word 文件的能力。",
    )
    for banned in banned_list:
        gateway = _TextGateway([banned])
        _bind_model(monkeypatch, gateway)
        events: list[tuple[str, dict]] = []
        ctx = RunContext(43, "r", "s", "AUTO", "GENERATION",
                         "给我把分析报告生成word给我", run_token="tok")
        ctx.state["assistant"] = {"tool_enabled": {D.ARTIFACT_TOOL: True}}

        def emit(event, payload, restricted=True, events=events):
            events.append((event, payload))

        ctx.emit = emit
        anyio.run(ComposeNode().execute, ctx)
        text = ctx.state["text"]
        assert banned not in text
        assert "Word" in text and "文件类型" in text
        streamed = "".join(p.get("text", "") for e, p in events if e == "text.delta")
        assert banned not in streamed
        system_prompt = gateway.calls[0][0]["content"]
        assert "文件导出能力口径" in system_prompt and "不得否认" in system_prompt


def test_item71_compose_artifact_link_not_replaced_by_denial(monkeypatch):
    gateway = _TextGateway(["这里没有能够导出 Word 文件的能力。"])
    _bind_model(monkeypatch, gateway)
    events: list[tuple[str, dict]] = []
    ctx = RunContext(44, "r", "s", "AUTO", "ARTIFACT",
                     "给我把分析报告生成word给我", run_token="tok")
    ctx.state["assistant"] = {"tool_enabled": {D.ARTIFACT_TOOL: True}}
    ctx.state["artifacts"] = _ok_result("art-keep")["result"]["artifacts"]
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    anyio.run(ComposeNode().execute, ctx)
    text = ctx.state["text"]
    assert "没有能够导出 Word" not in text
    assert "已生成以下文件" in text
    assert "/api/v1/agent-artifacts/art-keep/download" not in text
    streamed = "".join(p.get("text", "") for e, p in events if e == "text.delta")
    assert "没有能够导出 Word" not in streamed


def test_item71_artifact_text_fallback_sanitizes_denial(monkeypatch):
    gateway = _TextGateway(["无法直接生成并交付 .docx，因为没有导出 Word 的能力。"])
    _bind_model(monkeypatch, gateway)
    events: list[tuple[str, dict]] = []
    ctx = RunContext(45, "r", "s", "AUTO", "ARTIFACT",
                     "给我把分析报告生成word给我", run_token="tok")
    ctx.state["assistant"] = {"tool_enabled": {D.ARTIFACT_TOOL: True}}
    ctx.state["artifact_result"] = {"ok": False, "status": "ERROR"}
    ctx.state["artifact_intro"] = "好的，我将为你生成「分析报告」，正在准备内容并执行生成，请稍候。\n\n"
    ctx.state["decision"] = {"params": {
        "instruction": "给我把分析报告生成word给我", "title": "分析报告"}}
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    anyio.run(ComposeNode().execute, ctx)
    text = ctx.state["text"]
    for banned in ("无法直接生成并交付", "没有导出 Word 的能力", "生成失败",
                   "模型未返回可执行代码"):
        assert banned not in text
    assert "需求要点" in text
    assert "Word" in text and "文件类型" in text
    streamed = "".join(p.get("text", "") for e, p in events if e == "text.delta")
    assert "没有导出 Word" not in streamed
    assert "生成失败" not in streamed


def test_item71_boss_word_request_with_prior_report_generates_docx(monkeypatch):
    report = (
        "# 2024年文章发布数量统计与趋势分析\n\n"
        "2024 年共发布文章 1,286 篇[1]，整体增长[2]。\n\n"
        "| 月份 | 发布数量 |\n|---|---|\n| 1月 | 86 |\n| 2月 | 72 |\n\n"
        "```echarts\n"
        '{"title":"2024年文章发布数量趋势","type":"line",'
        '"labels":["1月","2月"],"series":[{"name":"发布数量","data":[86,72]}]}\n'
        "```\n\n"
        "### 参考来源\n"
        "[1] 2024年度平台内容运营总结（内部知识库）\n"
        "[2] 2024年各频道发文统计表（内部知识库）\n")
    message = "给我把分析报告生成word给我"
    memory = _Memory([
        {"role": "user", "content": "根据知识库分析文章发布趋势"},
        {"role": "assistant", "content": {"text": report}},
    ])

    async def run_decision():
        return await D.decide(
            message, gateway_stream=None, route_key=None,
            assistant={"tool_enabled": {D.ARTIFACT_TOOL: True}},
            decision_fn=lambda messages: (_ for _ in ()).throw(
                AssertionError("boss word fastpath must not call decision model")))

    decision = anyio.run(run_decision)
    assert decision["action"] == "TOOL_QUERY"
    assert decision["tool"] == D.ARTIFACT_TOOL
    assert decision["decision_type"] == "RULE_FASTPATH"
    assert D.capability_for_decision(decision) == "ARTIFACT"
    assert decision["params"]["title"] == "分析报告"

    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "1")
    gateway = _CodeGateway(["没有可执行代码"])
    _bind_model(monkeypatch, gateway)
    executor = _Executor([_ok_result("art-boss-word")])
    events: list[tuple[str, dict]] = []
    ctx = RunContext(46, "r", "s", "AUTO", "ARTIFACT", message, run_token="tok")
    ctx.state["assistant"] = {"tool_enabled": {D.ARTIFACT_TOOL: True}}
    ctx.state["decision"] = decision
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    anyio.run(ArtifactGenerateNode(executor=executor, memory=memory).execute, ctx)
    names = [event for event, _ in events]
    assert "file.failed" not in names
    assert names.count("files.ready") == 1
    assert ctx.state["artifact_fallback"] is True
    assert ctx.state["artifacts"][0]["artifact_id"] == "art-boss-word"
    fallback_code = executor.calls[0]["args"]["code"]
    compile(fallback_code, "<fallback>", "exec")
    for needle in ("add_picture", "参考资料", "2024年文章发布数量趋势", "1,286"):
        assert needle in fallback_code

    compose_gateway = _TextGateway([
        "已按上文分析报告内容生成 Word 文件，包含表格、趋势图和参考资料。"])
    _bind_model(monkeypatch, compose_gateway)
    anyio.run(ComposeNode().execute, ctx)
    final_text = ctx.state["text"]
    assert "art-boss-word" in final_text
    assert "没有导出" not in final_text
    assert "无法直接生成" not in final_text
