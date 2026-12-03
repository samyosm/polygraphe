import json
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, WebSocket, status

from app.api.deps import OperatorDep, ServicesDep, require_device_token
from app.api.schemas import CommandIn, CommandOut, DeviceOut
from app.api.streaming import send_until_disconnect
from app.control import DeviceNotConnectedError, StoredEvent
from app.ingestion.protocol import DeviceEvent
from app.ingestion.websocket import WebSocketSource

logger = logging.getLogger(__name__)

router = APIRouter(tags=["devices"])

DeviceId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]

# A command is a few settings, never data: refuse anything large.
MAX_COMMAND_BYTES = 4096


@router.websocket("/ws/devices/{device_id}", dependencies=[Depends(require_device_token)])
async def device_stream(websocket: WebSocket, device_id: DeviceId, services: ServicesDep) -> None:
    await websocket.accept()
    logger.info("Device %s connected", device_id)

    def on_event(event: DeviceEvent) -> None:
        data = event.data
        if event.name == "oximeter.raw":
            # The device processes nothing: its samples are processed here, and what comes
            # out (live waveform, results) reaches the watchers from there.
            services.oximeter.handle(device_id, data)
            return
        if event.name == "gsr.state":
            data = services.gsr_reading(device_id, data)
        services.hub.publish_event(device_id, event.name, data, event.retain)

    source = WebSocketSource(websocket, device_id, on_event)
    with services.hub.attach(device_id, websocket.send_json):
        await services.ingestion.consume(source)


@router.get("/devices")
async def list_devices(services: ServicesDep) -> list[DeviceOut]:
    """Devices currently sending data."""
    return [
        DeviceOut.from_domain(d, services.hub.is_controllable(d.id)) for d in services.devices.all()
    ]


@router.post(
    "/devices/{device_id}/commands",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[OperatorDep],
)
async def send_command(device_id: DeviceId, body: CommandIn, services: ServicesDep) -> CommandOut:
    """Ask a connected device to do something (diagnose, calibrate, change a setting...).

    The device answers with an ``ack`` event, then reports what it does through its events.
    """
    if len(json.dumps(body.args)) > MAX_COMMAND_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Command too large")
    try:
        command_id = await services.hub.send_command(device_id, body.command, body.args)
    except DeviceNotConnectedError:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="This device is not connected or takes no commands"
        ) from None
    return CommandOut(id=command_id)


def _event_json(event: StoredEvent) -> dict[str, Any]:
    return {"name": event.name, "data": event.data, "timestamp": event.timestamp.isoformat()}


@router.websocket("/devices/{device_id}/live")
async def device_live(websocket: WebSocket, device_id: DeviceId, services: ServicesDep) -> None:
    """What a device reports: a ``snapshot`` first (its latest state and recent history), then
    every ``event`` as it happens and ``connection`` changes."""
    await websocket.accept()

    async def messages() -> AsyncIterator[dict]:
        # Subscribe before taking the snapshot, so nothing falls in between (a few events
        # may then appear twice, which watchers tolerate).
        with services.hub.messages() as queue:
            snapshot = services.hub.snapshot(device_id)
            yield {
                "kind": "snapshot",
                "connected": snapshot.connected,
                "controllable": services.hub.is_controllable(device_id),
                "latest": {name: _event_json(e) for name, e in snapshot.latest.items()},
                "history": [_event_json(e) for e in snapshot.history],
            }
            while True:
                message = await queue.get()
                if message.device_id != device_id:
                    continue
                if message.event is not None:
                    yield {"kind": "event", **_event_json(message.event)}
                else:
                    yield {"kind": "connection", "connected": message.connected}

    await send_until_disconnect(websocket, messages())
