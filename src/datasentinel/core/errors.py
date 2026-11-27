"""Domain exceptions.

Errors are split by whether retrying can help, because retry policies and DLQ routing depend on it.
"""

from __future__ import annotations


class DataSentinelError(Exception):
    """Base class for all platform errors."""


class TransientError(DataSentinelError):
    """A failure that may succeed if retried (timeouts, rate limits, lock contention)."""


class PermanentError(DataSentinelError):
    """A failure that retrying cannot fix (invalid data, contract violations, bad configuration)."""


class ContractViolation(PermanentError):
    """A record or dataset does not satisfy its data contract."""

    def __init__(self, contract: str, reasons: list[str]) -> None:
        self.contract = contract
        self.reasons = reasons
        super().__init__(f"{contract}: {'; '.join(reasons)}")


class ConfigurationError(PermanentError):
    """The platform is misconfigured."""


class PolicyDenied(PermanentError):
    """A recovery action was refused by the policy engine."""
