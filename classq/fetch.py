"""Download a recording from a user-supplied link, safely and with a size cap."""

from __future__ import annotations

import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urlparse

import httpx

_CHUNK_BYTES = 1024 * 1024
_CONNECT_TIMEOUT_S = 15
_READ_TIMEOUT_S = 120
_DRIVE_ID_RE = re.compile(r"(?:/file/d/|[?&]id=)([A-Za-z0-9_-]{20,})")


class FetchError(RuntimeError):
    """Link could not be downloaded; message is safe to show to the user."""


def normalise_link(url: str) -> str:
    """Turn a Google Drive share link into a direct-download URL; pass others through."""
    parsed = urlparse(url.strip())
    if parsed.hostname and parsed.hostname.endswith("drive.google.com"):
        match = _DRIVE_ID_RE.search(url)
        if not match:
            raise FetchError("Could not find a file id in that Google Drive link.")
        # confirm=t skips the "can't scan for viruses" interstitial on large files.
        return (
            "https://drive.usercontent.google.com/download"
            f"?id={match.group(1)}&export=download&confirm=t"
        )
    return url.strip()


def _assert_public_host(url: str) -> None:
    """Block SSRF into the host's private network (cloud metadata, localhost, LAN)."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise FetchError("Only http(s) links are supported.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror as exc:
        raise FetchError(f"Could not resolve host {parsed.hostname}.") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise FetchError("Links to private or local addresses are not allowed.")


def download(url: str, dest: Path, *, max_bytes: int) -> Path:
    direct = normalise_link(url)
    _assert_public_host(direct)
    timeout = httpx.Timeout(_READ_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S)
    # Redirects are followed for Drive/CDN links; the final host is re-checked below.
    try:
        with httpx.stream("GET", direct, follow_redirects=True, timeout=timeout) as response:
            _assert_public_host(str(response.url))
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if content_type.startswith("text/html"):
                raise FetchError(
                    "The link returned a web page, not a video. Use a direct or publicly "
                    "shared download link."
                )
            written = 0
            with dest.open("wb") as handle:
                for chunk in response.iter_bytes(_CHUNK_BYTES):
                    written += len(chunk)
                    if written > max_bytes:
                        raise FetchError(f"File exceeds the {max_bytes // 2**20} MB limit.")
                    handle.write(chunk)
    except httpx.HTTPStatusError as exc:
        raise FetchError(f"Download failed with HTTP {exc.response.status_code}.") from exc
    except httpx.HTTPError as exc:
        raise FetchError(f"Download failed: {exc.__class__.__name__}.") from exc
    if written == 0:
        raise FetchError("The link returned an empty file.")
    return dest
