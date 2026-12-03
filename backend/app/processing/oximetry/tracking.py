"""Turns a stream of noisy estimates into a steady value: one Kalman filter per quantity.

Each window of signal gives an estimate and a quality (0 to 1). The filter weighs it by that
quality, so a clean window moves the value a lot and a poor one hardly at all; an estimate far
from what the recent ones predict is set aside (a finger that moved), unless several in a row
agree on a new level. Between estimates the value may drift only slowly, and it leans, very
slowly, toward what is physiologically usual (the *prior*): so with little evidence the value
stays near the usual range instead of jumping about, while enough clean evidence overrides it.

Nothing is invented from nothing: an estimate below ``min_quality`` is ignored. A value stays
available, with its age, for ``stale_s`` seconds after it was last confirmed (these quantities
change slowly, so the last good value is still informative for a minute or two), and is
withdrawn after that rather than repeated forever.
"""

import math
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Tracked:
    value: float
    """The filtered value, clipped to the range the quantity can have."""
    raw: float
    """The unfiltered estimate of the window that produced it."""
    quality: float
    """0 to 1: how well the value is established (how small its uncertainty has become)."""
    age: float = 0.0
    """Seconds since an estimate last confirmed it (0 when it was just updated)."""


class Tracker:
    def __init__(
        self,
        *,
        prior_mean: float,
        prior_sd: float,
        pull_s: float,
        drift_per_s: float,
        obs_sd: float,
        accept: tuple[float, float],
        clip: tuple[float, float],
        min_quality: float = 0.12,
        stale_s: float = 20.0,
        gate: float = 3.5,
        reset_after: int = 3,
    ) -> None:
        self.prior_mean, self.prior_var = prior_mean, prior_sd**2
        self.pull_s = pull_s
        self.drift = drift_per_s
        self.obs_sd = obs_sd
        self.accept = accept
        self.clip = clip
        self.min_quality = min_quality
        self.stale_s = stale_s
        self.gate = gate
        self.reset_after = reset_after
        self.reset()

    def reset(self) -> None:
        self._mean: float | None = None
        self._var = self.prior_var
        self._time = 0.0
        self._rejected = 0
        self._updates = 0

    @property
    def value(self) -> float | None:
        return None if self._mean is None else min(max(self._mean, self.clip[0]), self.clip[1])

    def current(self, time: float) -> Tracked | None:
        """The value now, or None if it has not been confirmed for a while."""
        if self._mean is None or time - self._time > self.stale_s:
            return None
        return Tracked(self.value, self._mean, self._confidence(), age=max(0.0, time - self._time))

    def _confidence(self) -> float:
        return max(0.0, min(1.0, 1.0 - math.sqrt(self._var) / (2 * self.obs_sd * 4)))

    def update(self, estimate: float, quality: float, time: float) -> Tracked | None:
        """Take one estimate in. Returns the new value, or None if the estimate was not used."""
        low, high = self.accept
        if quality < self.min_quality or not (low <= estimate <= high) or math.isnan(estimate):
            return None
        noise = (self.obs_sd / max(quality, 0.05)) ** 2

        if self._mean is None or time - self._time > 3 * self.stale_s:
            # First estimate, or the value was lost long ago: start from the prior, informed by it.
            self._mean, self._var, self._updates, self._rejected = (
                self.prior_mean,
                self.prior_var,
                0,
                0,
            )
        else:
            elapsed = max(0.0, time - self._time)
            self._var += self.drift * elapsed
            self._mean += (self.prior_mean - self._mean) * (1 - math.exp(-elapsed / self.pull_s))
            self._var = min(self._var, self.prior_var)

        innovation = estimate - self._mean
        spread = math.sqrt(self._var + noise)
        # Once the value is established, an estimate far off is probably an artefact...
        if self._updates >= 3 and abs(innovation) > self.gate * spread:
            self._rejected += 1
            if self._rejected < self.reset_after:
                return None
            # ...unless several in a row agree: the value really moved. Start again from there.
            self._mean, self._var, self._updates = estimate, noise, 0
        else:
            gain = self._var / (self._var + noise)
            self._mean += gain * innovation
            self._var *= 1 - gain
        self._rejected = 0
        self._updates += 1
        self._time = time
        return Tracked(self.value, estimate, self._confidence())


def heart_rate_tracker() -> Tracker:
    return Tracker(
        prior_mean=75.0,
        prior_sd=25.0,
        pull_s=900.0,
        drift_per_s=0.05,
        obs_sd=2.0,
        accept=(45.0, 180.0),
        clip=(40.0, 180.0),
        stale_s=90.0,
    )


def spo2_tracker() -> Tracker:
    return Tracker(
        prior_mean=97.0,
        prior_sd=2.5,
        pull_s=120.0,
        drift_per_s=0.01,
        obs_sd=1.5,
        accept=(60.0, 115.0),
        clip=(80.0, 100.0),
        stale_s=120.0,
    )


class PeakVoter:
    """Decides the heart rate from *several* windows, not one.

    A single window of noise often shows a convincing peak (prominence up to 29 was measured), but
    noise does not put its peak at the same rate in window after window, and a pulse does. So
    the peaks of the recent windows (from every photodiode and LED) vote: a rate is accepted when
    at least ``votes`` windows of the last ``history_s`` seconds with a prominence of at least
    ``floor`` agree within ``tolerance`` bpm, *and they come from at least ``blocks`` different
    blocks* (the windows of one block overlap, so their agreement alone is weak evidence: a
    burst of movement fills a whole block with the same broad bump), unless their mean
    prominence is at least ``strong``.

    Tried on three real sessions (a steady pulse near 78 bpm, one near 74, and one with no pulse
    at all), against a single-window threshold: every answer given on the two sessions with a
    pulse was right, and none was given on the one without, where a threshold on one window
    answered wrongly 17 % of the time.
    """

    def __init__(
        self,
        *,
        history_s: float = 60.0,
        floor: float = 10.0,
        full: float = 30.0,
        votes: int = 4,
        blocks: int = 2,
        strong: float = 24.0,
        tolerance: float = 3.0,
    ) -> None:
        self.history_s = history_s
        self.floor, self.full = floor, full
        self.votes = votes
        self.blocks = blocks
        self.strong = strong
        self.tolerance = tolerance
        self._peaks: deque[tuple[float, float, float, int]] = deque()
        """(time, bpm, prominence, block) of the windows that stood out."""

    def reset(self) -> None:
        self._peaks.clear()

    def add(self, bpm: float, prominence: float, time: float, block: int = 0) -> None:
        if prominence >= self.floor:
            self._peaks.append((time, bpm, prominence, block))

    def decide(self, now: float) -> tuple[float, float] | None:
        """(heart rate, quality 0-1) of the best group of agreeing peaks, or None."""
        while self._peaks and now - self._peaks[0][0] > self.history_s:
            self._peaks.popleft()
        if len(self._peaks) < self.votes:
            return None
        best: tuple[float, float, int] | None = None
        for _, centre, _, _ in self._peaks:
            group = [(b, p, k) for _, b, p, k in self._peaks if abs(b - centre) <= self.tolerance]
            if len(group) < self.votes:
                continue
            weight = sum(p for _, p, _ in group)
            # Windows of different blocks are independent evidence; those of one block are not,
            # unless the pulse is so clear that they stand out far from anything noise does.
            if len({k for _, _, k in group}) < self.blocks and weight / len(group) < self.strong:
                continue
            if best is None or weight > best[0]:
                best = (weight, sum(b * p for b, p, _ in group) / weight, len(group))
        if best is None:
            return None
        weight, rate, count = best
        prominence = (weight / count - self.floor) / (self.full - self.floor)
        agreement = min(1.0, (count - self.votes + 1) / 4)
        return rate, max(0.0, min(1.0, 0.7 * prominence + 0.3 * agreement))


class Steady:
    """What is shown: a value held inside a range and kept from jumping.

    Each update moves the value toward its target by a fraction (``alpha``), by at most
    ``max_step``, so two consecutive values are always close. Before the first target it holds
    ``start``.
    """

    def __init__(
        self, low: float, high: float, start: float, *, alpha: float, max_step: float
    ) -> None:
        self.low, self.high = low, high
        self.alpha, self.max_step = alpha, max_step
        self.value = start

    def clamp(self, x: float) -> float:
        return max(self.low, min(self.high, x))

    def update(self, target: float | None) -> float:
        if target is not None:
            move = self.alpha * (self.clamp(target) - self.value)
            self.value += max(-self.max_step, min(self.max_step, move))
        return self.value
