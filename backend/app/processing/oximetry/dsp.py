"""Signal processing of the oximeter's photodiodes: heart rate and pulse amplitude.

This is the algorithm that used to run on the ESP32 (``device/src/sensors/oximeter``), tuned on
real data, now running on the server: the device only sends raw samples. It works on one
*window* of one photodiode channel, i.e. the AC output (the amplified pulse, centred on 1.65 V)
and the DC output (the total light) while one LED is on, sampled at ``FS`` Hz.

Steps: band-pass 0.5-4 Hz (forwards and backwards, so no phase shift), drop the edges, clip
spikes, Hann window; then the heart rate by a harmonic-sum spectrum cross-checked with a count
of the individual beats, and the pulse amplitude at that rate.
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


HIGHPASS = _biquad(0.5, highpass=True)
LOWPASS = _biquad(4.0, highpass=False)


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


def spectral_rate(windowed: np.ndarray, wsum: float) -> float:
    """Heart rate by the harmonic-sum spectrum: the pulse is not a sine, so its second
    harmonic counts too. Interpolated between the 0.5 bpm bins."""
    grid = np.arange(MIN_BPM, MAX_BPM + 0.01, 0.5)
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
    return bpm


def beat_rate(x: np.ndarray) -> tuple[float, float, int]:
    """Heart rate by counting individual beats (the dips): rate, regularity (the coefficient of
    variation of the intervals, lower is steadier) and how many beats. Rate 0 if too few."""
    n = len(x)
    sd = math.sqrt(float(np.mean(x * x)))
    refractory = int(0.3 * FS)
    beats: list[int] = []
    for i in range(5, n - 5):
        if x[i] > -0.5 * sd:
            continue
        neighbourhood = x[i - 5 : i + 6]
        if x[i] > neighbourhood.min():
            continue
        if beats and i - beats[-1] < refractory:
            if x[i] < x[beats[-1]]:
                beats[-1] = i
            continue
        beats.append(i)
    if len(beats) < 4:
        return 0.0, 1.0, len(beats)
    intervals = np.diff(beats) / FS
    median = float(np.median(intervals))
    kept = intervals[(intervals > 0.6 * median) & (intervals < 1.6 * median)]
    if len(kept) < 3:
        return 0.0, 1.0, len(beats)
    cv = float(np.std(kept) / np.mean(kept))
    return 60.0 / median, cv, len(beats)


def noise_ratio(windowed: np.ndarray, wsum: float, bpm: float) -> float:
    """Power of the pulse over the typical power at the other frequencies (signal to noise)."""
    a1 = amplitudes(windowed, wsum, np.array([bpm]))[0]
    a2 = amplitudes(windowed, wsum, np.array([2 * bpm]))[0]
    signal = (a1 * a1 + a2 * a2) / 2
    grid = np.arange(45.0, 200.01, 3.0)
    keep = (
        (np.abs(grid - bpm) >= 18) & (np.abs(grid - 2 * bpm) >= 18) & (np.abs(grid - bpm / 2) >= 9)
    )
    if not keep.any():
        return 0.0
    amp = amplitudes(windowed, wsum, grid[keep])
    noise = float(np.mean(amp * amp))
    return signal / noise if noise > 0 else 0.0


def pulse_amplitude(windowed: np.ndarray, wsum: float, bpm: float) -> float:
    a = amplitudes(windowed, wsum, np.array([bpm, 2 * bpm]))
    return float(math.sqrt(a[0] ** 2 + a[1] ** 2))


@dataclass(frozen=True, slots=True)
class Channel:
    """What one window of one photodiode says."""

    bpm: float
    """Heart rate, from the spectrum, after the octave cross-check with the beat count."""
    beat_bpm: float
    beats: int
    agree: bool
    """Spectrum and beat count give about the same rate."""
    amplitude: float
    """Volts, of the pulse at ``bpm`` (fundamental and first harmonic)."""
    share: float
    """Share of the signal's energy that is at the heart rate (0 to 1): how periodic it is."""
    snr: float
    artifacts: float
    dc_net: float
    """Light of the LED on this photodiode: mean DC minus the dark level, volts."""
    saturated: bool
    pulse_pct: float
    """Pulse amplitude relative to the light, in percent (AC/DC): what the SpO2 compares."""
    quality: float
    """0 (nothing usable) to 1 (a clean pulse)."""
    prepared: Prepared
    """Kept to measure the pulse at another rate (the SpO2 compares two LEDs at one rate)."""


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def analyse(
    ac: np.ndarray, dc: np.ndarray, dark: float, gain: float, rail_hits: int | None = None
) -> Channel | None:
    """One window of one photodiode: AC and DC samples while an LED was on, the DC level in the
    dark just before, and the gain of this photodiode's AC amplifier."""
    if rail_hits is None:
        rail_hits = int(np.count_nonzero((ac < 0.05) | (ac > 3.25)))
    prepared = prepare(ac, rail_hits)
    if prepared is None:
        return None

    bpm = spectral_rate(prepared.windowed, prepared.wsum)
    beat_bpm, cv, beats = beat_rate(prepared.x)
    if beat_bpm > 0 and cv < 0.2:  # octave errors: the spectrum may lock on half or double
        if abs(bpm / 2 - beat_bpm) < 0.1 * beat_bpm:
            bpm /= 2
        elif abs(bpm * 2 - beat_bpm) < 0.1 * beat_bpm:
            bpm *= 2
    agree = not (beat_bpm > 0 and abs(bpm - beat_bpm) > 0.15 * bpm)

    amplitude = pulse_amplitude(prepared.windowed, prepared.wsum, bpm)
    a = amplitudes(prepared.windowed, prepared.wsum, np.array([bpm, 2 * bpm]))
    share = (
        min(1.0, float((a[0] ** 2 + a[1] ** 2) / 2 / prepared.variance))
        if prepared.variance > 0
        else 0.0
    )
    snr = noise_ratio(prepared.windowed, prepared.wsum, bpm)
    dc_net = float(np.mean(dc)) - dark
    saturated = bool(np.max(dc) > SATURATION_V)
    pulse_pct = amplitude / gain / dc_net * 100 if dc_net > 0 else 0.0

    # A peak at the edge of the search range is the noise floor, not a pulse (a "40 bpm").
    at_edge = bpm <= MIN_BPM + 1 or bpm >= MAX_BPM - 1
    quality = 0.0
    if not saturated and dc_net >= 0.01 and prepared.artifacts <= 30 and not at_edge:
        # Noise alone always has a highest peak, so both must hold: most of the energy at one
        # rate, and a peak well above the noise (noise alone stays under an SNR of about 8,
        # measured on simulated signals; a faint real pulse is above it).
        periodic = clamp01((share - 0.45) / 0.40)
        clean = clamp01(math.log10(max(snr, 1.0) / 8.0) / math.log10(100.0 / 8.0))
        quality = math.sqrt(periodic * clean) * (1.0 if agree else 0.6)
        quality *= clamp01(1.0 - prepared.artifacts / 60.0)
    return Channel(
        bpm=bpm,
        beat_bpm=beat_bpm,
        beats=beats,
        agree=agree,
        amplitude=amplitude,
        share=share,
        snr=snr,
        artifacts=prepared.artifacts,
        dc_net=dc_net,
        saturated=saturated,
        pulse_pct=pulse_pct,
        quality=quality,
        prepared=prepared,
    )
