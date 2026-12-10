"""M0-SH-07 EgressGuard 单测（02 §11 六条规则）。

覆盖：云元数据链路本地地址、回环、私网默认拒绝、purpose 允许网段放行、
DNS rebinding（多 A 记录任一被拒即整体拒绝）、内部组件地址、协议白名单、
client 不跟随重定向。不依赖外网：解析结果经 monkeypatch 注入或使用 IP 字面量。
"""

from __future__ import annotations

import socket

import pytest

from backend.shared.security.egress import EgressDenied, EgressGuard

AF_INET = socket.AF_INET


def _addrinfo(*ips: str, port: int = 80) -> list[tuple]:
    return [(AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port)) for ip in ips]


# ---------------------------------------------------------------- 默认拒绝
@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",   # 云元数据（链路本地）
    "http://127.0.0.1:8080/health",
    "http://[::1]/health",
    "http://10.0.0.5/api",
    "http://192.168.1.10/api",
    "http://0.0.0.0/",
])
def test_metadata_loopback_and_private_denied(url: str) -> None:
    with pytest.raises(EgressDenied):
        EgressGuard().check_url(url, purpose="DATASOURCE")


def test_internal_component_host_denied() -> None:
    guard = EgressGuard(internal_hosts=["db.internal", "redis.internal"])
    with pytest.raises(EgressDenied) as exc:
        guard.check_url("http://db.internal:54321/", purpose="DATASOURCE")
    assert "internal" in exc.value.reason


def test_non_http_scheme_denied() -> None:
    with pytest.raises(EgressDenied):
        EgressGuard().check_url("ftp://example.com/file", purpose="DATASOURCE")


# ---------------------------------------------------------------- 规则 3：purpose 允许网段
def test_private_allowed_only_for_configured_purpose() -> None:
    guard = EgressGuard(private_allow={"DATASOURCE": ["192.168.27.0/24"]})
    target = guard.check_url("http://192.168.27.129:19000/objects", purpose="DATASOURCE")
    assert target.ips == ("192.168.27.129",)
    assert target.allow_private is True
    with pytest.raises(EgressDenied):
        guard.check_url("http://192.168.27.129:19000/objects", purpose="CONTAINER_REGISTRY")


def test_public_only_purpose_denies_private_even_if_allowlisted() -> None:
    """「仅允许公网」策略不受同名允许列表影响（防止配置写错把私网放进来）。"""
    guard = EgressGuard(private_allow={"DATASOURCE_PUBLIC": ["192.168.0.0/16"]})
    assert guard.is_public_only("DATASOURCE_PUBLIC") is True
    assert guard.allowed_private_networks("DATASOURCE_PUBLIC") == []
    with pytest.raises(EgressDenied):
        guard.check_url("http://192.168.27.129:5432/", purpose="DATASOURCE_PUBLIC")
    # 同为私网用途，配置允许的 DATASOURCE 仍正常放行
    allowed = EgressGuard(private_allow={"DATASOURCE": ["192.168.27.0/24"]})
    assert allowed.allowed_private_networks("DATASOURCE") == ["192.168.27.0/24"]


# ---------------------------------------------------------------- 规则 1：先解析再逐 IP 校验
def test_dns_rebinding_mixed_records_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    """权威解析同时返回公网与回环 → 任一 IP 被拒即整体拒绝（防 rebinding）。"""
    monkeypatch.setattr(
        "backend.shared.security.egress.socket.getaddrinfo",
        lambda *a, **k: _addrinfo("93.184.216.34", "127.0.0.1"),
    )
    with pytest.raises(EgressDenied):
        EgressGuard().check_url("http://rebind.example.com/", purpose="DATASOURCE")


def test_hostname_resolving_to_private_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "backend.shared.security.egress.socket.getaddrinfo",
        lambda *a, **k: _addrinfo("10.1.2.3"),
    )
    with pytest.raises(EgressDenied):
        EgressGuard().check_url("http://intranet.example.com/", purpose="DATASOURCE")


def test_public_hostname_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "backend.shared.security.egress.socket.getaddrinfo",
        lambda *a, **k: _addrinfo("93.184.216.34"),
    )
    target = EgressGuard().check_url("https://example.com/docs", purpose="DATASOURCE")
    assert target.host == "example.com" and target.port == 443
    assert target.ips == ("93.184.216.34",)


def test_unresolvable_host_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(*a, **k):
        raise socket.gaierror("nxdomain")

    monkeypatch.setattr("backend.shared.security.egress.socket.getaddrinfo", _fail)
    with pytest.raises(EgressDenied):
        EgressGuard().check_url("https://missing.example.com/", purpose="DATASOURCE")


# ---------------------------------------------------------------- 规则 4：不跟随重定向
def test_client_disables_redirects() -> None:
    client = EgressGuard().client(purpose="DATASOURCE", timeout_s=3)
    try:
        assert client.follow_redirects is False
    finally:
        client.close()
