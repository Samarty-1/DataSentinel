"""API keys with roles, deny by default, and a per-key token-bucket rate limit.

Keys come from ``DS_API_KEYS`` as ``role:key`` pairs separated by commas, e.g.
``viewer:abc,operator:def,admin:ghi``. With no keys configured every request is refused.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum

from fastapi import Depends, Header, HTTPException, status


class Role(IntEnum):
    VIEWER = 1
    OPERATOR = 2
    ADMIN = 3


@dataclass
class KeyRing:
    keys: dict[str, Role] = field(default_factory=dict)  # sha256(key) -> role

    @classmethod
    def from_env(cls, value: str | None = None) -> KeyRing:
        raw = os.environ.get("DS_API_KEYS", "") if value is None else value
        ring = cls()
        for pair in filter(None, (p.strip() for p in raw.split(","))):
            role, _, key = pair.partition(":")
            if not key or role.upper() not in Role.__members__:
                raise ValueError(f"bad DS_API_KEYS entry {role!r}: expected role:key")
            ring.keys[_digest(key)] = Role[role.upper()]
        return ring

    def role_of(self, key: str) -> Role | None:
        digest = _digest(key)
        for known, role in self.keys.items():
            if hmac.compare_digest(known, digest):
                return role
        return None


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class RateLimiter:
    def __init__(self, per_minute: int = 120) -> None:
        self.capacity = float(per_minute)
        self.rate = per_minute / 60.0
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, identity: str) -> bool:
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(identity, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens < 1:
                self._buckets[identity] = (tokens, now)
                return False
            self._buckets[identity] = (tokens - 1, now)
            return True


@dataclass(frozen=True)
class Caller:
    role: Role
    identity: str


def require(minimum: Role, ring: KeyRing, limiter: RateLimiter):  # type: ignore[no-untyped-def]
    def dependency(x_api_key: str = Header(default="")) -> Caller:
        role = ring.role_of(x_api_key) if x_api_key else None
        if role is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or unknown API key")
        identity = _digest(x_api_key)[:12]
        if not limiter.allow(identity):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "rate limit exceeded")
        if role < minimum:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role {minimum.name.lower()}")
        return Caller(role, identity)

    return Depends(dependency)
