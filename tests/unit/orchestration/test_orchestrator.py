from __future__ import annotations

from datetime import timedelta

import pytest

from datasentinel.contracts import RunStatus
from datasentinel.core.clock import SimulatedClock
from datasentinel.core.errors import PermanentError, TransientError
from datasentinel.orchestration import DAG, Orchestrator, Task, TaskContext, TaskResult
from datasentinel.storage import OperationalStore
from tests.conftest import T0


def ok(rows: int = 1, duration: float = 10.0):  # type: ignore[no-untyped-def]
    def fn(ctx: TaskContext) -> TaskResult:
        return TaskResult(rows_out=rows, duration_s=duration)

    return fn


def test_dag_rejects_cycles_unknown_and_duplicate_tasks() -> None:
    with pytest.raises(ValueError, match="cycle"):
        DAG("d", [Task("a", ok(), upstream=["b"]), Task("b", ok(), upstream=["a"])])
    with pytest.raises(ValueError, match="unknown"):
        DAG("d", [Task("a", ok(), upstream=["zzz"])])
    with pytest.raises(ValueError, match="duplicate"):
        DAG("d", [Task("a", ok()), Task("a", ok())])


def test_topological_order_and_downstream() -> None:
    dag = DAG("d", [Task("c", ok(), upstream=["b"]), Task("b", ok(), upstream=["a"]), Task("a", ok())])
    assert dag.order == ("a", "b", "c")
    assert dag.downstream("a") == {"b", "c"}


def test_transient_failures_are_retried_with_backoff(store: OperationalStore, clock: SimulatedClock) -> None:
    calls = {"n": 0}

    def flaky(ctx: TaskContext) -> TaskResult:
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientError("db timeout")
        return TaskResult(rows_out=5, duration_s=30)

    dag = DAG("d", [Task("flaky", flaky, retries=3, retry_delay=timedelta(minutes=1))])
    result = Orchestrator(store, clock).run(dag, T0)
    statuses = [r.status for r in result.runs]
    assert statuses == [RunStatus.FAILED, RunStatus.FAILED, RunStatus.SUCCESS]
    final = result.final("flaky")
    # Attempts start at interval end (T0 + 1h) and back off 1 min, then 2 min.
    assert final.started_at >= T0 + timedelta(hours=1, minutes=3)
    assert final.duration_s == 30


def test_permanent_failure_is_not_retried_and_blocks_downstream(
    store: OperationalStore, clock: SimulatedClock
) -> None:
    def broken(ctx: TaskContext) -> TaskResult:
        raise PermanentError("contract violated")

    dag = DAG("d", [Task("a", broken, retries=5), Task("b", ok(), upstream=["a"])])
    result = Orchestrator(store, clock).run(dag, T0)
    assert [r.status for r in result.runs] == [RunStatus.FAILED, RunStatus.UPSTREAM_FAILED]
    assert not result.succeeded
    assert len(store.runs(dag_id="d")) == 2


def test_hooks_can_fail_or_stretch_attempts(store: OperationalStore, clock: SimulatedClock) -> None:
    class Hook:
        def before_attempt(self, task: Task, ctx: TaskContext) -> None:
            if task.task_id == "a" and ctx.attempt == 1:
                raise TransientError("injected")

        def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
            return TaskResult(rows_out=result.rows_out, duration_s=(result.duration_s or 0) * 10)

    dag = DAG("d", [Task("a", ok(duration=5), retries=1)])
    result = Orchestrator(store, clock, hooks=[Hook()]).run(dag, T0)
    assert [r.status for r in result.runs] == [RunStatus.FAILED, RunStatus.SUCCESS]
    assert result.final("a").duration_s == 50


def test_rerunning_an_interval_records_new_runs(store: OperationalStore, clock: SimulatedClock) -> None:
    dag = DAG("d", [Task("a", ok())])
    Orchestrator(store, clock).run(dag, T0)
    Orchestrator(store, clock).run(dag, T0)  # a new orchestrator over the same store
    runs = store.runs(dag_id="d")
    assert len(runs) == 2
    assert runs[0].run_id != runs[1].run_id


def test_paused_dag_does_not_run(store: OperationalStore, clock: SimulatedClock) -> None:
    orchestrator = Orchestrator(store, clock)
    orchestrator.pause("d")
    assert orchestrator.run(DAG("d", [Task("a", ok())]), T0).runs == []
    orchestrator.resume("d")
    assert len(orchestrator.run(DAG("d", [Task("a", ok())]), T0).runs) == 1


def test_upstream_results_are_passed_downstream(store: OperationalStore, clock: SimulatedClock) -> None:
    def producer(ctx: TaskContext) -> TaskResult:
        return TaskResult(meta={"dates": ["2026-01-05"]}, duration_s=1)

    seen = {}

    def consumer(ctx: TaskContext) -> TaskResult:
        seen.update(ctx.upstream["p"].meta)
        return TaskResult(duration_s=1)

    Orchestrator(store, clock).run(DAG("d", [Task("p", producer), Task("c", consumer, upstream=["p"])]), T0)
    assert seen == {"dates": ["2026-01-05"]}
