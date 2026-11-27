"""Enforce the package dependency rules in docs/architecture/SERVICE_BOUNDARIES.md."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "datasentinel"
GROUND_TRUTH = "datasentinel.simulation.ground_truth"
MAY_SEE_GROUND_TRUTH = {"simulation", "evaluation"}
LEAF_PACKAGES = {"core", "contracts"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _modules() -> list[tuple[str, Path]]:
    result = []
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC)
        package = rel.parts[0] if len(rel.parts) > 1 else ""
        result.append((package, path))
    return result


def test_source_tree_is_found() -> None:
    assert any(package == "core" for package, _ in _modules())


def test_only_simulation_and_evaluation_import_ground_truth() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for package, path in _modules()
        if package not in MAY_SEE_GROUND_TRUTH
        and any(name == GROUND_TRUTH or name.startswith(GROUND_TRUTH + ".") for name in _imports(path))
    ]
    assert offenders == []


def test_leaf_packages_import_no_other_domain() -> None:
    offenders = []
    for package, path in _modules():
        if package not in LEAF_PACKAGES:
            continue
        for name in _imports(path):
            if name.startswith("datasentinel."):
                target = name.split(".")[1]
                if target not in LEAF_PACKAGES or (package == "core" and target == "contracts"):
                    offenders.append(f"{path.relative_to(SRC)} -> {name}")
    assert offenders == []


def test_agents_never_import_the_executor() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for package, path in _modules()
        if package == "agents" and any(n.startswith("datasentinel.recovery.executor") for n in _imports(path))
    ]
    assert offenders == []
