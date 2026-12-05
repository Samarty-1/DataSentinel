"""Register a Debezium connector without sending database credentials to Connect."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from datasentinel.core.config import Settings
from datasentinel.ingestion.cdc import debezium_postgres_config

RETRYABLE = {409, 429, 500, 502, 503, 504}


class ConnectError(RuntimeError):
    """Registration or startup failed. Details from Connect may contain credentials."""


def _request(url: str, method: str, timeout: float, config: dict[str, str] | None = None) -> tuple[int, Any]:
    req = Request(  # noqa: S310 - register_connector restricts the scheme to HTTP(S)
        url,
        data=json.dumps(config).encode() if config is not None else None,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method=method,
    )
    try:
        with urlopen(req, timeout=min(timeout, 5.0)) as response:  # noqa: S310 - HTTP(S) settings
            return response.status, json.load(response)
    except HTTPError as exc:
        exc.close()
        return exc.code, None
    except (URLError, TimeoutError):
        return 503, None
    except ValueError:
        raise ConnectError("Kafka Connect returned an invalid JSON response") from None


def _until(deadline: float, what: str, attempt: Callable[[float], bool]) -> None:
    while (remaining := deadline - time.monotonic()) > 0:
        if attempt(remaining):
            return
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    raise ConnectError(f"timed out waiting for {what}")


def register_connector(base_url: str, name: str, config: dict[str, str], *, wait_seconds: float) -> None:
    """Converge the named connector and wait until the connector and its tasks are running."""
    endpoint = urlsplit(base_url)
    if endpoint.scheme not in {"http", "https"} or not endpoint.netloc or endpoint.query or endpoint.fragment:
        raise ConnectError("Kafka Connect needs an HTTP(S) base URL")
    url = f"{base_url.rstrip('/')}/connectors/{quote(name, safe='')}"
    deadline = time.monotonic() + wait_seconds

    def configure(remaining: float) -> bool:
        code, current = _request(f"{url}/config", "GET", remaining)
        if code in RETRYABLE:
            return False
        if code == 200 and not isinstance(current, dict):
            raise ConnectError("Kafka Connect returned an invalid connector configuration")
        if code == 200 and isinstance(current, dict) and all(current.get(k) == v for k, v in config.items()):
            return True
        if code not in (200, 404):
            raise ConnectError(f"Kafka Connect config lookup failed (HTTP {code})")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        code, _ = _request(f"{url}/config", "PUT", remaining, config)
        if code in RETRYABLE:
            return False
        if code not in (200, 201):
            raise ConnectError(f"Kafka Connect registration failed (HTTP {code})")
        return True

    def running(remaining: float) -> bool:
        code, document = _request(f"{url}/status", "GET", remaining)
        if code == 404 or code in RETRYABLE:
            return False
        if code != 200 or not isinstance(document, dict):
            raise ConnectError(f"Kafka Connect status lookup failed (HTTP {code})")
        connector, entries = document.get("connector"), document.get("tasks")
        if not isinstance(connector, dict) or not isinstance(entries, list):
            raise ConnectError("Kafka Connect returned an invalid connector status")
        tasks = [entry.get("state") for entry in entries if isinstance(entry, dict)]
        state = connector.get("state")
        if state == "FAILED" or "FAILED" in tasks:
            raise ConnectError("Debezium failed to start; inspect connector status in Kafka Connect")
        return state == "RUNNING" and bool(tasks) and len(tasks) == len(entries) and set(tasks) == {"RUNNING"}

    _until(deadline, "Kafka Connect registration", configure)
    _until(deadline, "the Debezium connector and its tasks to run", running)


def register_from_settings(settings: Settings) -> None:
    tables = [table.strip() for table in settings.cdc_tables.split(",") if table.strip()]
    if not tables:
        raise ConnectError("DS_CDC_TABLES needs at least one schema-qualified table")
    register_connector(
        str(settings.cdc_connect_url),
        settings.cdc_connector_name,
        debezium_postgres_config(
            topic_prefix=settings.cdc_topic_prefix,
            tables=tables,
            slot=settings.cdc_slot,
            database=settings.cdc_database,
            host=settings.cdc_host,
            port=settings.cdc_port,
            user=settings.cdc_user,
        ),
        wait_seconds=settings.cdc_wait_seconds,
    )
