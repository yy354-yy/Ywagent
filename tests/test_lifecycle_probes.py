"""启动装配探测：LLM 可达性（M4-17 补全）。"""

from __future__ import annotations

import httpx

from backend.bootstrap.lifecycle import (
    BootstrapResult,
    ComponentState,
    init_model_registry,
)
from backend.settings import Settings


class _Resp:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _Client:
    last_url: str = ""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, headers=None):
        type(self).last_url = url
        return _Resp(200, {"data": [{"id": "m1"}, {"id": "m2"}]})


class _ErrorClient(_Client):
    def get(self, url, headers=None):
        return _Resp(503, None)


def test_llm_probe_ok(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _Client)
    result = BootstrapResult()
    init_model_registry(Settings(llm_base_url="http://llm.local/v1"), result)
    state = result.components["llm"]
    assert state.status == "ok"
    assert state.detail.startswith("models=2")
    assert "source=OPS_LLM_BASE_URL" in state.detail
    assert _Client.last_url == "http://llm.local/v1/models"


def test_llm_probe_falls_back_to_db_route(monkeypatch):
    """环境变量未配置时，用库内默认 CHAT 路由探测（M4-19 表单化配置）。"""
    import backend.bootstrap.lifecycle as lifecycle

    monkeypatch.setattr(httpx, "Client", _Client)
    monkeypatch.setattr(
        lifecycle, "_db_chat_endpoint",
        lambda: ("http://dbgw.local/v1", "sk-db"))
    result = BootstrapResult()
    init_model_registry(Settings(), result)
    state = result.components["llm"]
    assert state.status == "ok"
    assert "source=model_route" in state.detail
    assert _Client.last_url == "http://dbgw.local/v1/models"


def test_llm_probe_http_error_is_degraded(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _ErrorClient)
    result = BootstrapResult()
    init_model_registry(Settings(llm_base_url="http://llm.local/v1"), result)
    state = result.components["llm"]
    assert state.status == "degraded"
    assert "503" in state.detail


def test_llm_probe_missing_config_is_degraded(monkeypatch):
    import backend.bootstrap.lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "_db_chat_endpoint", lambda: None)
    result = BootstrapResult()
    init_model_registry(Settings(), result)
    assert result.components["llm"].status == "degraded"
    assert "OPS_LLM_BASE_URL" in result.components["llm"].detail

def test_refresh_llm_component_self_heals_after_route_added(monkeypatch):
    """启动时无路由 → degraded；运行期补建默认 CHAT 路由后 /healthz 自愈。"""
    import backend.bootstrap.lifecycle as lifecycle

    monkeypatch.setattr(httpx, "Client", _Client)
    monkeypatch.setattr(lifecycle, "_db_chat_endpoint", lambda: None)
    result = BootstrapResult()
    init_model_registry(Settings(), result)
    assert result.components["llm"].status == "degraded"

    monkeypatch.setattr(
        lifecycle, "_db_chat_endpoint",
        lambda: ("http://dbgw.local/v1", "sk-db"))
    monkeypatch.setattr(lifecycle, "_last_llm_refresh", 0.0)
    changed = lifecycle.refresh_llm_component(result, Settings())
    assert changed is True
    assert result.components["llm"].status == "ok"
    assert "source=model_route" in result.components["llm"].detail

    # 已 ok 不再重探
    monkeypatch.setattr(lifecycle, "_last_llm_refresh", 0.0)
    assert lifecycle.refresh_llm_component(result, Settings()) is False


def test_refresh_llm_component_noop_without_route(monkeypatch):
    import backend.bootstrap.lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "_db_chat_endpoint", lambda: None)
    result = BootstrapResult()
    init_model_registry(Settings(), result)
    monkeypatch.setattr(lifecycle, "_last_llm_refresh", 0.0)
    assert lifecycle.refresh_llm_component(result, Settings()) is False
    assert result.components["llm"].status == "degraded"


def test_refresh_llm_component_downgrades_when_route_removed(monkeypatch):
    """曾 ok，运行期库内路由被全部停用 → 健康检查必须降级，不再报告陈旧 ok。"""
    import backend.bootstrap.lifecycle as lifecycle

    result = BootstrapResult()
    result.mark(ComponentState(
        "llm", "ok", "models=3（source=model_route）",
        client={"base_url": "http://dbgw.local/v1"}))
    monkeypatch.setattr(lifecycle, "_db_chat_endpoint", lambda: None)
    monkeypatch.setattr(lifecycle, "_last_llm_refresh", 0.0)

    assert lifecycle.refresh_llm_component(result, Settings()) is True
    assert result.components["llm"].status == "degraded"
    assert "CHAT 路由" in result.components["llm"].detail


def test_refresh_llm_component_reprobes_when_endpoint_changed(monkeypatch):
    """库内默认 CHAT 端点发生变化（换供应商）→ 重探并刷新 client.base_url。"""
    import backend.bootstrap.lifecycle as lifecycle

    monkeypatch.setattr(httpx, "Client", _Client)
    result = BootstrapResult()
    result.mark(ComponentState(
        "llm", "ok", "models=2（source=model_route）",
        client={"base_url": "http://old.local/v1"}))
    monkeypatch.setattr(
        lifecycle, "_db_chat_endpoint", lambda: ("http://new.local/v1", None))
    monkeypatch.setattr(lifecycle, "_last_llm_refresh", 0.0)

    lifecycle.refresh_llm_component(result, Settings())
    assert result.components["llm"].status == "ok"
    assert result.components["llm"].client["base_url"] == "http://new.local/v1"
