"""URL validation/cleanup."""
from urllib.parse import urlparse


def normalize(url: str) -> str:
    """Accept any http(s) link (scheme optional); drop the #fragment. Query strings are kept because many
    sites need them. Single-item-only is enforced later (playlist/collection links are rejected)."""
    url = (url or "").strip()
    if not url:
        raise ValueError("Enter a link")
    if "://" not in url:
        url = "https://" + url
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Enter a valid http(s) link")
    return u._replace(fragment="").geturl()
