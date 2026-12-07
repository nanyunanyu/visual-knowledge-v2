"""Tests for egress proxy SSRF / private IP / port restrictions."""
from __future__ import annotations

import importlib.util
import socket
from pathlib import Path

import pytest

_PROXY_PATH = Path(__file__).resolve().parents[2] / "deploy" / "egress_proxy.py"
_SPEC = importlib.util.spec_from_file_location("vk2_egress_proxy", _PROXY_PATH)
assert _SPEC and _SPEC.loader
egress_proxy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(egress_proxy)

ProxyBlockedError = egress_proxy.ProxyBlockedError
validate_and_resolve = egress_proxy.validate_and_resolve


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("localhost", 80),
        ("127.0.0.1", 443),
        ("::1", 443),
        ("169.254.169.254", 80),
        ("10.0.0.12", 443),
        ("172.18.0.5", 443),
        ("192.168.1.50", 80),
        ("postgres", 5432),
        ("redis", 6379),
        ("api", 8000),
        ("script-sandbox", 9000),
        ("metadata.google.internal", 80),
        ("example.com", 22),
        ("example.com", 8080),
    ],
)
def test_egress_proxy_blocks_private_internal_and_non_web_ports(host: str, port: int):
    with pytest.raises(ProxyBlockedError):
        validate_and_resolve(host, port)


def test_egress_proxy_blocks_dns_rebinding_to_private_ip():
    def fake_private_resolver(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", port))]

    with pytest.raises(ProxyBlockedError, match="no allowed public IP"):
        validate_and_resolve("evil.example.com", 443, resolver=fake_private_resolver)


def test_egress_proxy_allows_public_ip_and_public_dns():
    host, addrs = validate_and_resolve("93.184.216.34", 443)
    assert host == "93.184.216.34"
    assert addrs == ["93.184.216.34"]

    def fake_public_resolver(h, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    resolved_host, resolved_addrs = validate_and_resolve("commons.wikimedia.org", 443, resolver=fake_public_resolver)
    assert resolved_host == "commons.wikimedia.org"
    assert resolved_addrs == ["93.184.216.34"]
