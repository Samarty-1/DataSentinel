"""OpenAI-compatible client for a local model server (LM Studio, Ollama, vLLM).

Every call returns JSON validated against a JSON schema the server enforces, and every call is
counted against a :class:`Budget`. Exceeding the budget raises :class:`BudgetExceeded`; callers turn
that into an escalation, never a guess.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


@dataclass
class Budget:
    max_calls: int = 6
    max_tokens: int = 24_000
    max_seconds: float = 180.0
    calls: int = 0
    tokens: int = 0
    seconds: float = 0.0

    def charge(self, tokens: int, seconds: float) -> None:
        self.calls += 1
        self.tokens += tokens
        self.seconds += seconds

    def check(self) -> None:
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"call budget {self.max_calls} spent")
        if self.tokens >= self.max_tokens:
            raise BudgetExceeded(f"token budget {self.max_tokens} spent")
        if self.seconds >= self.max_seconds:
            raise BudgetExceeded(f"time budget {self.max_seconds}s spent")


@dataclass
class CallRecord:
    name: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float
    ok: bool
    error: str | None = None


class LLMClient(Protocol):
    model: str

    def complete_json(
        self, name: str, system: str, user: str, schema: dict[str, Any], budget: Budget
    ) -> dict[str, Any]: ...


@dataclass
class OpenAICompatibleClient:
    base_url: str = "http://127.0.0.1:1235/v1"
    model: str = "gemma-4-12b-it-qat"
    temperature: float = 0.0
    max_tokens: int = 1_200
    reasoning_effort: str | None = "none"
    timeout_s: float = 120.0
    records: list[CallRecord] = field(default_factory=list)

    def complete_json(
        self, name: str, system: str, user: str, schema: dict[str, Any], budget: Budget
    ) -> dict[str, Any]:
        budget.check()
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": name, "strict": True, "schema": schema},
            },
        }
        if self.reasoning_effort is not None:
            body["reasoning_effort"] = self.reasoning_effort
        started = time.perf_counter()
        try:
            response = httpx.post(f"{self.base_url}/chat/completions", json=body, timeout=self.timeout_s)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            elapsed = time.perf_counter() - started
            budget.charge(0, elapsed)
            self.records.append(CallRecord(name, 0, 0, elapsed, False, str(exc)))
            raise LLMError(f"{name}: {exc}") from exc
        elapsed = time.perf_counter() - started
        usage = payload.get("usage") or {}
        prompt, completion = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        budget.charge(prompt + completion, elapsed)
        content = (payload.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        try:
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise TypeError("top-level JSON is not an object")
        except (json.JSONDecodeError, TypeError) as exc:
            self.records.append(CallRecord(name, prompt, completion, elapsed, False, f"invalid JSON: {exc}"))
            raise LLMError(f"{name}: invalid JSON ({exc}): {content[:200]!r}") from exc
        self.records.append(CallRecord(name, prompt, completion, elapsed, True))
        return parsed
