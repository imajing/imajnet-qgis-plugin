"""Recognize navigation to the backend's CAS logout endpoint to know when logout completes."""

from urllib.parse import urlsplit


def is_logout_complete_url(url):
    if not isinstance(url, str):
        return False

    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()

    return (
        parsed.scheme == "https"
        and (host == "imajnet.net" or host.endswith(".imajnet.net"))
        and parsed.path.rstrip("/") == "/service/api/auth/leave"
    )
