"""Synthetic photoplethysmograph signals, to test the oximeter against a known truth."""

import numpy as np

from app.processing.oximetry.dsp import FS


def ppg_window(
    bpm: float,
    seconds: float = 8.0,
    pulse_pct: float = 0.05,
    dc_net: float = 1.5,
    gain: float = 101.0,
    dark: float = 0.205,
    noise_mv: float = 1.0,
    seed: int = 1,
    bursts: int = 0,
    start_phase: float = 0.0,
):
    """AC and DC samples of one photodiode while its LED is on.

    The pulse is the sum of a fundamental and a second harmonic (it is not a sine), as dips
    below the 1.65 V rest of the AC output. ``pulse_pct`` is AC/DC in percent at the output of
    the amplifier of gain ``gain``.
    """
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * FS)) / FS + start_phase
    f = bpm / 60.0
    shape = np.sin(2 * np.pi * f * t) + 0.35 * np.sin(4 * np.pi * f * t + 0.6)
    amplitude = pulse_pct / 100.0 * dc_net * gain  # volts at the AC output
    ac = 1.65 - amplitude * shape + rng.normal(0, noise_mv / 1000.0, len(t))
    for _ in range(bursts):  # finger movement: a few big jumps
        i = int(rng.integers(0, len(t) - 60))
        ac[i : i + 40] += rng.normal(0, 0.15, 40).cumsum() * 0.2
    dc = dark + dc_net + rng.normal(0, 0.002, len(t))
    return ac, dc, dark, gain


def device_batches(
    seconds: float,
    bpm: float = 75.0,
    spo2: float = 96.0,
    a: float = 110.0,
    b: float = 25.0,
    finger: bool = True,
    noise_mv: float = 1.5,
    seed: int = 1,
    ir_pct: float = 0.04,
    ma: tuple[float, float] = (4.5, 6.5),
    gain: tuple[float, float] = (48.0, 101.0),
    epoch_ms: int = 0,
    rate: float = FS,
    drop: float = 0.0,
):
    """What the firmware sends: batches of 10 samples, following its measuring cycle.

    dark, IR settling, IR measuring (8 s), dark, red settling, red measuring (14 s), and again.
    ``rate`` is the real number of samples per second (the board does about 36, not 50): the
    pulse is a function of real time, and with ``epoch_ms`` every batch carries the device clock
    of its first sample. ``drop`` is the fraction of batches lost on the way.
    The true SpO2 fixes the ratio of ratios R = (110 - spo2) / 25 between the two LEDs. The IR
    photodiode (board 3) only sees the IR LED. Yields (event data, seconds since the start).
    """
    rng = np.random.default_rng(seed)
    ratio = (a - spo2) / b
    cycle = [
        (0, 30, 0, None),  # dark, 0.6 s
        (1, 125, 0, "ir"),  # IR, settling
        (1, 400, 1, "ir"),  # IR, measuring (8 s)
        (0, 30, 0, None),
        (2, 125, 0, "red"),
        (2, 700, 1, "red"),  # red, measuring (14 s)
    ]
    samples = {k: [] for k in ("blk", "ph", "st", "r_dc", "i_dc", "r_ac", "i_ac")}
    total = int(seconds * rate)
    block, produced, t_phase = 0, 0, 0.0
    while produced < total:
        for phase, count, settled, led in cycle:
            block += 1
            for k in range(count):
                if produced >= total:
                    break
                t = t_phase + k / rate
                shape = np.sin(2 * np.pi * bpm / 60 * t) + 0.35 * np.sin(
                    4 * np.pi * bpm / 30 * t + 0.6
                )
                noise = rng.normal(0, noise_mv / 1000, 2)
                if not finger and led:
                    r_dc, i_dc = 3.03, 0.7  # open air: the red photodiode saturates
                    r_ac, i_ac = 1.65 + noise[0], 1.65 + noise[1]
                elif led == "ir":
                    r_dc, i_dc = 0.205 + 1.5, 0.205 + 1.2
                    amp = ir_pct / 100
                    r_ac = 1.65 - amp * 1.5 * gain[0] * shape + noise[0]
                    i_ac = 1.65 - amp * 1.2 * gain[1] * shape + noise[1]
                elif led == "red":
                    r_dc, i_dc = 0.205 + 1.5, 0.205 + 0.0
                    amp = ir_pct * ratio / 100
                    r_ac = 1.65 - amp * 1.5 * gain[0] * shape + noise[0]
                    i_ac = 1.65 + noise[1]
                else:
                    r_dc, i_dc = 0.205, 0.205
                    r_ac, i_ac = 1.65 + noise[0], 1.65 + noise[1]
                for key, value in zip(
                    samples, (block, phase, settled, r_dc, i_dc, r_ac, i_ac), strict=True
                ):
                    samples[key].append(value)
                produced += 1
            t_phase += count / rate
    for start in range(0, total, 10):
        s = slice(start, start + 10)
        if drop and rng.random() < drop:
            continue
        yield (
            {
                "t0": epoch_ms + round(start / rate * 1000) if epoch_ms else 0,
                "dt_ms": 20,
                "blk": samples["blk"][s],
                "ph": samples["ph"][s],
                "st": samples["st"][s],
                "dc": [samples["r_dc"][s], samples["i_dc"][s]],
                "ac": [samples["r_ac"][s], samples["i_ac"][s]],
                "gain": list(gain),
                "ma": list(ma),
            },
            (start + 9) / rate,
        )
