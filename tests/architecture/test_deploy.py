"""Deployment manifests: pinned images, no credentials in Kubernetes files, one source of init SQL.

These run without Docker or a cluster. The live checks are tests/integration/test_standard_profile.py
and test_cdc_debezium.py on the Compose stack.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
K8S = sorted((DEPLOY / "k8s").glob("*.yaml"))


def _documents() -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for path in [*K8S, DEPLOY / "compose" / "docker-compose.yml"]:
        docs.extend(d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d)
    return docs


def _walk(node: Any, key: str) -> list[Any]:
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                found.append(v)
            found.extend(_walk(v, key))
    elif isinstance(node, list):
        for item in node:
            found.extend(_walk(item, key))
    return found


def test_every_image_is_pinned_to_a_version() -> None:
    images = [i for doc in _documents() for i in _walk(doc, "image")]
    assert images
    for image in images:
        name, _, tag = image.rpartition(":")
        assert name, f"unpinned image {image}"
        assert tag not in ("", "latest"), f"unpinned image {image}"


def test_kubernetes_secrets_come_from_the_secret_object() -> None:
    secret_names = re.compile(r"PASSWORD|SECRET|API_KEYS", re.IGNORECASE)
    for path in K8S:
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            for env in _walk(doc, "env"):
                for var in env:
                    if secret_names.search(var["name"]):
                        assert "valueFrom" in var, f"{path.name}: {var['name']} has a literal value"
    assert (DEPLOY / "k8s" / "secrets.env.example").exists()


def test_init_sql_is_the_same_for_compose_and_kubernetes() -> None:
    # Kustomize cannot read files outside deploy/k8s, so the file is copied; the copies must agree.
    compose = (DEPLOY / "compose" / "init.sql").read_text(encoding="utf-8")
    assert (DEPLOY / "k8s" / "init.sql").read_text(encoding="utf-8") == compose
