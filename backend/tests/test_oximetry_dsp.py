import numpy as np
import pytest

from app.processing.oximetry.dsp import MAX_BPM, MIN_BPM, analyse
from tests.oximetry_signals import ppg_window


@pytest.mark.parametrize("bpm", [48, 60, 72, 95, 130, 165])
def test_heart_rate_is_recovered_from_a_clean_pulse(bpm):
    channel = analyse(*ppg_window(bpm, seconds=8))
    assert channel is not None
    assert channel.bpm == pytest.approx(bpm, abs=1.5)
    assert channel.quality > 0.6
    assert channel.agree


def test_pulse_amplitude_relative_to_the_light_is_recovered():
    for pct in (0.02, 0.05, 0.1):
        channel = analyse(*ppg_window(72, pulse_pct=pct))
        # Fundamental plus the first harmonic of the test pulse: 1.06 times its fundamental.
        assert channel.pulse_pct == pytest.approx(pct * 1.06, rel=0.15)


def test_a_longer_window_is_at_least_as_good():
    short = analyse(*ppg_window(80, seconds=5, noise_mv=8))
    long = analyse(*ppg_window(80, seconds=12, noise_mv=8))
    assert abs(long.bpm - 80) <= abs(short.bpm - 80) + 0.5


def test_noise_alone_is_not_a_pulse():
    """No finger: only noise. It must score low whatever the window, and never pass for the
    bottom of the search range."""
    worst = 0.0
    for seconds in (5, 8, 12):
        for seed in range(60):
            for noise in (1, 3, 10):
                c = analyse(*ppg_window(72, seconds, pulse_pct=0.0, noise_mv=noise, seed=seed))
                worst = max(worst, c.quality)
                if c.quality > 0:
                    assert MIN_BPM + 1 < c.bpm < MAX_BPM - 1
    assert worst < 0.25


def test_even_a_faint_pulse_is_found_and_scores_above_noise():
    scores = [
        analyse(*ppg_window(80, 8, pulse_pct=0.01, noise_mv=10, seed=s)).quality for s in range(30)
    ]
    assert min(scores) > 0.25
    assert float(np.median(scores)) > 0.7


def test_a_noisy_pulse_scores_lower_than_a_clean_one():
    clean = analyse(*ppg_window(72, pulse_pct=0.005, noise_mv=1))
    noisy = analyse(*ppg_window(72, pulse_pct=0.005, noise_mv=25))
    assert noisy.quality < clean.quality


def test_movement_lowers_the_quality():
    still = analyse(*ppg_window(72, seed=4))
    moving = analyse(*ppg_window(72, seed=4, bursts=4))
    assert moving.quality < still.quality


def test_a_saturated_photodiode_is_unusable():
    ac, dc, dark, gain = ppg_window(72)
    dc = dc + 3.0
    channel = analyse(ac, dc, dark, gain)
    assert channel.saturated and channel.quality == 0


def test_too_short_a_window_is_refused():
    ac, dc, dark, gain = ppg_window(72, seconds=1.0)
    assert analyse(ac, dc, dark, gain) is None
    assert analyse(np.array([1.65] * 10), np.array([1.0] * 10), 0.2, 101.0) is None
