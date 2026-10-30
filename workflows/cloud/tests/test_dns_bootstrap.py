"""DNS recovery is process-local, restricted to Google APIs, and TLS-verified."""
import io
import json
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dns_bootstrap as bootstrap


def test_dns_fallback_keeps_original_hostname_and_caches(monkeypatch):
    lookups, queries = [], []
    def original(host, port, *args):
        lookups.append(host)
        if host == 'compute.googleapis.com':
            raise socket.gaierror('OS DNS unavailable')
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (host, port))]
    def query(request, timeout):
        queries.append(request)
        return io.BytesIO(json.dumps({'Status': 0, 'Answer': [{'type': 1, 'data': '192.0.2.1', 'TTL': 60}]}).encode())
    monkeypatch.setattr(bootstrap.socket, 'getaddrinfo', original)
    monkeypatch.setattr(bootstrap.urllib.request, 'urlopen', query)
    bootstrap.install_dns_fallback()
    for _ in range(2):
        assert socket.getaddrinfo('compute.googleapis.com', 443)[0][4] == ('192.0.2.1', 443)
    assert len(queries) == 1
    assert queries[0].full_url.startswith('https://1.1.1.1/dns-query?')
    assert lookups.count('compute.googleapis.com') == 2


def test_other_domains_do_not_use_external_dns(monkeypatch):
    def fail(*args):
        raise socket.gaierror('unavailable')
    monkeypatch.setattr(bootstrap.socket, 'getaddrinfo', fail)
    monkeypatch.setattr(bootstrap.urllib.request, 'urlopen', lambda *a, **k: pytest.fail('Non-Google lookup must not fall back'))
    bootstrap.install_dns_fallback()
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo('private.example', 443)
