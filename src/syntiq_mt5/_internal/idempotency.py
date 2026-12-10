"""Idempotency keys, comment tags, and the bridge replay cache.

Shared by the session (which prefixes a deterministic tag onto the MT5
comment) and the bridge (which deduplicates ``order_send`` retries by an
``Idempotency-Key`` header). Pure standard library so the bridge stays
dependency-free; the session wraps :class:`ValueError` failures in
``TradeRequestError`` at its public boundary.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

__all__ = [
    "BeginKind",
    "BeginResult",
    "IdempotencyCache",
    "idempotency_tag",
    "request_fingerprint",
    "tagged_comment",
    "validate_idempotency_key",
]

MAX_COMMENT_LENGTH = 31
"""MT5 comment limit, enforced in both characters and UTF-8 bytes."""

MAX_KEY_LENGTH = 128
"""Maximum accepted idempotency-key length in characters."""


def validate_idempotency_key(key: str) -> str:
    """Validate an idempotency key and return it unchanged.

    Args:
        key: Caller-supplied key. Must be non-empty ASCII without whitespace
            and at most 128 characters.

    Raises:
        ValueError: If the key is empty, non-ASCII, contains whitespace, or
            exceeds the length limit.
    """
    if not isinstance(key, str) or not key:
        raise ValueError("idempotency_key must be a non-empty string")
    if len(key) > MAX_KEY_LENGTH:
        raise ValueError(f"idempotency_key exceeds {MAX_KEY_LENGTH} characters")
    if not key.isascii():
        raise ValueError("idempotency_key must contain only ASCII characters")
    if any(character.isspace() for character in key):
        raise ValueError("idempotency_key must not contain whitespace")
    return key


def idempotency_tag(key: str) -> str:
    """Return the deterministic 12-character comment tag for ``key``.

    The tag is ``~`` plus the stripped base64url encoding of an 8-byte
    BLAKE2s digest: identical in every process and on every platform.
    """
    validate_idempotency_key(key)
    digest = hashlib.blake2s(key.encode("ascii"), digest_size=8).digest()
    token = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"~{token}"


def tagged_comment(comment: str, key: str) -> str:
    """Prefix the idempotency tag onto a user comment.

    The tag is a prefix (never a suffix) so broker-appended suffixes such as
    ``[sl]`` cannot truncate it. Composition is
    ``tag + (" " + comment if comment else "")``; the result is validated
    against MT5's 31-character limit in both characters and UTF-8 bytes.

    Raises:
        ValueError: If the key is invalid or the composed comment exceeds
            the limit. The user comment is never truncated or overwritten.
    """
    tag = idempotency_tag(key)
    composed = tag if not comment else f"{tag} {comment}"
    if len(composed) > MAX_COMMENT_LENGTH or (
        len(composed.encode("utf-8")) > MAX_COMMENT_LENGTH
    ):
        raise ValueError(
            "comment plus idempotency tag exceeds MT5's 31-character limit; "
            "shorten the comment or omit the idempotency key"
        )
    return composed


def request_fingerprint(
    operation: str,
    args: Sequence[Any],
    kwargs: Mapping[str, Any],
) -> str:
    """Return a stable SHA-256 fingerprint of one request payload.

    Uses canonical JSON (sorted keys, compact separators) over the decoded
    operation/args/kwargs so identical retries fingerprint identically
    regardless of sender-Side key ordering.

    Raises:
        TypeError: If the payload is not JSON-serialisable.
    """
    canonical = json.dumps(
        {"args": list(args), "kwargs": dict(kwargs), "operation": operation},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class BeginKind(StrEnum):
    """Outcome of :meth:`IdempotencyCache.begin`."""

    RUN = "run"
    """No live entry: the caller must execute and then complete/abort."""

    REPLAY = "replay"
    """A completed entry exists: replay its cached status/body."""

    IN_FLIGHT = "in_flight"
    """Same key+fingerprint already executing (409)."""

    CONFLICT = "conflict"
    """Same key with a different fingerprint (409)."""

    FULL = "full"
    """Cache at capacity with every entry in flight (503)."""


@dataclass(frozen=True, slots=True)
class BeginResult:
    """Decision returned by :meth:`IdempotencyCache.begin`."""

    kind: BeginKind
    status: int = 0
    body: str = ""


@dataclass(slots=True)
class _Entry:
    fingerprint: str
    done: bool
    status: int
    body: str
    expires_at: float


class IdempotencyCache:
    """In-memory deduplication cache for idempotent bridge requests.

    Guarded by its own lightweight lock, deliberately separate from the MT5
    backend lock: ``begin`` is an atomic check-and-insert that returns
    immediately, so a duplicate of an in-flight request is answered with
    ``IN_FLIGHT`` instead of blocking behind the terminal call. Expiry is
    lazy (checked on ``begin``); there is no background thread. Time comes
    from an injectable monotonic clock for deterministic tests.
    """

    def __init__(
        self,
        ttl: float = 600.0,
        max_entries: int = 1024,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create a cache.

        Args:
            ttl: Seconds a completed (or abandoned in-flight) entry replays.
            max_entries: Maximum live entries; oldest completed entries are
                evicted first. In-flight entries are never evicted.
            clock: Monotonic time source, injectable for tests.
        """
        self._ttl = ttl
        self._max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _Entry] = OrderedDict()

    def begin(self, key: str, fingerprint: str) -> BeginResult:
        """Atomically claim ``key`` or report why the request must not run."""
        now = self._clock()
        with self._lock:
            self._purge_expired(now)
            entry = self._entries.get(key)
            if entry is not None:
                if entry.fingerprint != fingerprint:
                    return BeginResult(BeginKind.CONFLICT)
                if entry.done:
                    return BeginResult(BeginKind.REPLAY, entry.status, entry.body)
                return BeginResult(BeginKind.IN_FLIGHT)
            if len(self._entries) >= self._max_entries and not self._evict_oldest():
                return BeginResult(BeginKind.FULL)
            self._entries[key] = _Entry(
                fingerprint=fingerprint,
                done=False,
                status=0,
                body="",
                expires_at=now + self._ttl,
            )
            return BeginResult(BeginKind.RUN)

    def complete(self, key: str, fingerprint: str, status: int, body: str) -> None:
        """Store the exact response for ``key`` as a replayable DONE entry."""
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = _Entry(fingerprint, False, status, body, now + self._ttl)
                self._entries[key] = entry
            else:
                entry.status = status
                entry.body = body
                entry.done = True
                entry.expires_at = now + self._ttl
                self._entries.move_to_end(key)

    def abort(self, key: str) -> None:
        """Drop an in-flight entry (e.g. lock-timeout) so a retry can run."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and not entry.done:
                del self._entries[key]

    def _purge_expired(self, now: float) -> None:
        expired = [
            key for key, entry in self._entries.items() if entry.expires_at <= now
        ]
        for key in expired:
            del self._entries[key]

    def _evict_oldest(self) -> bool:
        for key, entry in self._entries.items():
            if entry.done:
                del self._entries[key]
                return True
        return False
