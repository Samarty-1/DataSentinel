"""Identifier generation.

Simulated runs must be reproducible, so IDs come from an :class:`IdFactory` that can be seeded.
Unseeded factories use the OS random source.
"""

from __future__ import annotations

import hashlib
import random
import threading
import uuid


class IdFactory:
    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed) if seed is not None else None
        self._lock = threading.Lock()

    def new(self, prefix: str = "") -> str:
        if self._rng is None:
            value = uuid.uuid4()
        else:
            with self._lock:
                value = uuid.UUID(int=self._rng.getrandbits(128), version=4)
        return f"{prefix}{value.hex}" if prefix else value.hex


def stable_id(*parts: object) -> str:
    """Deterministic ID from its parts: same inputs, same ID, on every machine."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return digest[:32]
