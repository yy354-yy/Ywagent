"""Item73：写码 max_tokens 默认提升、截断/finish_reason=length 自动升限重试测试。"""

from __future__ import annotations

import anyio

from backend.agent.runtime import decision as D
from backend.agent.runtime import graph as G


class _Memory:
    def short_term_window(self, session_public_id, limit=None):
        return []


class _Executor:
    def __init__(self):
        self.calls: list[dict] = []

    async def execute(self, name, args, run_token, run_id=None, *, enabled=True):
        self.calls.append({"name": name, "args": args})
        return {
            "status": "OK", "summary": "已生成 1 个文件", "duration_ms": 1,
            "result": {
                "ok": True, "message": "已生成 1 个文件", "exit_code": 0,
                "artifacts": [{
                    "artifact_id": "art-73", "name": "报告.pdf",
                    "filename": "报告.pdf", "size": 10,
                    "content_type": "application/pdf",
                    "download_url": "/api/v1/agent-artifacts/art-73/download",
                }],
            },
        }


class _CodeGateway:
    def __init__(self, outputs: list[str]):
        self.outputs = outputs
        self.calls: list[list[dict]] = []
        self.max_tokens: list[int | None] = []

    async def chat_stream(self, messages, *, route_key=None, max_tokens=None):
        self.calls.append(messages)
        self.max_tokens.append(max_tokens)
        yield self.outputs[min(len(self.calls) - 1, len(self.outputs) - 1)]


class _TraceGateway:
    def __init__(self, traces: list[list[dict]]):
        self.traces = traces
        self.calls: list[list[dict]] = []
        self.max_tokens: list[int | None] = []

    async def chat_stream_trace(self, messages, *, route_key=None, max_tokens=None):
        index = len(self.calls)
        self.calls.append(messages)
        self.max_tokens.append(max_tokens)
        for event in self.traces[min(index, len(self.traces) - 1)]:
            yield event


def _bind_model(monkeypatch, gateway):
    import backend.shared.contracts.contracts as cmod

    monkeypatch.setitem(cmod._contract_impls, "model", gateway)


def _context(run_id: int):
    ctx = G.RunContext(run_id, f"run-{run_id}", "sess-73", "AUTO", "ARTIFACT",
                       "生成巡检报告 PDF", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: None
    ctx.state["decision"] = {
        "action": "TOOL_QUERY", "tool": "artifact.python_generate",
        "params": {"instruction": "生成巡检报告 PDF", "title": "巡检报告"},
    }
    ctx.state["assistant"] = {
        "tool_enabled": {"artifact.python_generate": True}}
    return ctx


def test_default_max_tokens_16384_and_clamps(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    assert D.ARTIFACT_CODE_MAX_TOKENS_DEFAULT == 16384
    assert D.artifact_code_max_tokens() == 16384
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "12288")
    assert D.artifact_code_max_tokens() == 12288
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "1")
    assert D.artifact_code_max_tokens() == 1024
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "999999")
    assert D.artifact_code_max_tokens() == 32768
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_TOKENS", "bad")
    assert D.artifact_code_max_tokens() == 16384


def test_next_max_tokens_climbs_but_respects_hard_cap(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    assert D.next_artifact_code_max_tokens(16384) == 32768
    assert D.next_artifact_code_max_tokens(8192) == 16384
    assert D.next_artifact_code_max_tokens(1) >= 1024
    assert D.next_artifact_code_max_tokens(32768) == 32768
    assert D.next_artifact_code_max_tokens(25000) == 32768


def test_truncated_fence_auto_raises_max_tokens_on_next_round(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "3")
    gateway = _CodeGateway([
        "说明\n```python\nprint('cut')",  # finish_reason 缺失但围栏未闭合
        "```python\nprint('ok')\n```",
    ])
    _bind_model(monkeypatch, gateway)
    executor = _Executor()
    ctx = _context(80)
    node = G.ArtifactGenerateNode(executor=executor, memory=_Memory())
    anyio.run(node.execute, ctx)

    assert gateway.max_tokens == [16384, 32768]
    assert len(executor.calls) == 1
    assert executor.calls[0]["args"]["code"] == "print('ok')"
    attempts = ctx.state["artifact_attempts"]
    assert attempts[0]["truncated"] is True
    assert attempts[0]["max_tokens"] == 16384
    assert attempts[1]["max_tokens"] == 32768
    retry_prompt = gateway.calls[1][1]["content"]
    assert "上一轮输出被截断" in retry_prompt
    assert "max_tokens=32768" in retry_prompt
    assert "未送沙箱执行" in retry_prompt
    assert "完整闭合" in retry_prompt
    assert "调用生成函数" in retry_prompt
    assert "finish_reason=length" in retry_prompt


def test_finish_reason_length_triggers_raise_even_if_fence_closed(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    monkeypatch.setenv("OPS_AGENT_CODE_MAX_ROUNDS", "3")
    gateway = _TraceGateway([
        [
            {"type": "delta", "text": "```python\nprint('partial')\n```"},
            {"type": "finish", "finish_reason": "length"},
        ],
        [
            {"type": "delta", "text": "```python\nprint('complete')\n```"},
            {"type": "finish", "finish_reason": "stop"},
        ],
    ])
    _bind_model(monkeypatch, gateway)
    executor = _Executor()
    ctx = _context(81)
    node = G.ArtifactGenerateNode(executor=executor, memory=_Memory())
    anyio.run(node.execute, ctx)

    assert gateway.max_tokens == [16384, 32768]
    assert len(executor.calls) == 1
    assert executor.calls[0]["args"]["code"] == "print('complete')"
    attempts = ctx.state["artifact_attempts"]
    assert attempts[0]["truncated"] is True
    assert attempts[1]["max_tokens"] == 32768
    assert "finish_reason=length" in gateway.calls[1][1]["content"]


def test_finish_reason_stop_with_closed_fence_does_not_retry(monkeypatch):
    monkeypatch.delenv("OPS_AGENT_CODE_MAX_TOKENS", raising=False)
    gateway = _TraceGateway([[
        {"type": "delta", "text": "```python\nprint('one')\n```"},
        {"type": "finish", "finish_reason": "stop"},
    ]])
    _bind_model(monkeypatch, gateway)
    executor = _Executor()
    ctx = _context(82)
    node = G.ArtifactGenerateNode(executor=executor, memory=_Memory())
    anyio.run(node.execute, ctx)
    assert gateway.max_tokens == [16384]
    assert len(executor.calls) == 1
    assert ctx.state["artifact_result"]["ok"] is True


def test_prompt_includes_pdf_long_report_conciseness_constraint():
    messages = G.ArtifactGenerateNode._code_messages(
        "生成数据库巡检报告 PDF", "数据库巡检报告", [], max_tokens=16384)
    system_text = "\n".join(m["content"] for m in messages if m["role"] == "system")
    assert "PDF/长报告写码精简约束" in system_text
    assert "复用" in system_text
    assert "完整闭合" in system_text


def test_async_model_gateway_stream_trace_emits_finish_reason(monkeypatch):
    """真实 AsyncModelGateway.chat_stream_trace 保留 finish_reason=length。"""
    import httpx
    from types import SimpleNamespace

    from backend.core.engines.model_gateway.engine import AsyncModelGateway

    sse = (
        'data: {"choices":[{"delta":{"content":"abc"},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert "stream" in request.content.decode("utf-8")
        return httpx.Response(200, content=sse)

    route = SimpleNamespace(
        base_url="http://model.test", model_name="m", max_tokens=None,
        temperature=None, config_id=1, api_key="k")
    gw = AsyncModelGateway(
        sessionmaker=lambda: None,
        settings=SimpleNamespace(llm_max_tokens_default=2048),
        async_client_factory=lambda base_url, purpose: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=5))
    monkeypatch.setattr(gw, "resolve", lambda capability, route_key: route)
    monkeypatch.setattr(gw, "_headers", lambda route: {})
    monkeypatch.setattr(gw, "_breaker_check", lambda route: None)
    monkeypatch.setattr(gw, "_breaker_fail", lambda route: None)
    monkeypatch.setattr(gw, "_breaker_success", lambda route: None)
    monkeypatch.setattr(gw, "_record_usage", lambda *args, **kwargs: 0)

    async def run():
        return [event async for event in gw.chat_stream_trace(
            [{"role": "user", "content": "hi"}], max_tokens=16384)]

    events = anyio.run(run)
    assert events == [
        {"type": "delta", "text": "abc"},
        {"type": "finish", "finish_reason": "length"},
    ]
