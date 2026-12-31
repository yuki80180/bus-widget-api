"""Bounded retries for read-only Hokutetsu timetable queries (including search POSTs).

Never use this helper for a request which changes external state or sends a
notification. Respect rate limits, do not retry access denials, and let the
monitor stop rather than compare incomplete data.
"""

from __future__ import annotations

import errno
import math
import socket
import sys
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead, RemoteDisconnected
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

REQUEST_TIMEOUT = 30
RETRY_DELAYS = (5, 15)  # three attempts at most, including the initial request
MAX_RETRY_AFTER = 60
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
RETRYABLE_ERRNO = frozenset({
    errno.ETIMEDOUT, errno.ECONNRESET, errno.ECONNREFUSED,
    errno.ECONNABORTED, errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EPIPE,
})


def retryable_transport_error(exc: Exception) -> bool:
    # HTTPError is a subclass of URLError; classify HTTP responses separately.
    reason = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, (TimeoutError, ConnectionError, RemoteDisconnected, IncompleteRead)):
        return True
    if isinstance(reason, socket.gaierror):
        return reason.errno == socket.EAI_AGAIN
    return isinstance(reason, OSError) and reason.errno in RETRYABLE_ERRNO


def retry_after_seconds(value: str | None) -> int | None:
    """Parse delta-seconds or HTTP-date. Invalid values use ordinary backoff."""
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        # Very large values need not be parsed as arbitrary-size integers.
        return int(value) if len(value) <= 8 else MAX_RETRY_AFTER + 1
    try:
        at = parsedate_to_datetime(value)
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return max(0, math.ceil((at - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def read_official_text(opener, request) -> str:
    path = urlsplit(request.full_url).path
    for attempt in range(len(RETRY_DELAYS) + 1):
        delay = RETRY_DELAYS[attempt] if attempt < len(RETRY_DELAYS) else None
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return response.read().decode(charset)
        except HTTPError as exc:
            status = exc.code
            retry_after = retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
            exc.close()
            if delay is None or status not in RETRYABLE_STATUS:
                raise
            if retry_after is not None:
                if retry_after > MAX_RETRY_AFTER:
                    print(f"Official timetable HTTP {status}: Retry-After exceeds {MAX_RETRY_AFTER}s; stopping.", file=sys.stderr, flush=True)
                    raise
                delay = max(delay, retry_after)
            reason = f"HTTP {status}"
        except (URLError, OSError, IncompleteRead, RemoteDisconnected) as exc:
            if delay is None or not retryable_transport_error(exc):
                raise
            inner = exc.reason if isinstance(exc, URLError) else exc
            reason = type(inner).__name__
        print(
            f"Official timetable {request.get_method()} {path}: {reason}; "
            f"retry {attempt + 1}/{len(RETRY_DELAYS)} in {delay}s.",
            file=sys.stderr, flush=True,
        )
        time.sleep(delay)
    raise AssertionError("unreachable")
