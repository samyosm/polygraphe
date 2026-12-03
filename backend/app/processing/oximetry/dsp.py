"""Signal processing of the oximeter's photodiodes: heart rate and pulse amplitude.

This is the algorithm that used to run on the ESP32 (``device/src/sensors/oximeter``), tuned on
real data, now running on the server: the device only sends raw samples. It works on one
*window* of one photodiode channel, i.e. the AC output (the amplified pulse, centred on 1.65 V)
and the DC output (the total light) while one LED is on, sampled at ``FS`` Hz.

Steps: band-pass (forwards and backwards, so no phase shift), drop the edges, clip spikes, Hann
window; then the heart rate by a harmonic-sum spectrum, and the pulse amplitude at that rate.

What tells a pulse from noise is the *prominence* of the spectrum's highest peak: its height over
the typical (median) level of the spectrum. Measured on real sessions it separates correct
detections from wrong ones with an AUC of 0.94, against 0.70-0.74 for a score built from the
share of energy and the signal-to-noise ratio, which this replaces. One window is never enough
to decide (noise alone reaches a prominence of 29): the decision is taken over several windows
(see ``tracking.PeakVoter``).

The samples must be on a uniform time grid at ``FS``: the board does not sample at exactly 50 Hz
(about 36 Hz in practice), so the stream resamples each window by the device clock first.
"""

import math
from dataclasses import dataclass

import numpy as np

FS = 50.0
"""Samples per second."""
TRIM = int(0.5 * FS)
"""Samples dropped at each edge of a window, where the filter has not settled."""
MIN_BPM, MAX_BPM = 40.0, 200.0
"""Search range of the spectrum."""
SATURATION_V = 3.0
"""A DC output above this is the amplifier's rail: the photodiode is saturated."""


def _biquad(f0: float, highpass: bool) -> tuple[float, float, float, float, float]:
    """2nd-order Butterworth (RBJ cookbook), normalised: b0, b1, b2, a1, a2."""
    w0 = 2 * math.pi * f0 / FS
    cw = math.cos(w0)
    alpha = math.sin(w0) / (2 * 0.7071)
    a0 = 1 + alpha
    if highpass:
        b0, b1, b2 = (1 + cw) / 2 / a0, -(1 + cw) / a0, (1 + cw) / 2 / a0
    else:
        b0, b1, b2 = (1 - cw) / 2 / a0, (1 - cw) / a0, (1 - cw) / 2 / a0
    return b0, b1, b2, -2 * cw / a0, (1 - alpha) / a0


BAND = (0.7, 3.5)
"""Hz: 42 to 210 bpm. Narrower than the 0.5-4 Hz it started with: less low-frequency drift."""
HIGHPASS = _biquad(BAND[0], highpass=True)
LOWPASS = _biquad(BAND[1], highpass=False)


def _filter(coefficients, x: np.ndarray, reverse: bool, highpass: bool) -> None:
    """In place, like the firmware: the state starts at the first sample."""
    b0, b1, b2, a1, a2 = coefficients
    order = range(len(x) - 1, -1, -1) if reverse else range(len(x))
    first = order[0]
    x1 = x2 = x[first]
    y1 = y2 = 0.0 if highpass else x[first]
    for i in order:
        xi = x[i]
        y = b0 * xi + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, xi, y1, y
        x[i] = y


@dataclass(frozen=True, slots=True)
class Prepared:
    x: np.ndarray
    """Band-passed, clipped signal (volts)."""
    windowed: np.ndarray
    """Same, times a Hann window, for the spectrum."""
    wsum: float
    variance: float
    artifacts: float
    """Percentage of samples that had to be clipped or were at the rails."""


def prepare(ac: np.ndarray, rail_hits: int = 0) -> Prepared | None:
    """Band-pass, trim, clip, window. None if the window is too short."""
    if len(ac) < 3 * TRIM:
        return None
    t = np.asarray(ac, dtype=float).copy()
    t -= t.mean()
    _filter(HIGHPASS, t, reverse=False, highpass=True)
    _filter(LOWPASS, t, reverse=False, highpass=False)
    _filter(HIGHPASS, t, reverse=True, highpass=True)
    _filter(LOWPASS, t, reverse=True, highpass=False)
    x = t[TRIM:-TRIM].copy()
    n = len(x)
    limit = 5 * 1.4826 * float(np.median(np.abs(x))) + 1e-4
    clipped = int(np.count_nonzero(np.abs(x) > limit))
    np.clip(x, -limit, limit, out=x)
    window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / (n - 1))
    return Prepared(
        x=x,
        windowed=x * window,
        wsum=float(window.sum()),
        variance=float(np.mean(x * x)),
        artifacts=100.0 * (clipped + rail_hits) / n,
    )


def amplitudes(windowed: np.ndarray, wsum: float, bpm: np.ndarray) -> np.ndarray:
    """Amplitude (volts) at each rate in ``bpm``: |DFT| at that frequency, as Goertzel gave."""
    n = np.arange(len(windowed))
    omega = 2 * np.pi * (np.asarray(bpm, dtype=float) / 60.0) / FS
    phases = np.exp(-1j * np.outer(omega, n))
    return 2 * np.abs(phases @ windowed) / wsum


def pulse_amplitude(windowed: np.ndarray, wsum: float, bpm: float) -> float:
    a = amplitudes(windowed, wsum, np.array([bpm, 2 * bpm]))
    return float(math.sqrt(a[0] ** 2 + a[1] ** 2))


def spectrum_peak(
    windowed: np.ndarray, wsum: float, low: float = MIN_BPM, high: float = MAX_BPM
) -> tuple[float, float]:
    """(heart rate in bpm, prominence) of the harmonic-sum spectrum: the pulse is not a sine, so
    its second harmonic counts too. Prominence is the highest peak over the spectrum's median."""
    grid = np.arange(low, high + 0.01, 0.5)
    a1 = amplitudes(windowed, wsum, grid)
    a2 = amplitudes(windowed, wsum, 2 * grid)
    spectrum = a1 * a1 + 0.5 * a2 * a2
    k = int(np.argmax(spectrum))
    bpm = float(grid[k])
    if 0 < k < len(grid) - 1:
        y0, y1, y2 = spectrum[k - 1], spectrum[k], spectrum[k + 1]
        d = y0 - 2 * y1 + y2
        if d < 0:
            bpm += 0.25 * float((y0 - y2) / d)
    return bpm, float(spectrum[k] / (np.median(spectrum) + 1e-18))


PROMINENCE_FLOOR = 9.0
"""Below this a peak is no better than what noise produces; at ``PROMINENCE_FULL`` it is clear."""
PROMINENCE_FULL = 30.0


@dataclass(frozen=True, slots=True)
class Channel:
    """What one window of one photodiode says."""

    bpm: float
    """Heart rate: the highest peak of the spectrum."""
    prominence: float
    """How far that peak stands out of the spectrum (1 = not at all)."""
    amplitude: float
    """Volts, of the pulse at ``bpm`` (fundamental and first harmonic)."""
    artifacts: float
    dc_net: float
    """Light of the LED on this photodiode: mean DC minus the dark level, volts."""
    saturated: bool
    pulse_pct: float
    """Pulse amplitude relative to the light, in percent (AC/DC): what the SpO2 compares."""
    quality: float
    """0 (nothing usable) to 1 (a clean pulse), from the prominence."""
    prepared: Prepared
    """Kept to measure the pulse at another rate (the SpO2 compares two LEDs at one rate)."""


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def analyse(
    ac: np.ndarray, dc: np.ndarray, dark: float, gain: float, rail_hits: int | None = None
) -> Channel | None:
    """One window of one photodiode on a uniform grid: AC and DC samples while an LED was on,
    the DC level in the dark just before, and the gain of this photodiode's AC amplifier."""
    if rail_hits is None:
        rail_hits = int(np.count_nonzero((ac < 0.05) | (ac > 3.25)))
    prepared = prepare(ac, rail_hits)
    if prepared is None:
        return None

    bpm, prominence = spectrum_peak(prepared.windowed, prepared.wsum)
    amplitude = pulse_amplitude(prepared.windowed, prepared.wsum, bpm)
    dc_net = float(np.mean(dc)) - dark
    saturated = bool(np.max(dc) > SATURATION_V)
    pulse_pct = amplitude / gain / dc_net * 100 if dc_net > 0 else 0.0

    # A peak at the edge of the search range is the noise floor, not a pulse (a "40 bpm").
    at_edge = bpm <= MIN_BPM + 1 or bpm >= MAX_BPM - 1
    quality = 0.0
    if not saturated and dc_net >= 0.01 and prepared.artifacts <= 30 and not at_edge:
        quality = clamp01((prominence - PROMINENCE_FLOOR) / (PROMINENCE_FULL - PROMINENCE_FLOOR))
    return Channel(
        bpm=bpm,
        prominence=prominence,
        amplitude=amplitude,
        artifacts=prepared.artifacts,
        dc_net=dc_net,
        saturated=saturated,
        pulse_pct=pulse_pct,
        quality=quality,
        prepared=prepared,
    )
