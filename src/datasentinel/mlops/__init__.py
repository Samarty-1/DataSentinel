"""MLOps for the detection models: experiment tracking, a model registry and drift monitoring.

Champion-challenger comparison needs ground truth, so it lives in ``evaluation.challenger``.
"""

from datasentinel.mlops.drift import drift_report, input_drift, psi
from datasentinel.mlops.registry import ModelRegistry, ModelVersion, Stage
from datasentinel.mlops.store import MLOpsStore
from datasentinel.mlops.tracking import Tracker

DETECTOR_MODEL = "detector"

__all__ = [
    "DETECTOR_MODEL",
    "MLOpsStore",
    "ModelRegistry",
    "ModelVersion",
    "Stage",
    "Tracker",
    "drift_report",
    "input_drift",
    "psi",
]
