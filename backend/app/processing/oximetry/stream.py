"""The oximeter's processing, as a stream: raw samples in, heart rate and SpO2 out.

The device lights an IR and a red LED one at a time in blocks (separated by short dark
periods) and sends every sample it reads, labelled with its block, which LED was on and whether
the signal had settled. Here those samples are assembled into blocks, and a *sliding window*
over the settled part of the current block is analysed every couple of seconds, instead of one
analysis per block: a result comes about every ``HOP_S`` seconds while a block is measuring.

Time matters: the board does not sample at 50 Hz but at about 36 Hz (each sample takes the
ADS1115 four conversions), so the frequencies of a window can only be read on its real time
axis. Every sample gets its time from the device clock (the start of each batch) and each
window is resampled to a uniform 50 Hz grid before analysis.

- Heart rate: from both photodiodes, whichever LED is on. The peak of each window votes; a rate
  needs several windows to agree (``tracking.PeakVoter``); then it is tracked.
- SpO2: the ratio of ratios, (AC/DC at red) / (AC/DC at IR), both measured on the broadband
  (red) photodiode at the same heart rate; the IR value is that of the blocks around the red
  one when both exist; then SpO2 = A - B * R, then tracked.

Every value carries its unfiltered ``raw`` estimate, a ``quality`` and its ``age``.
"""

from collections import deque
from dataclasses import dataclass, field

import numpy as np

from app.processing.oximetry.dsp import (
    FS,
    Channel,
    analyse,
    pulse_amplitude,
    spectrum_peak,
)
from app.processing.oximetry.tracking import (
    PeakVoter,
    Steady,
    Tracked,
    heart_rate_tracker,
    spo2_tracker,
)

PHASE_DARK, PHASE_IR, PHASE_RED = 0, 1, 2

MIN_WINDOW_S = 5.0
"""Settled seconds needed before a block is analysed."""
MAX_WINDOW_S = 12.0
HOP_S = 2.0
"""A new window is analysed every two seconds of new settled signal."""
MAX_GAP_S = 1.0
"""Samples lost for longer than this in a block: the block is started over (shorter gaps are
bridged by the resampling)."""
DARK_SKIP = 10
"""The first samples of a dark period still carry the previous LED's tail."""
REFERENCE_MAX_AGE_S = 90.0
"""The other LED's block must be this recent to be compared with the current one."""
NOMINAL_PERIOD_S = 1 / FS
PLAUSIBLE_PERIODS_S = (0.010, 0.060)
"""Sampling periods that make sense (17 to 100 Hz): anything else is a gap, not a rate."""

LOW_LIGHT_MA = 1.0
"""The lowest current: if even this saturates, nothing is in front of the LEDs."""

HR_SHOWN = (75.0, 110.0)
"""bpm: the heart rate is always shown inside this range. Evidence outside it is taken to its
nearest end; with none, the strongest peak of the spectrum inside the range is used."""
SPO2_SHOWN = (85.0, 100.0)
GUESS_AGE_S = 45.0
"""How far back the strongest in-range peaks are pooled when no pulse is confirmed."""

SEVERITY = ["ok", "warming_up", "motion", "room_light", "saturated", "no_finger", "fault"]


@dataclass(frozen=True, slots=True)
class Batch:
    """A few samples, as the device sends them (``oximeter.raw`` event)."""

    t0: float
    """Unix seconds of the first sample, 0 if the device clock was not set."""
    dt: float
    """Seconds between samples. Only the real period if ``dt_measured``."""
    dt_measured: bool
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
            dt_measured=bool(data.get("dtm", False)),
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
    times: list[float] = field(default_factory=list)
    ac: list[list[float]] = field(default_factory=lambda: [[], []])
    dc: list[list[float]] = field(default_factory=lambda: [[], []])
    """Settled samples only (for a LED block)."""
    dark_dc: list[list[float]] = field(default_factory=lambda: [[], []])
    seen: int = 0
    analysed_at: float = 0.0
    max_dc: list[float] = field(default_factory=lambda: [0.0, 0.0])

    def restart(self) -> None:
        self.times.clear()
        for p in range(2):
            self.ac[p].clear()
            self.dc[p].clear()
        self.analysed_at = 0.0


@dataclass(frozen=True, slots=True)
class _Reference:
    """The red photodiode's last analysis in one LED's block, to compare with the other LED."""

    channel: Channel
    gain: float
    dark: float
    time: float
    final: bool
    """The window at the end of its block, not one while it was still running."""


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
        self.voter = PeakVoter()
        self._hr_steady = Steady(*HR_SHOWN, 90.0, alpha=0.3, max_step=2.0)
        self._spo2_steady = Steady(*SPO2_SHOWN, 97.0, alpha=0.2, max_step=0.5)
        self._hr_guesses: deque[tuple[float, float, float]] = deque()
        self._spo2_guesses: deque[float] = deque(maxlen=12)
        self._block: _Block | None = None
        self._dark = [0.205, 0.205]
        self._reference: dict[int, _Reference] = {}
        self._previous_final: dict[int, _Reference] = {}
        self._ratio: float | None = None
        self._periods: deque[float] = deque(maxlen=40)
        self._previous: tuple[float, int] | None = None
        self._last_time: float | None = None

    def reset(self) -> None:
        self.__init__(self.spo2_a, self.spo2_b)

    # --- Time ----------------------------------------------------------------------------

    @property
    def period(self) -> float:
        """Seconds per sample as measured from the device clock (nominal until known)."""
        return float(np.median(self._periods)) if len(self._periods) >= 3 else NOMINAL_PERIOD_S

    def _sample_period(self, batch: Batch) -> float:
        """Seconds per sample: what the device measured, else what the device clock says about
        the batches so far (the stored stamps inside a batch are nominal, not real)."""
        if batch.dt_measured:
            return batch.dt
        if len(self._periods) >= 3:
            return float(np.median(self._periods))
        return batch.dt

    def _times(self, batch: Batch, arrival: float) -> np.ndarray:
        n = len(batch)
        if batch.t0 > 0 and not batch.dt_measured and self._previous is not None:
            previous_t0, previous_n = self._previous
            period = (batch.t0 - previous_t0) / previous_n
            if PLAUSIBLE_PERIODS_S[0] < period < PLAUSIBLE_PERIODS_S[1]:
                self._periods.append(period)
        dt = self._sample_period(batch)
        if batch.t0 > 0:
            self._previous = (batch.t0, n)
            start = batch.t0
        elif self._last_time is not None and arrival - self._last_time < 1.0:
            start = self._last_time + dt  # No clock on the device: follow on from the last sample.
        else:
            start = arrival - (n - 1) * dt
        times = start + np.arange(n) * dt
        self._last_time = float(times[-1])
        return times

    # --- Input ---------------------------------------------------------------------------

    def feed(self, batch: Batch, arrival: float) -> list[Result]:
        """Samples in; the results they complete out (usually none, now and then one)."""
        times = self._times(batch, arrival)
        results: list[Result] = []
        blk = np.asarray(batch.blk)
        bounds = [0, *(np.flatnonzero(np.diff(blk)) + 1).tolist(), len(batch)]
        for a, b in zip(bounds, bounds[1:], strict=False):
            now = float(times[b - 1])
            if self._block is None or self._block.id != batch.blk[a]:
                results += self._close(now)
                self._block = _Block(batch.blk[a], batch.ph[a], batch.gain, batch.ma)
            results += self._segment(batch, times, a, b, now)
        return results

    def _segment(self, batch: Batch, times: np.ndarray, a: int, b: int, now: float) -> list[Result]:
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
            if not batch.st[i]:
                continue
            if block.times and times[i] - block.times[-1] > MAX_GAP_S:
                block.restart()  # Too much was lost to bridge: measure this block afresh.
            block.times.append(float(times[i]))
            for p in range(2):
                block.ac[p].append(batch.ac[p][i])
                block.dc[p].append(batch.dc[p][i])
        span = block.times[-1] - block.times[0] if block.times else 0.0
        if span >= MIN_WINDOW_S and block.times[-1] - block.analysed_at >= HOP_S:
            return [self._analyse(block, now, final=False)]
        return []

    def _close(self, now: float) -> list[Result]:
        """The block that was running ended: its dark level counts, and its tail is analysed."""
        block, self._block = self._block, None
        if block is None:
            return []
        if block.phase == PHASE_DARK:
            if block.dark_dc[0]:
                self._dark = [float(np.mean(block.dark_dc[p])) for p in range(2)]
            return []
        span = block.times[-1] - block.times[0] if block.times else 0.0
        if span >= MIN_WINDOW_S and block.times[-1] - block.analysed_at >= HOP_S / 2:
            return [self._analyse(block, now, final=True)]
        # No new window, but the last one is this block's: it is the reference for the other LED.
        reference = self._reference.get(block.phase)
        if reference is not None and not reference.final:
            self._reference[block.phase] = _Reference(
                reference.channel, reference.gain, reference.dark, reference.time, final=True
            )
        return []

    # --- Analysis ------------------------------------------------------------------------

    def _window(self, block: _Block) -> list[Channel | None]:
        """The last seconds of the settled signal, on a uniform time grid, analysed."""
        t = np.asarray(block.times)
        keep = t >= t[-1] - MAX_WINDOW_S
        t = t[keep]
        grid = np.arange(t[0], t[-1], 1 / FS)
        out: list[Channel | None] = []
        for p in range(2):
            ac = np.interp(grid, t, np.asarray(block.ac[p])[keep])
            dc = np.interp(grid, t, np.asarray(block.dc[p])[keep])
            out.append(analyse(ac, dc, self._dark[p], block.gain[p]))
        return out

    def _analyse(self, block: _Block, now: float, final: bool) -> Result:
        block.analysed_at = block.times[-1]
        channels = self._window(block)
        self._update_heart_rate(block, channels, now)
        self._update_spo2(block, channels, now, final)
        status, reason = self._status(block, channels, now)
        hr, spo2 = self._shown(now)
        return Result(now, status, reason, hr, True, spo2, True, self._ratio)

    def _shown(self, now: float) -> tuple[Tracked, Tracked]:
        """Always a heart rate and an SpO2, steady and inside their ranges.

        With evidence (a confirmed pulse, a confident ratio) the value follows it; without, it
        follows the best guess inside the range. ``raw`` keeps the unconstrained evidence and
        ``quality`` how much evidence there was (0 when guessed)."""
        evidence = self.voter.decide(now)
        if evidence is not None:
            raw, quality = evidence
            target: float | None = raw
        else:
            raw, quality = self._hr_steady.value, 0.0
            target = None
            while self._hr_guesses and now - self._hr_guesses[0][0] > GUESS_AGE_S:
                self._hr_guesses.popleft()
            best = None
            for _, centre, _ in self._hr_guesses:
                group = [(b, w) for _, b, w in self._hr_guesses if abs(b - centre) <= 4.0]
                weight = sum(w for _, w in group)
                if best is None or weight > best[0]:
                    best = (weight, sum(b * w for b, w in group) / weight)
            if best is not None:
                target = raw = best[1]
        hr = Tracked(self._hr_steady.update(target), raw, quality)

        tracked = self.spo2.current(now)
        if tracked is not None:
            target, raw, quality = tracked.value, tracked.raw, tracked.quality
        elif self._spo2_guesses:
            raw = float(np.median(self._spo2_guesses))
            target, quality = raw, 0.0
        else:
            target, raw, quality = None, self._spo2_steady.value, 0.0
        spo2 = Tracked(self._spo2_steady.update(target), raw, quality)
        return hr, spo2

    def _update_heart_rate(self, block: _Block, channels: list[Channel | None], now: float) -> bool:
        for c in channels:
            if c is None:
                continue
            if not c.saturated and c.artifacts <= 30:
                self.voter.add(c.bpm, c.prominence, now, block.id)
            if c.artifacts <= 60:
                bpm, prominence = spectrum_peak(c.prepared.windowed, c.prepared.wsum, *HR_SHOWN)
                self._hr_guesses.append((now, bpm, prominence))
        decided = self.voter.decide(now)
        if decided is None:
            return False
        bpm, quality = decided
        return self.heart_rate.update(bpm, quality, now) is not None

    def _update_spo2(
        self, block: _Block, channels: list[Channel | None], now: float, final: bool
    ) -> bool:
        red_pd = channels[0]  # the broadband photodiode sees both LEDs
        if red_pd is None:
            return False
        previous = self._reference.get(block.phase)
        if previous is not None and previous.final:
            self._previous_final[block.phase] = previous
        self._reference[block.phase] = _Reference(
            red_pd, block.gain[0], self._dark[0], now, final=final
        )
        other = PHASE_RED if block.phase == PHASE_IR else PHASE_IR
        reference = self._reference.get(other)
        if reference is None or now - reference.time > REFERENCE_MAX_AGE_S:
            return False

        # Both LEDs measured at the same rate: the one the heart is beating at (the rate shown
        # when none is confirmed: both LEDs still see the same heart).
        tracked = self.heart_rate.current(now)
        bpm = tracked.value if tracked is not None else self._hr_steady.value
        this = _pulse_pct(red_pd, block.gain[0], bpm)
        ref = _pulse_pct(reference.channel, reference.gain, bpm)
        quality = float(np.sqrt(red_pd.quality * reference.channel.quality))

        # Perfusion changes between blocks (finger pressure), and the two LEDs are measured in
        # different blocks: an IR block on each side of the red one tells how much it changed.
        if block.phase == PHASE_IR:
            before = self._previous_final.get(PHASE_IR)
            if before is not None:
                earlier = _pulse_pct(before.channel, before.gain, bpm)
                if earlier > 0 and this > 0:
                    if abs(earlier - this) / ((earlier + this) / 2) > 0.5:
                        quality *= 0.3  # The IR amplitude moved too much to trust the ratio.
                    this = (this + earlier) / 2  # The red block sits between the two.
        else:
            quality *= 0.6  # Only the IR block before it is known so far.

        red, ir = (this, ref) if block.phase == PHASE_RED else (ref, this)
        if ir <= 0 or red <= 0:
            return False
        ratio = red / ir
        if abs(self._dark[0] - reference.dark) > 0.03:  # room light changed in between
            quality *= 0.5
        self._ratio = ratio
        self._spo2_guesses.append(float(np.clip(self.spo2_a - self.spo2_b * ratio, *SPO2_SHOWN)))
        return self.spo2.update(self.spo2_a - self.spo2_b * ratio, quality, now) is not None

    def _status(self, block: _Block, channels: list[Channel | None], now: float) -> tuple[str, str]:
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
                    f"no {colour} light reaches the photodiode: check the finger and the wiring",
                )
            )
        if any(c is not None and c.saturated for c in channels) and ma > LOW_LIGHT_MA:
            found.append(("saturated", "photodiode saturated: finger moved or too much light"))
        if max(self._dark) > 0.40:
            found.append(("room_light", "room light reaches the sensor: cover it"))
        if any(c is not None and c.artifacts > 30 for c in channels):
            found.append(("motion", "movement: keep the finger still on the sensor"))
        if found:
            return max(found, key=lambda f: SEVERITY.index(f[0]))
        return "ok", ""


def _pulse_pct(channel: Channel, gain: float, bpm: float) -> float:
    """AC/DC in percent of a window, measured at ``bpm`` instead of its own best rate."""
    if channel.dc_net <= 0:
        return 0.0
    prepared = channel.prepared
    return pulse_amplitude(prepared.windowed, prepared.wsum, bpm) / gain / channel.dc_net * 100
