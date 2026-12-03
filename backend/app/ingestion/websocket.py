import logging
from collections.abc import AsyncIterator, Callable

from fastapi import WebSocket, WebSocketDisconnect

from app.domain import Measurement
from app.ingestion.base import DataSource
from app.ingestion.protocol import DeviceEvent, ProtocolError, parse_items

logger = logging.getLogger(__name__)


class WebSocketSource(DataSource):
    """Measurements sent by a physical device over an (already accepted) websocket.

    Malformed frames are reported back to the device and skipped; they never end the stream.
    Events (state, logs...) are handed to ``on_event`` as they arrive.
    """

    source_name = "websocket"

    def __init__(
        self,
        websocket: WebSocket,
        device_id: str,
        on_event: Callable[[DeviceEvent], None] | None = None,
    ) -> None:
        self._websocket = websocket
        self._device_id = device_id
        self._on_event = on_event

    @property
    def device_id(self) -> str:
        return self._device_id

    async def stream(self) -> AsyncIterator[Measurement]:
        while True:
            try:
                frame = await self._websocket.receive_text()
            except WebSocketDisconnect:
                logger.info("Device %s disconnected", self._device_id)
                return
            try:
                parsed = parse_items(frame, self._device_id, {"source": self.source_name})
            except ProtocolError as exc:
                logger.warning("Invalid frame from %s: %s", self._device_id, exc)
                await self._websocket.send_json({"status": "error", "detail": str(exc)})
                continue
            if self._on_event:
                for event in parsed.events:
                    self._on_event(event)
            for measurement in parsed.measurements:
                yield measurement
