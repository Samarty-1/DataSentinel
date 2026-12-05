"""The CDC command talks to Connect without exposing a database password."""

from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import pytest

from datasentinel.cli.main import main
from datasentinel.ingestion import connect


class Response(BytesIO):
    def __init__(self, status: int, body: object) -> None:
        super().__init__(json.dumps(body).encode())
        self.status = status


RUNNING = {"connector": {"state": "RUNNING"}, "tasks": [{"state": "RUNNING"}]}


def test_cdc_registers_from_settings_and_skips_an_identical_update(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DS_CDC_CONNECT_URL", "http://connect.example:8083")
    monkeypatch.setenv("DS_CDC_CONNECTOR_NAME", "shop-source")
    monkeypatch.setenv("DS_CDC_HOST", "shop.example")
    monkeypatch.setenv("DS_CDC_TABLES", "public.customers, public.accounts")
    monkeypatch.setenv("DS_PG_PASSWORD", "must-stay-in-connect")
    with patch.object(
        connect,
        "urlopen",
        side_effect=[HTTPError("", 404, "", {}, None), Response(201, {}), Response(200, RUNNING)],
    ) as http:
        assert main(["cdc"]) == 0
    get, put, status = (call.args[0] for call in http.call_args_list)
    assert get.full_url == "http://connect.example:8083/connectors/shop-source/config"
    assert (get.get_method(), put.get_method(), status.get_method()) == ("GET", "PUT", "GET")
    assert status.full_url.endswith("/shop-source/status")
    config = json.loads(put.data)
    assert config["database.hostname"] == "shop.example"
    assert config["table.include.list"] == "public.customers,public.accounts"
    assert config["database.password"] == "${env:DS_PG_PASSWORD}"
    assert config["slot.drop.on.stop"] == "false"
    with patch.object(
        connect, "urlopen", side_effect=[Response(200, config), Response(200, RUNNING)]
    ) as http:
        assert main(["cdc"]) == 0
    assert all(call.args[0].get_method() == "GET" for call in http.call_args_list)


def test_registration_retries_startup_and_rebalancing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connect.time, "sleep", lambda _: None)
    conflict = HTTPError("", 409, "", {}, None)
    with patch.object(
        connect,
        "urlopen",
        side_effect=[
            URLError("not ready"),
            Response(200, {"old": "value"}),
            conflict,
            Response(200, {"old": "value"}),
            Response(200, {}),
            Response(200, {"connector": {"state": "RUNNING"}, "tasks": []}),
            Response(200, RUNNING),
        ],
    ) as http:
        connect.register_connector("http://connect:8083", "cdc", {"new": "value"}, wait_seconds=10)
    assert [call.args[0].get_method() for call in http.call_args_list] == [
        "GET",
        "GET",
        "PUT",
        "GET",
        "PUT",
        "GET",
        "GET",
    ]


def test_failed_connector_does_not_print_worker_trace(capsys: pytest.CaptureFixture[str]) -> None:
    failed = {"connector": {"state": "RUNNING"}, "tasks": [{"state": "FAILED", "trace": "sensitive"}]}
    with patch.object(
        connect, "urlopen", side_effect=[Response(200, {}), Response(200, {}), Response(200, failed)]
    ):
        assert main(["cdc"]) == 1
    stderr = capsys.readouterr().err
    assert "Debezium failed to start" in stderr
    assert "sensitive" not in stderr
