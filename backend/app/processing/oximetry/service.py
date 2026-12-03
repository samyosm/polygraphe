"""Connects the oximeter's processing to the rest of the server.

The device sends its raw samples as ``oximeter.raw`` events and processes nothing. Here they
are fed to the processing, and:

- the live waveform and the latest result go to whoever watches the device (events on the hub);
- only while a trial records the device, the raw samples and the processed results are stored.
  Checking the sensors before recording stores nothing.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

from app.control import DeviceHub
from app.domain import Measurement, Stage, kinds
from app.processing.oximetry.dsp import HIGHPASS, LOWPASS
from app.processing.oximetry.stream import Batch, OximeterStream, Result
from app.storage import MeasurementRepository

logger = logging.getLogger(__name__)

NEW_SESSION_AFTER_S = 10.0
"""No samples for this long: whatever comes next is a new session, start the processing over."""

EVENT_RAW = "oximeter.raw"
EVENT_CONFIG = "oximeter.config"
EVENT_SAMPLES = "oximeter.samples"
EVENT_RESULT = "oximeter.result"


class PulseFilter:
    """The pulse waveform for the live chart: the AC output band-passed 0.5-4 Hz, sample by
    sample (causal, so it lags a little: this is for looking at, not for measuring)."""

    def __init__(self) -> None:
        # Per photodiode and filter: x[n-1], x[n-2], y[n-1], y[n-2].
        self._state = [[[0.0] * 4, [0.0] * 4] for _ in range(2)]

    @staticmethod
    def _step(c, s: list[float], x: float) -> float:
        b0, b1, b2, a1, a2 = c
        y = b0 * x + b1 * s[0] + b2 * s[1] - a1 * s[2] - a2 * s[3]
        s[1], s[0], s[3], s[2] = s[0], x, s[2], y
        return y

    def process(self, ac: list[float], photodiode: int) -> list[float]:
        high, low = self._state[photodiode]
        return [self._step(LOWPASS, low, self._step(HIGHPASS, high, v - 1.65)) for v in ac]


class OximeterService:
    def __init__(
        self,
        *,
        hub: DeviceHub,
        store: MeasurementRepository,
        bulk_store: MeasurementRepository,
        recording_trial: Callable[[str], str | None],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._hub = hub
        self._store = store
        self._bulk_store = bulk_store
        self._recording_trial = recording_trial
        self._clock = clock
        self._streams: dict[str, OximeterStream] = {}
        self._filters: dict[str, PulseFilter] = {}
        self._last_seen: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()

    def handle(self, device_id: str, data: dict[str, Any]) -> None:
        """One ``oximeter.raw`` event. Never raises: a bad batch is logged and skipped."""
        try:
            batch = Batch.parse(data)
        except (KeyError, TypeError, ValueError, IndexError):
            logger.warning("Malformed oximeter batch from %s", device_id)
            return
        now = self._clock()
        stream = self._stream(device_id, now)
        recording = self._recording_trial(device_id) is not None

        results = stream.feed(batch, now)
        live = self._live(device_id, batch, stream.period)
        self._hub.publish_event(device_id, EVENT_SAMPLES, live, "none")
        if recording:
            self._spawn(
                self._bulk_store.write(
                    Stage.RAW, self._samples(device_id, batch, now, stream.period)
                )
            )
        for result in results:
            self._hub.publish_event(
                device_id, EVENT_RESULT, self._result_event(result, recording), "latest"
            )
            if recording:
                self._spawn(self._store.write(Stage.PROCESSED, self._processed(device_id, result)))

    # --- Per device state --------------------------------------------------------------

    def _stream(self, device_id: str, now: float) -> OximeterStream:
        stream = self._streams.get(device_id)
        if stream is None:
            stream = self._streams[device_id] = OximeterStream()
        elif now - self._last_seen.get(device_id, now) > NEW_SESSION_AFTER_S:
            stream.reset()
            self._filters.pop(device_id, None)
        self._last_seen[device_id] = now
        # The SpO2 line is the oximeter's own setting (editable from the website).
        config = self._hub.snapshot(device_id).latest.get(EVENT_CONFIG)
        if config is not None:
            try:
                stream.spo2_a = float(config.data["spo2_a"])
                stream.spo2_b = float(config.data["spo2_b"])
            except (KeyError, TypeError, ValueError):
                pass
        return stream

    # --- Outputs -----------------------------------------------------------------------

    def _live(self, device_id: str, batch: Batch, period: float) -> dict[str, Any]:
        """The live waveform event: what the website's chart draws."""
        pulse_filter = self._filters.setdefault(device_id, PulseFilter())
        return {
            "dt_ms": round(period * 1000),
            "led": list(batch.ph),
            "dc": batch.dc,
            "ac": batch.ac,
            "pulse": [pulse_filter.process(batch.ac[p], p) for p in range(2)],
        }

    @staticmethod
    def _result_event(result: Result, recording: bool) -> dict[str, Any]:
        data: dict[str, Any] = {
            "status": result.status,
            "reason": result.reason,
            "hr_valid": result.heart_rate is not None,
            "spo2_valid": result.spo2 is not None,
            "recording": recording,
        }
        if result.heart_rate:
            data |= {
                "hr": round(result.heart_rate.value, 1),
                "hr_raw": round(result.heart_rate.raw, 1),
                "hr_quality": round(result.heart_rate.quality, 2),
            }
        if result.spo2:
            data |= {
                "spo2": round(result.spo2.value, 1),
                "spo2_raw": round(result.spo2.raw, 1),
                "spo2_quality": round(result.spo2.quality, 2),
            }
            if result.ratio is not None:
                data["ratio"] = round(result.ratio, 3)
        return data

    @staticmethod
    def _samples(device_id: str, batch: Batch, arrival: float, period: float) -> list[Measurement]:
        """The raw samples as measurements, to be stored while a trial records."""
        start = batch.t0 if batch.t0 > 0 else arrival - (len(batch) - 1) * period
        return [
            Measurement(
                kind=kinds.OXIMETER_RAW,
                device_id=device_id,
                fields={
                    "red_dc": batch.dc[0][i],
                    "ir_dc": batch.dc[1][i],
                    "red_ac": batch.ac[0][i],
                    "ir_ac": batch.ac[1][i],
                    "led": batch.ph[i],
                    "block": batch.blk[i],
                    "settled": batch.st[i],
                    "red_gain": batch.gain[0],
                    "ir_gain": batch.gain[1],
                    "ir_ma": batch.ma[0],
                    "red_ma": batch.ma[1],
                },
                timestamp=datetime.fromtimestamp(start + i * period, UTC),
                tags={"source": "websocket"},
            )
            for i in range(len(batch))
        ]

    @staticmethod
    def _processed(device_id: str, result: Result) -> list[Measurement]:
        stamp = datetime.fromtimestamp(result.time, UTC)
        out: list[Measurement] = []
        if result.heart_rate_updated and result.heart_rate:
            out.append(
                Measurement(
                    kind=kinds.HEART_RATE,
                    device_id=device_id,
                    fields={
                        "value": result.heart_rate.value,
                        "raw": result.heart_rate.raw,
                        "quality": result.heart_rate.quality,
                    },
                    timestamp=stamp,
                )
            )
        if result.spo2_updated and result.spo2:
            fields = {
                "value": result.spo2.value,
                "raw": result.spo2.raw,
                "quality": result.spo2.quality,
            }
            if result.ratio is not None:
                fields["ratio"] = result.ratio
            out.append(
                Measurement(kind=kinds.SPO2, device_id=device_id, fields=fields, timestamp=stamp)
            )
        out.append(
            Measurement(
                kind=kinds.OXIMETER_STATUS,
                device_id=device_id,
                fields={
                    "status": result.status,
                    "reason": result.reason,
                    "hr_valid": result.heart_rate is not None,
                    "spo2_valid": result.spo2 is not None,
                },
                timestamp=stamp,
            )
        )
        return out

    # --- Background writes -------------------------------------------------------------

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.get_running_loop().create_task(self._guard(work))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    async def _guard(work: Coroutine[Any, Any, None]) -> None:
        try:
            await work
        except Exception:
            logger.exception("Could not store oximeter data")

    async def flush(self) -> None:
        """Wait for the writes in flight (at shutdown)."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
