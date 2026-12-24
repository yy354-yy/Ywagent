"""正文流式回答 finish_reason=length 自动续写，避免长报告中途截断。"""
import anyio


class _Gateway:
    def __init__(self):
        self.calls = []

    async def chat_stream_trace(self, messages, *, route_key=None):
        self.calls.append([dict(m) for m in messages])
        if len(self.calls) == 1:
            yield {"type": "delta", "text": "第一段内容。"}
            yield {"type": "finish", "finish_reason": "length"}
        else:
            yield {"type": "delta", "text": "第二段内容，完整结束。"}
            yield {"type": "finish", "finish_reason": "stop"}


def test_compose_continues_when_finish_reason_length(monkeypatch):
    from backend.agent.runtime import graph
    from backend.agent.runtime.graph import ComposeNode, RunContext

    gateway = _Gateway()
    monkeypatch.setattr(graph.contracts, "resolve_model_gateway", lambda: gateway)
    events = []
    ctx = RunContext(1, "r", "s", "AUTO", "GENERATION", "生成分析报告", run_token="tok")
    ctx.emit = lambda event, payload, restricted=True: events.append((event, payload))
    ctx.state["assistant"] = {}

    anyio.run(ComposeNode().execute, ctx)

    assert ctx.state["text"] == "第一段内容。第二段内容，完整结束。"
    assert len(gateway.calls) == 2
    assert "无缝继续" in gateway.calls[1][-1]["content"]
    assert "第一段内容。" in gateway.calls[1][-2]["content"]
    assert "".join(p["text"] for e, p in events if e == "text.delta") == ctx.state["text"]
