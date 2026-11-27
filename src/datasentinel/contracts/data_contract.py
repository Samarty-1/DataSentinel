"""Versioned data contracts.

A contract describes one source entity: its fields, types, nullability, accepted values, ranges, key
and freshness SLA. Ingestion enforces the *structure* (fields and types); the silver layer enforces the
*semantics* (accepted values and ranges) and quarantines what fails.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import pyarrow as pa
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

FieldType = Literal["string", "int", "float", "bool", "timestamp"]

_ARROW: dict[str, pa.DataType] = {
    "string": pa.string(),
    "int": pa.int64(),
    "float": pa.float64(),
    "bool": pa.bool_(),
    "timestamp": pa.timestamp("us", tz="UTC"),
}


class FieldSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: FieldType
    nullable: bool = False
    accepted_values: tuple[str, ...] | None = None
    min: float | None = None
    max: float | None = None
    max_length: int | None = Field(default=None, ge=1)


class DataContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: int = Field(ge=1)
    owner: str
    primary_key: str
    event_time_field: str
    freshness_sla_minutes: int = Field(ge=1)
    fields: dict[str, FieldSpec]

    @model_validator(mode="after")
    def _keys_are_fields(self) -> DataContract:
        for name in (self.primary_key, self.event_time_field):
            if name not in self.fields:
                raise ValueError(f"{name} is not a field of {self.name}")
        if self.fields[self.event_time_field].type != "timestamp":
            raise ValueError("event_time_field must be a timestamp")
        return self

    @classmethod
    def load(cls, path: Path) -> DataContract:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    def arrow_schema(self) -> pa.Schema:
        return pa.schema(
            [pa.field(name, _ARROW[spec.type], nullable=spec.nullable) for name, spec in self.fields.items()]
        )

    # validation ------------------------------------------------------------------------------

    def structural_errors(self, payload: dict[str, Any]) -> list[str]:
        errors = [f"missing field {name}" for name in self.fields if name not in payload]
        errors += [f"unexpected field {name}" for name in payload if name not in self.fields]
        for name, spec in self.fields.items():
            if name not in payload:
                continue
            value = payload[name]
            if value is None:
                if not spec.nullable:
                    errors.append(f"{name} is null")
                continue
            if not _type_ok(spec.type, value):
                errors.append(f"{name} is not {spec.type}: {value!r:.40}")
        return errors

    def semantic_errors(self, payload: dict[str, Any]) -> list[str]:
        """Checks beyond structure. Assumes :meth:`structural_errors` returned nothing."""
        errors = []
        for name, spec in self.fields.items():
            value = payload.get(name)
            if value is None:
                continue
            if spec.accepted_values is not None and str(value) not in spec.accepted_values:
                errors.append(f"{name} not in accepted values: {value!r:.40}")
            if spec.type in ("int", "float"):
                number = float(value)
                if spec.min is not None and number < spec.min:
                    errors.append(f"{name} below min {spec.min}: {number}")
                if spec.max is not None and number > spec.max:
                    errors.append(f"{name} above max {spec.max}: {number}")
            if spec.max_length is not None and spec.type == "string" and len(str(value)) > spec.max_length:
                errors.append(f"{name} longer than {spec.max_length}")
        return errors


def _type_ok(kind: str, value: Any) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "float":
        return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
    if kind == "timestamp":
        return isinstance(value, str) and parse_timestamp(value) is not None
    raise ValueError(f"unknown field type {kind}")


def parse_timestamp(value: str) -> datetime | None:
    """Parse an ISO-8601 timestamp that carries an offset; ``None`` if invalid or naive."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed
