"""Two-way link with the devices that are connected: what they report, what we ask of them.

Devices send *events* next to their measurements (their state, a log, diagnosis results...).
They are not measurements: nothing is stored in the database. The hub keeps the latest value
of each event and a short history (so a page opened later shows what just happened), and fans
every new event out to whoever watches the device. In the other direction, *commands* are
forwarded to the device's websocket.
"""

import asyncio
import secrets
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.broadcast import Broadcaster
from app.domain.measurement import utc_now

type Retain = Literal["history", "latest", "none"]
"""What the hub remembers of an event: every occurrence (``history``, the default), only the
most recent one (``latest``, for state) or nothing at all (``none``, for live streams)."""

type Send = Callable[[dict[str, Any]], Awaitable[None]]

HISTORY_SIZE = 400


class DeviceNotConnectedError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class StoredEvent:
    name: str
    data: dict[str, Any]
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class DeviceMessage:
    """Something that happened to a device, as announced to watchers."""

    device_id: str
    kind: Literal["event", "connection"]
    timestamp: datetime
    event: StoredEvent | None = None
    connected: bool | None = None


@dataclass(frozen=True, slots=True)
class DeviceSnapshot:
    connected: bool
    latest: dict[str, StoredEvent]
    history: list[StoredEvent]


@dataclass
class _Session:
    send: Send
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class _Memory:
    latest: dict[str, StoredEvent] = field(default_factory=dict)
    history: deque[StoredEvent] = field(default_factory=lambda: deque(maxlen=HISTORY_SIZE))


class DeviceHub:
    def __init__(self, clock: Callable[[], datetime] = utc_now) -> None:
        self._clock = clock
        self._sessions: dict[str, _Session] = {}
        self._memory: dict[str, _Memory] = {}
        self._bus = Broadcaster[DeviceMessage]()

    # --- Connections -------------------------------------------------------------------

    @contextmanager
    def attach(self, device_id: str, send: Send) -> Iterator[None]:
        """Register a device that accepts commands, for as long as it stays connected."""
        session = _Session(send)
        self._sessions[device_id] = session
        self._bus.publish(DeviceMessage(device_id, "connection", self._clock(), connected=True))
        try:
            yield
        finally:
            if self._sessions.get(device_id) is session:
                del self._sessions[device_id]
                self._bus.publish(
                    DeviceMessage(device_id, "connection", self._clock(), connected=False)
                )

    def is_controllable(self, device_id: str) -> bool:
        return device_id in self._sessions

    # --- Events, from the device -------------------------------------------------------

    def publish_event(
        self, device_id: str, name: str, data: dict[str, Any], retain: Retain = "history"
    ) -> None:
        event = StoredEvent(name, data, self._clock())
        memory = self._memory.setdefault(device_id, _Memory())
        if retain == "latest":
            memory.latest[name] = event
        elif retain == "history":
            memory.history.append(event)
        self._bus.publish(DeviceMessage(device_id, "event", event.timestamp, event=event))

    def snapshot(self, device_id: str) -> DeviceSnapshot:
        memory = self._memory.get(device_id, _Memory())
        return DeviceSnapshot(
            connected=device_id in self._sessions,
            latest=dict(memory.latest),
            history=list(memory.history),
        )

    def messages(self):
        """Context manager giving a queue of every message, for all devices."""
        return self._bus.queue()

    # --- Commands, to the device -------------------------------------------------------

    async def send_command(self, device_id: str, command: str, args: dict[str, Any]) -> str:
        """Forward a command; returns its id, which the device repeats in its ``ack`` event."""
        session = self._sessions.get(device_id)
        if session is None:
            raise DeviceNotConnectedError(device_id)
        command_id = secrets.token_hex(4)
        async with session.lock:
            await session.send({"command": command, "id": command_id, "args": args})
        return command_id
