"""Keeps devices measuring exactly when a trial is recording them.

A device starts idle and only measures when told to (see ``device/src/core/Acquisition.h``). It
goes to *recording* when a trial starts recording it and back to *idle* when the trial stops, is
paused or completed. Because a device can reboot, lose its connection or be reached by a
restarted server, what it reports (its ``device.acquisition`` event) is also checked against
what the trials say, whenever it connects or changes:

- a trial records it but it is not recording: it is told to record;
- it is recording but no trial records it: it is told to go idle, so that nothing is ever
  measured for nobody.

A device that is only previewing (the operator checking the sensors) is left alone.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Literal

from app.control.hub import DeviceHub, DeviceNotConnectedError

logger = logging.getLogger(__name__)

type AcquisitionState = Literal["idle", "recording"]

EVENT = "device.acquisition"
COMMAND = "acquisition.set"


class AcquisitionService:
    def __init__(self, hub: DeviceHub, recording_trial: Callable[[str], str | None]) -> None:
        self._hub = hub
        self._recording_trial = recording_trial
        self._task: asyncio.Task | None = None

    async def record(self, device_id: str) -> None:
        """A trial started recording the device."""
        await self._set(device_id, "recording")

    async def release(self, device_id: str) -> None:
        """No trial records the device any more."""
        await self._set(device_id, "idle")

    async def _set(self, device_id: str, state: AcquisitionState) -> None:
        try:
            await self._hub.send_command(device_id, COMMAND, {"state": state})
        except DeviceNotConnectedError:
            # A simulator, or a device that is away: it is brought in line when it connects.
            logger.info("Device %s not reachable, it will be told %s later", device_id, state)

    async def reconcile(self, device_id: str) -> None:
        reported = self._hub.snapshot(device_id).latest.get(EVENT)
        if reported is None:  # A firmware without acquisition control: nothing to align.
            return
        state = reported.data.get("state")
        if self._recording_trial(device_id) is not None:
            if state != "recording":
                logger.info(
                    "Device %s is %s but a trial records it: telling it to record", device_id, state
                )
                await self._set(device_id, "recording")
        elif state == "recording":
            logger.info("Device %s records for no trial: telling it to stop", device_id)
            await self._set(device_id, "idle")

    async def run(self) -> None:
        with self._hub.messages() as queue:
            while True:
                message = await queue.get()
                announced = message.event is not None and message.event.name == EVENT
                if announced or message.connected:
                    try:
                        await self.reconcile(message.device_id)
                    except Exception:
                        logger.exception("Could not align device %s", message.device_id)

    async def start(self) -> None:
        self._task = asyncio.create_task(self.run(), name="acquisition")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
