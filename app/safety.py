"""SSRF guard: the server fetches user-supplied URLs, so refuse private/local targets by default.

Set MEDIADL_ALLOW_PRIVATE=1 to allow LAN/localhost sources (e.g. a file on your NAS).
"""
import ipaddress
import os
import socket
from urllib.parse import urlparse


class UnsafeURL(ValueError):
    pass


def allow_private() -> bool:
    return os.environ.get("MEDIADL_ALLOW_PRIVATE") == "1"


def assert_public(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise UnsafeURL("Only http(s) links are supported")
    if allow_private():
        return
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(u.hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise UnsafeURL(f"Can't resolve host '{u.hostname}'")
    for *_, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise UnsafeURL("That address is on a private/local network, which is blocked")
