"""Process metrics with Prometheus exposition.

Each :class:`Telemetry` owns its own registry so tests and parallel simulations never share counters.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

LATENCY_BUCKETS = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)


class Telemetry:
    def __init__(self, namespace: str = "datasentinel") -> None:
        self.registry = CollectorRegistry()
        self._ns = namespace
        self._counters: dict[str, Counter] = {}
        self._gauges: dict[str, Gauge] = {}
        self._histograms: dict[str, Histogram] = {}

    def counter(self, name: str, doc: str, labels: tuple[str, ...] = ()) -> Counter:
        if name not in self._counters:
            self._counters[name] = Counter(name, doc, labels, namespace=self._ns, registry=self.registry)
        return self._counters[name]

    def gauge(self, name: str, doc: str, labels: tuple[str, ...] = ()) -> Gauge:
        if name not in self._gauges:
            self._gauges[name] = Gauge(name, doc, labels, namespace=self._ns, registry=self.registry)
        return self._gauges[name]

    def histogram(self, name: str, doc: str, labels: tuple[str, ...] = ()) -> Histogram:
        if name not in self._histograms:
            self._histograms[name] = Histogram(
                name, doc, labels, namespace=self._ns, registry=self.registry, buckets=LATENCY_BUCKETS
            )
        return self._histograms[name]

    def exposition(self) -> bytes:
        return generate_latest(self.registry)
