"""The oximeter's processing, as a stream: raw samples in, heart rate and SpO2 out.

The device lights an IR and a red LED one at a time in blocks (separated by short dark
periods) and sends every sample it reads, labelled with its block, which LED was on and whether
the signal had settled. Here those samples are assembled into blocks, and a *sliding window*
over the settled part of the current block is analysed every couple of seconds, instead of one
analysis per block: a result comes about every ``HOP_S`` seconds while a block is measuring.

- Heart rate: from both photodiodes, whichever LED is on, combined by quality, then tracked.
- SpO2: the ratio of ratios, (AC/DC at red) / (AC/DC at IR), both measured on the broadband
  (red) photodiode at the same heart rate, the current window against the most recent block
  of the other LED; then SpO2 = A - B * R, then tracked.

Every value carries its unfiltered ``raw`` estimate and a ``quality``.
"""

from dataclasses import dataclass, field

import numpy as np

from app.processing.oximetry.dsp import (
    FS,
    Channel,
    analyse,
    pulse_amplitude,
)
from app.processing.oximetry.tracking import Tracked, heart_rate_tracker, spo2_tracker

PHASE_DARK, PHASE_IR, PHASE_RED = 0, 1, 2

MIN_WINDOW = int(5 * FS)
"""Settled samples needed before a block is analysed: five seconds."""
MAX_WINDOW = int(10 * FS)
HOP = int(2 * FS)
"""A new window is analysed every two seconds of new settled samples."""
DARK_SKIP = int(0.2 * FS)
"""The first samples of a dark period still carry the previous LED's tail."""
REFERENCE_MAX_AGE_S = 60.0
"""The other LED's block must be this recent to be compared with the current one."""

LOW_LIGHT_MA = 1.0
"""The lowest current: if even this saturates, nothing is in front of the LEDs."""

SEVERITY = ["ok", "warming_up", "motion", "room_light", "saturated", "no_finger", "fault"]


@dataclass(frozen=True, slots=True)
class Batch:
    """A few samples, as the device sends them (``oximeter.raw`` event)."""

    t0: float
    """Unix seconds of the first sample, 0 if the device clock was not set."""
    dt: float
    blk: list[int]
    ph: list[int]
    st: list[int]
    dc: list[list[float]]
    """[red photodiode, IR photodiode][sample], volts."""
    ac: list[list[float]]
    gain: tuple[float, float]
    ma: tuple[float, float]
    """Current of the IR and red LEDs, mA."""

    @classmethod
    def parse(cls, data: dict) -> "Batch":
        blk, ph, st = list(data["blk"]), list(data["ph"]), list(data["st"])
        n = len(blk)
        dc = [[float(v) for v in row] for row in data["dc"]]
        ac = [[float(v) for v in row] for row in data["ac"]]
        if not (len(ph) == len(st) == n and len(dc) == len(ac) == 2):
            raise ValueError("malformed oximeter batch")
        if any(len(row) != n for row in (*dc, *ac)) or n == 0 or n > 500:
            raise ValueError("malformed oximeter batch")
        gain = (float(data["gain"][0]), float(data["gain"][1]))
        ma = (float(data["ma"][0]), float(data["ma"][1]))
        if min(gain) <= 0:
            raise ValueError("malformed oximeter batch")
        return cls(
            t0=float(data.get("t0", 0)) / 1000.0,
            dt=float(data.get("dt_ms", 1000 / FS)) / 1000.0,
            blk=blk,
            ph=ph,
            st=st,
            dc=dc,
            ac=ac,
            gain=gain,
            ma=ma,
        )

    def __len__(self) -> int:
        return len(self.blk)


@dataclass(slots=True)
class _Block:
    id: int
    phase: int
    gain: tuple[float, float]
    ma: tuple[float, float]
    ac: list[list[float]] = field(default_factory=lambda: [[], []])
    dc: list[list[float]] = field(default_factory=lambda: [[], []])
    """Settled samples only (for a LED block)."""
    dark_dc: list[list[float]] = field(default_factory=lambda: [[], []])
    seen: int = 0
    analysed_at: int = 0
    max_dc: list[float] = field(default_factory=lambda: [0.0, 0.0])


@dataclass(frozen=True, slots=True)
class _Reference:
    """The latest analysis of the red photodiode for one LED, to compare with the other LED."""

    channel: Channel
    gain: float
    dark: float
    time: float


@dataclass(frozen=True, slots=True)
class Result:
    time: float
    status: str
    reason: str
    heart_rate: Tracked | None
    heart_rate_updated: bool
    spo2: Tracked | None
    spo2_updated: bool
    ratio: float | None


class OximeterStream:
    """One device's processing. Not thread-safe: feed it from one place."""

    def __init__(self, spo2_a: float = 110.0, spo2_b: float = 25.0) -> None:
        self.spo2_a, self.spo2_b = spo2_a, spo2_b
        self.heart_rate = heart_rate_tracker()
        self.spo2 = spo2_tracker()
        self._block: _Block | None = None
        self._dark = [0.205, 0.205]
        self._reference: dict[int, _Reference] = {}
        self._ratio: float | None = None
        self._last_batch_end = 0.0

    def reset(self) -> None:
        self.__init__(self.spo2_a, self.spo2_b)

    # --- Input -------------------------------------------------------------------------

    def feed(self, batch: Batch, arrival: float) -> list[Result]:
        """Samples in; the results they complete out (usually none, now and then one)."""
        start = batch.t0 if batch.t0 > 0 else arrival - (len(batch) - 1) * batch.dt
        results: list[Result] = []
        blk = np.asarray(batch.blk)
        bounds = [0, *(np.flatnonzero(np.diff(blk)) + 1).tolist(), len(batch)]
        for a, b in zip(bounds, bounds[1:], strict=False):
            time = start + (b - 1) * batch.dt
            self._last_batch_end = time
            if self._block is None or self._block.id != batch.blk[a]:
                results += self._close(time)
                self._block = _Block(batch.blk[a], batch.ph[a], batch.gain, batch.ma)
            results += self._segment(batch, a, b, time)
        return results

    def _segment(self, batch: Batch, a: int, b: int, time: float) -> list[Result]:
        block = self._block
        assert block is not None
        block.gain, block.ma = batch.gain, batch.ma
        if block.phase == PHASE_DARK:
            for i in range(a, b):
                block.seen += 1
                if block.seen > DARK_SKIP:
                    for p in range(2):
                        block.dark_dc[p].append(batch.dc[p][i])
            return []
        if block.phase not in (PHASE_IR, PHASE_RED):
            return []  # Held by hand (phase 3): shown live, but not part of the cycle.
        for i in range(a, b):
            for p in range(2):
                block.max_dc[p] = max(block.max_dc[p], batch.dc[p][i])
            if batch.st[i]:
                for p in range(2):
                    block.ac[p].append(batch.ac[p][i])
                    block.dc[p].append(batch.dc[p][i])
        settled = len(block.ac[0])
        if settled >= MIN_WINDOW and settled - block.analysed_at >= HOP:
            return [self._analyse(block, time)]
        return []

    def _close(self, time: float) -> list[Result]:
        """The block that was running ended: its dark level counts, and its tail is analysed."""
        block, self._block = self._block, None
        if block is None:
            return []
        if block.phase == PHASE_DARK:
            if block.dark_dc[0]:
                self._dark = [float(np.mean(block.dark_dc[p])) for p in range(2)]
            return []
        settled = len(block.ac[0])
        if settled >= MIN_WINDOW and settled - block.analysed_at >= HOP // 2:
            return [self._analyse(block, time)]
        return []

    # --- Analysis ----------------------------------------------------------------------

    def _window(self, block: _Block) -> list[Channel | None]:
        n = min(len(block.ac[0]), MAX_WINDOW)
        return [
            analyse(
                np.asarray(block.ac[p][-n:]),
                np.asarray(block.dc[p][-n:]),
                self._dark[p],
                block.gain[p],
            )
            for p in range(2)
        ]

    def _analyse(self, block: _Block, time: float) -> Result:
        block.analysed_at = len(block.ac[0])
        channels = self._window(block)
        hr_updated = self._update_heart_rate(channels, time)
        spo2_updated = self._update_spo2(block, channels, time)
        status, reason = self._status(block, channels, time)
        hr = self.heart_rate.current(time)
        spo2 = self.spo2.current(time)
        if SEVERITY.index(status) >= SEVERITY.index("no_finger"):
            hr = spo2 = None  # Nothing in front of the sensor: any "rate" would be noise.
        return Result(time, status, reason, hr, hr_updated, spo2, spo2_updated, self._ratio)

    def _update_heart_rate(self, channels: list[Channel | None], time: float) -> bool:
        found = [c for c in channels if c is not None and c.quality > 0]
        if not found:
            return False
        best = max(found, key=lambda c: c.quality)
        bpm, quality = best.bpm, best.quality
        others = [c for c in found if c is not best and abs(c.bpm - best.bpm) < 0.06 * best.bpm]
        if others:  # two photodiodes agree: more reason to believe it
            weights = [best.quality, *(c.quality for c in others)]
            bpm = float(np.average([best.bpm, *(c.bpm for c in others)], weights=weights))
            quality = min(1.0, quality + 0.25 * sum(c.quality for c in others))
        return self.heart_rate.update(bpm, quality, time) is not None

    def _update_spo2(self, block: _Block, channels: list[Channel | None], time: float) -> bool:
        red_pd = channels[0]  # the broadband photodiode sees both LEDs
        if red_pd is None:
            return False
        # Remember this window of the red photodiode for the other LED to compare with.
        if red_pd.quality > 0:
            self._reference[block.phase] = _Reference(red_pd, block.gain[0], self._dark[0], time)
        other = PHASE_RED if block.phase == PHASE_IR else PHASE_IR
        reference = self._reference.get(other)
        if (
            red_pd.quality <= 0
            or reference is None
            or time - reference.time > REFERENCE_MAX_AGE_S
            or reference.channel.quality <= 0
        ):
            return False

        # Both LEDs measured at the same rate: the one the heart is beating at.
        tracked = self.heart_rate.current(time)
        bpm = tracked.value if tracked is not None else red_pd.bpm
        this = _pulse_pct(red_pd, block.gain[0], bpm)
        ref = _pulse_pct(reference.channel, reference.gain, bpm)
        red, ir = (this, ref) if block.phase == PHASE_RED else (ref, this)
        if ir <= 0 or red <= 0:
            return False
        ratio = red / ir
        quality = float(np.sqrt(red_pd.quality * reference.channel.quality))
        if abs(self._dark[0] - reference.dark) > 0.03:  # room light changed in between
            quality *= 0.5
        self._ratio = ratio
        return self.spo2.update(self.spo2_a - self.spo2_b * ratio, quality, time) is not None

    def _status(
        self, block: _Block, channels: list[Channel | None], time: float
    ) -> tuple[str, str]:
        found: list[tuple[str, str]] = []
        ma = block.ma[0] if block.phase == PHASE_IR else block.ma[1]
        if ma <= LOW_LIGHT_MA and max(block.max_dc) > 2.0:
            found.append(("no_finger", "IR light passes almost freely: insert a finger"))
        led_pd = channels[1] if block.phase == PHASE_IR else channels[0]
        if led_pd is not None and led_pd.dc_net < 0.01 and ma > LOW_LIGHT_MA:
            colour = "IR" if block.phase == PHASE_IR else "red"
            found.append(
                (
                    "fault",
                    f"no {colour} light reaches the photodiode: check the finger "
                    "position and wiring",
                )
            )
        if any(c is not None and c.saturated for c in channels) and ma > LOW_LIGHT_MA:
            found.append(("saturated", "photodiode saturated: finger moved or too much light"))
        if max(self._dark) > 0.40:
            found.append(("room_light", "room light reaches the sensor: cover it"))
        quality = max((c.quality for c in channels if c is not None), default=0.0)
        if quality < 0.15:
            found.append(("motion", "pulse not clean: keep still and cover the sensor"))
        if found:
            return max(found, key=lambda f: SEVERITY.index(f[0]))
        if self.heart_rate.current(time) is None:
            return "warming_up", "waiting for a clean pulse"
        if self.spo2.current(time) is None:
            return "warming_up", "waiting for the IR and red blocks"
        return "ok", ""


def _pulse_pct(channel: Channel, gain: float, bpm: float) -> float:
    """AC/DC in percent of a window, measured at ``bpm`` instead of its own best rate."""
    if channel.dc_net <= 0:
        return 0.0
    prepared = channel.prepared
    return pulse_amplitude(prepared.windowed, prepared.wsum, bpm) / gain / channel.dc_net * 100
