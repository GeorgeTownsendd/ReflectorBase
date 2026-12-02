"""Streams and engines: starting them, watching them and stopping them."""

from __future__ import annotations

import ssl
import time
import urllib.error
import urllib.request


def ssl_context() -> ssl.SSLContext | None:
    """An SSL context backed by certifi when installed, so macOS Python trusts public CAs."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return None


def open_url(request: str | urllib.request.Request, *, timeout: float = 60, retries: int = 3):
    """Open a URL with certifi's CA bundle and retry transient transport errors."""
    context = ssl_context()
    for attempt in range(retries):
        try:
            return urllib.request.urlopen(request, timeout=timeout, context=context)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt + 1 >= retries:
                raise
            time.sleep(1.5 * (attempt + 1))
