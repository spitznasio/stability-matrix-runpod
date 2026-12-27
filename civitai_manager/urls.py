"""Which addresses may receive the pod's CivitAI token."""

from urllib.parse import urlsplit

_CIVITAI_HOSTS = {"civitai.com", "www.civitai.com", "civitai.red", "www.civitai.red"}


def is_civitai_url(url: str) -> bool:
    """The form that sends the URL can be edited by anybody, so accept only plain
    HTTPS addresses on CivitAI. URL parsers disagree about backslashes, spaces and
    user names, so an address with any of those is refused."""
    if not url.isprintable() or any(c in url for c in " \\@"):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.hostname in _CIVITAI_HOSTS and parts.port in (None, 443)
    except ValueError:
        return False
