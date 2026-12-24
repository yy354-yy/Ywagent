"""Item71：明确文件请求的 ARTIFACT 确定性快路径与决策超时/失败兜底回归。"""

from __future__ import annotations

import time

import anyio
import pytest

from backend.agent.runtime import decision as D
from backend.agent.runtime import runtime as rt
from backend.agent.runtime.graph import RunContext


def _assistant(enabled: bool = True) -> dict:
    return {"tool_enabled": {D.ARTIFACT_TOOL: enabled}}


def _fake_runtime():
    class FakeRuntime(rt.AgentRuntime):
        def __init__(self):  # 绕过真实 DB/Redis
            super().__init__(sessionmaker=lambda: None, redis_client=object())
            self._runs = {}

        def _record_node_event(self, run_public_id, payload):
            self._runs.setdefault(run_public_id, []).append(
                ("node", payload.get("node_id")))

    fr = FakeRuntime()
    fr.emit = lambda run, tok, event, payload, restricted=True: None  # type: ignore
    fr._get_run = lambda rid: type("R", (), {"run_id": 1, "perm_version": 1})()  # type: ignore
    fr.memory.short_term_window = lambda sess: []
    return fr


def _ctx(message_text: str, assistant: dict | None = None) -> RunContext:
    ctx = RunContext(run_pk=1, run_public_id="T71", session_public_id="S71",
                     capability="AUTO", resolved_capability="AUTO",
                     message_text=message_text)
    ctx.state["assistant"] = assistant if assistant is not None else _assistant()
    ctx.perm_version = 1
    return ctx


def test_explicit_artifact_decision_fastpath():
    for phrase in ("给我把这个报告生成word给我", "给我把分析报告生成word给我",
                   "把这个报告给我生成 Word 文档"):
        out = D.explicit_artifact_decision(phrase, _assistant())
        assert out is not None
        assert out["action"] == "TOOL_QUERY"
        assert out["tool"] == D.ARTIFACT_TOOL
        assert out["params"]["instruction"] == phrase
        assert out["decision_type"] == "RULE_FASTPATH"
        assert out["fallback_reason"] == "explicit_artifact_fastpath"
        assert out["confidence"] == 1.0
        assert D.capability_for_decision(out) == "ARTIFACT"

    for ordinary in ("我生成一组模拟数据用图表也表示出来，给我个报告",
                     "用图表表示出来", "给我个报告", "帮我生成一份本周巡检报告",
                     "画个折线图看看趋势"):
        assert D.explicit_artifact_decision(ordinary, _assistant()) is None

    phrase = "给我把这个报告生成word给我"
    assert D.explicit_artifact_decision(
        phrase, {"tool_enabled": {D.ARTIFACT_TOOL: False}}) is None
    assert D.explicit_artifact_decision(
        phrase, {"tool_enabled": ["metric.query"]}) is None
    assert D.explicit_artifact_decision(
        phrase, {"tool_enabled": [D.ARTIFACT_TOOL]}) is not None

    # 长知识库上文/普通报告里的“文件/文档/导出/表格”与否定指令不得误触发快路径
    long_report = (
        "请基于下面提供的知识库资料，写一份《2024年文章发布数量统计与趋势分析》"
        "的完整分析报告。必须包含数据表并用 echarts 画图。只输出报告正文，"
        "不要生成任何文件，不要调用文件生成工具。数据口径为内容中台导出"
        "（2024-01-01 至 2024-12-31，已去重）。"
    )
    assert D.is_explicit_artifact_fastpath_request(long_report) is False
    assert D.explicit_artifact_decision(long_report, _assistant()) is None
    assert D.explicit_artifact_decision(
        "生成一份带表格的报告", _assistant()) is None
    assert D.is_explicit_artifact_fastpath_request("不要导出成 PDF") is False
    assert D.is_explicit_artifact_fastpath_request("无需生成 Word 文档") is False
    for positive in ("帮我生成一份本周数据库巡检报告的 Word 文档",
                     "把结果保存为 CSV 文件", "导出成 PDF",
                     "生成一份可下载的报告.docx", "把这个报告转成PDF",
                     "给我下载链接"):
        assert D.is_explicit_artifact_fastpath_request(positive) is True, positive


def test_decide_fastpath_skips_model_and_ordinary_still_calls_model():
    async def run():
        calls: list = []

        async def fake_model(messages):
            calls.append(messages)
            return '{"action": "GENERATION", "reason": "普通报告"}'

        explicit = await D.decide(
            "给我把分析报告生成word给我", gateway_stream=None, route_key=None,
            assistant=_assistant(), decision_fn=fake_model)
        assert calls == []
        assert explicit["action"] == "TOOL_QUERY"
        assert explicit["tool"] == D.ARTIFACT_TOOL
        assert explicit["decision_type"] == "RULE_FASTPATH"
        assert explicit["fallback_reason"] == "explicit_artifact_fastpath"
        assert D.capability_for_decision(explicit) == "ARTIFACT"

        ordinary = await D.decide(
            "我生成一组模拟数据用图表也表示出来，给我个报告",
            gateway_stream=None, route_key=None,
            assistant=_assistant(), decision_fn=fake_model)
        assert len(calls) == 1
        assert ordinary["action"] == "GENERATION"
        assert D.capability_for_decision(ordinary) == "GENERATION"

    anyio.run(run)


def test_explicit_artifact_fallback_decision_cases():
    phrase = "给我把这个报告生成word给我"
    for base, expected in (
        ({"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
          "fallback_reason": "decision_timeout"},
         "decision_timeout+explicit_artifact_fallback"),
        ({"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
          "fallback_reason": "model_unavailable:TimeoutError"},
         "model_unavailable:TimeoutError+explicit_artifact_fallback"),
        ({"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
          "fallback_reason": "decision_invalid:bad_json"},
         "decision_invalid:bad_json+explicit_artifact_fallback"),
    ):
        out = D.explicit_artifact_fallback_decision(base, phrase, _assistant())
        assert out is not None
        assert out["action"] == "TOOL_QUERY"
        assert out["tool"] == D.ARTIFACT_TOOL
        assert out["decision_type"] == "FALLBACK"
        assert out["fallback_reason"] == expected
        assert out["confidence"] == 0.0
        assert D.capability_for_decision(out) == "ARTIFACT"

    assert D.explicit_artifact_fallback_decision(
        {"action": "GENERATION", "decision_type": "MODEL", "fallback_reason": ""},
        phrase, _assistant()) is None
    assert D.explicit_artifact_fallback_decision(
        {"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
         "fallback_reason": "decision_timeout"},
        "给我个报告", _assistant()) is None
    assert D.explicit_artifact_fallback_decision(
        {"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
         "fallback_reason": "decision_timeout"},
        phrase, _assistant(enabled=False)) is None


def test_decide_phase_explicit_word_fastpath_without_model_call(monkeypatch):
    called = 0

    async def fail_if_called(*args, **kwargs):
        nonlocal called
        called += 1
        raise AssertionError("explicit artifact fastpath must not call decision model")

    monkeypatch.setattr(rt, "decide", fail_if_called)
    fr = _fake_runtime()
    ctx = _ctx("给我把这个报告生成word给我")

    async def main():
        started = time.monotonic()
        await fr._decide_phase(ctx, "S71")
        return time.monotonic() - started

    elapsed = anyio.run(main)
    decision = ctx.state["decision"]
    assert decision["action"] == "TOOL_QUERY"
    assert decision["tool"] == D.ARTIFACT_TOOL
    assert decision["decision_type"] == "RULE_FASTPATH"
    assert decision["fallback_reason"] == "explicit_artifact_fastpath"
    assert ctx.resolved_capability == "ARTIFACT"
    assert called == 0
    assert elapsed < 1


def test_decide_phase_timeout_fallback_explicit_word_routes_artifact(monkeypatch):
    async def hanging_decide(*args, **kwargs):
        await anyio.sleep(2)
        return {"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
                "fallback_reason": "late"}

    monkeypatch.setattr(rt, "DECISION_TIMEOUT_S", 0.2)
    monkeypatch.setattr(rt, "explicit_artifact_decision", lambda *a, **k: None)
    monkeypatch.setattr(rt, "decide", hanging_decide)
    fr = _fake_runtime()
    ctx = _ctx("给我把分析报告生成word给我")

    async def main():
        started = time.monotonic()
        await fr._decide_phase(ctx, "S71")
        return time.monotonic() - started

    elapsed = anyio.run(main)
    decision = ctx.state["decision"]
    assert decision["action"] == "TOOL_QUERY"
    assert decision["tool"] == D.ARTIFACT_TOOL
    assert decision["decision_type"] == "FALLBACK"
    assert decision["fallback_reason"] == (
        "decision_timeout+explicit_artifact_fallback")
    assert ctx.resolved_capability == "ARTIFACT"
    assert elapsed < 5


def test_decide_phase_model_unavailable_fallback_explicit_word_routes_artifact(monkeypatch):
    async def unavailable_decide(*args, **kwargs):
        return {"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
                "fallback_reason": "model_unavailable:TimeoutError",
                "confidence": 0.0, "duration_ms": 0}

    monkeypatch.setattr(rt, "explicit_artifact_decision", lambda *a, **k: None)
    monkeypatch.setattr(rt, "decide", unavailable_decide)
    fr = _fake_runtime()
    ctx = _ctx("给我把这个报告生成word给我")

    anyio.run(fr._decide_phase, ctx, "S71")
    decision = ctx.state["decision"]
    assert decision["action"] == "TOOL_QUERY"
    assert decision["tool"] == D.ARTIFACT_TOOL
    assert decision["decision_type"] == "FALLBACK"
    assert decision["fallback_reason"] == (
        "model_unavailable:TimeoutError+explicit_artifact_fallback")
    assert ctx.resolved_capability == "ARTIFACT"


def test_decide_phase_disabled_artifact_tool_keeps_timeout_qa_fallback(monkeypatch):
    async def hanging_decide(*args, **kwargs):
        await anyio.sleep(2)
        return {"action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
                "fallback_reason": "late"}

    monkeypatch.setattr(rt, "DECISION_TIMEOUT_S", 0.2)
    monkeypatch.setattr(rt, "decide", hanging_decide)
    fr = _fake_runtime()
    ctx = _ctx("给我把这个报告生成word给我", _assistant(enabled=False))

    async def main():
        await fr._decide_phase(ctx, "S71")

    anyio.run(main)
    decision = ctx.state["decision"]
    assert decision["action"] == "KNOWLEDGE_RETRIEVAL"
    assert decision["decision_type"] == "FALLBACK"
    assert decision["fallback_reason"] == "decision_timeout"
    assert ctx.resolved_capability == "QA"


def test_fastpath_decision_has_title_and_artifact_route_preference(monkeypatch):
    out = D.explicit_artifact_decision("给我把分析报告生成word给我", _assistant())
    assert out is not None
    assert out["params"]["title"] == "分析报告"
    assert out["params"]["instruction"] == "给我把分析报告生成word给我"

    # 明确文件快路径在 runtime 中优先取 ARTIFACT 路由，其次 CHAT/QA。
    called = 0

    async def fail_if_called(*args, **kwargs):
        nonlocal called
        called += 1
        raise AssertionError("fastpath must not call decision model")

    monkeypatch.setattr(rt, "decide", fail_if_called)
    fr = _fake_runtime()
    ctx = _ctx("给我把这个报告生成word给我", {
        "tool_enabled": {D.ARTIFACT_TOOL: True},
        "capability_routes": {"ARTIFACT": "route-art", "CHAT": "route-chat",
                              "QA": "route-qa"},
    })
    anyio.run(fr._decide_phase, ctx, "S71")
    assert called == 0
    assert ctx.resolved_capability == "ARTIFACT"
    assert ctx.state["route_key"] == "route-art"
    assert ctx.state["decision"]["params"]["title"]


def test_decide_exception_fallback_explicit_word_routes_artifact(monkeypatch):
    # 模拟快路径被绕过/不可用的异常场景，decide 自身的失败兜底也应改走 ARTIFACT。
    orig = D.explicit_artifact_decision

    def bypass_fastpath(message_text, assistant, **kwargs):
        if not kwargs:  # 快路径无关键字参数；兜底调用带 decision_type/fallback_reason
            return None
        return orig(message_text, assistant, **kwargs)

    monkeypatch.setattr(D, "explicit_artifact_decision", bypass_fastpath)

    async def failing_model(messages):
        raise RuntimeError("upstream timeout")

    async def invalid_model(messages):
        return "not-json"

    async def run():
        out = await D.decide(
            "给我把分析报告生成word给我", gateway_stream=None, route_key=None,
            assistant=_assistant(), decision_fn=failing_model)
        assert out["action"] == "TOOL_QUERY"
        assert out["tool"] == D.ARTIFACT_TOOL
        assert out["decision_type"] == "FALLBACK"
        assert out["fallback_reason"] == (
            "model_unavailable:RuntimeError+explicit_artifact_fallback")
        assert D.capability_for_decision(out) == "ARTIFACT"

        bad = await D.decide(
            "给我把分析报告生成word给我", gateway_stream=None, route_key=None,
            assistant=_assistant(), decision_fn=invalid_model)
        assert bad["action"] == "TOOL_QUERY"
        assert bad["tool"] == D.ARTIFACT_TOOL
        assert bad["fallback_reason"].startswith("decision_invalid:")
        assert bad["fallback_reason"].endswith("+explicit_artifact_fallback")

        disabled = await D.decide(
            "给我把分析报告生成word给我", gateway_stream=None, route_key=None,
            assistant=_assistant(enabled=False), decision_fn=failing_model)
        assert disabled["action"] == "KNOWLEDGE_RETRIEVAL"
        assert disabled["fallback_reason"].startswith("model_unavailable:")

    anyio.run(run)


def test_decision_timeout_budget_kept_moderate_after_evidence():
    # Item71 只读证据：决策模型单次 17.8~20.5s；超时从 15s 适度放宽到 25s，
    # 但根本修复是快路径+失败兜底，不能无限放大。
    assert 20 <= rt.DECISION_TIMEOUT_S <= 25
