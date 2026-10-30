"""Run gcloud with a process-local DNS fallback; HTTPS hostname checks stay enabled.

Only Google API hosts fall back to verified HTTPS DNS at 1.1.1.1 when the OS
resolver fails. No hosts file, adapter, SDK credential or TLS setting is changed.
"""
from __future__ import annotations

import ipaddress
import json
import runpy
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path


def install_dns_fallback():
    original = socket.getaddrinfo
    cache = {}
    lock = threading.Lock()

    def resolve(host, port, family=0, type=0, proto=0, flags=0):
        try:
            return original(host, port, family, type, proto, flags)
        except socket.gaierror:
            name = host.decode("ascii") if isinstance(host, bytes) else str(host)
            if not (name == "googleapis.com" or name.endswith(".googleapis.com")):
                raise
            with lock:
                cached = cache.get(name)
                if cached is None or cached[0] < time.monotonic():
                    url = "https://1.1.1.1/dns-query?" + urllib.parse.urlencode({"name": name, "type": "A"})
                    request = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
                    with urllib.request.urlopen(request, timeout=15) as response:
                        answer = json.load(response)
                    addresses = [r for r in answer.get("Answer", []) if r.get("type") == 1]
                    if answer.get("Status") != 0 or not addresses:
                        raise socket.gaierror(f"HTTPS DNS lookup failed for {name}")
                    address = str(ipaddress.IPv4Address(addresses[0]["data"]))
                    cache[name] = (time.monotonic() + min(300, addresses[0].get("TTL", 30)), address)
                address = cache[name][1]
            return original(address, port, socket.AF_INET, type, proto, flags)

    socket.getaddrinfo = resolve


def main():
    script = Path(sys.argv[1]).resolve(strict=True)
    sys.argv = [str(script), *sys.argv[2:]]
    sys.path.insert(0, str(script.parent))
    install_dns_fallback()
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
