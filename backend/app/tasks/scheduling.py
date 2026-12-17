"""Task pool scheduling rules: parallel local tasks, serialized real-site origins."""

from __future__ import annotations

from urllib.parse import urlsplit

from backend.app.policy.gateway import is_private_or_loopback_host


def origin_serialization_key(origin: str | None) -> str | None:
    """Return a per-site serialization key, or None when parallel execution is allowed.

    Local/mock origins (loopback or private hosts) may run in parallel; real remote
    sites are serialized to one active task per origin so multiple tabs never fight
    over the same remote session/form flow.
    """
    if not origin:
        return None
    parsed = urlsplit(origin)
    host = (parsed.hostname or "").lower()
    if not host or is_private_or_loopback_host(host):
        return None
    scheme = (parsed.scheme or "https").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return f"{scheme}://{host}:{port}"
