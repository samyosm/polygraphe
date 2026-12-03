"""Wire format between the device and the server.

Each websocket text frame is JSON, either a single message or a list of messages::

    {"type": "heart_rate", "value": 72.5}
    {"type": "gsr", "fields": {"conductance": 3.1, "raw": 512}, "timestamp": 1727600000123}
    [{"type": "spo2", "value": 98}, {"type": "heart_rate", "value": 71}]

``timestamp`` is optional (defaults to reception time) and may be ISO 8601 or a Unix
epoch in seconds or milliseconds. Timestamps without a timezone are taken as UTC.

A frame may also carry *events*: what the device says about itself (its state, a log, the
results of a diagnosis), as opposed to what it measures. They are not stored; the server only
relays them to the people watching the device::

    {"event": "oximeter.state", "data": {"mode": "cycle", "phase": "ir"}, "retain": "latest"}

``retain`` tells the server what to remember: ``history`` (the default) every occurrence,
``latest`` only the most recent one, ``none`` nothing (live streams).
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from app.control import Retain
from app.domain import FieldValue, Measurement
from app.domain.measurement import DEFAULT_FIELD, utc_now

Name = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")]


class ProtocolError(ValueError):
    """The device sent something that does not follow the protocol."""


class MeasurementMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Name
    value: FieldValue | None = None
    fields: dict[Name, FieldValue] | None = None
    timestamp: datetime | None = None
    tags: dict[Name, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _exactly_one_payload(self) -> Self:
        if (self.value is None) == (self.fields is None):
            raise ValueError("exactly one of 'value' or 'fields' must be given")
        if self.fields is not None and not self.fields:
            raise ValueError("'fields' must not be empty")
        return self

    def to_measurement(self, device_id: str, extra_tags: dict[str, str]) -> Measurement:
        timestamp = self.timestamp or utc_now()
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        return Measurement(
            kind=self.type,
            device_id=device_id,
            fields=self.fields if self.fields is not None else {DEFAULT_FIELD: self.value},
            timestamp=timestamp,
            tags={**self.tags, **extra_tags},
        )


class EventMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Name
    data: dict[str, Any] = Field(default_factory=dict)
    retain: Literal["history", "latest", "none"] = "history"


@dataclass(frozen=True, slots=True)
class DeviceEvent:
    name: str
    data: dict[str, Any]
    retain: Retain


@dataclass(frozen=True, slots=True)
class ParsedFrame:
    measurements: list[Measurement] = field(default_factory=list)
    events: list[DeviceEvent] = field(default_factory=list)


_Payload = TypeAdapter(MeasurementMessage | EventMessage | list[MeasurementMessage | EventMessage])


def parse_items(
    frame: str | bytes, device_id: str, extra_tags: dict[str, str] | None = None
) -> ParsedFrame:
    """Everything a frame carries: its measurements and its events."""
    try:
        payload = _Payload.validate_json(frame)
    except ValidationError as exc:
        raise ProtocolError(str(exc)) from exc
    items = payload if isinstance(payload, list) else [payload]
    parsed = ParsedFrame()
    for item in items:
        if isinstance(item, EventMessage):
            parsed.events.append(DeviceEvent(item.event, item.data, item.retain))
        else:
            parsed.measurements.append(item.to_measurement(device_id, extra_tags or {}))
    return parsed


def parse_frame(
    frame: str | bytes, device_id: str, extra_tags: dict[str, str] | None = None
) -> list[Measurement]:
    """The measurements of a frame (see :func:`parse_items` for the events too)."""
    return parse_items(frame, device_id, extra_tags).measurements
