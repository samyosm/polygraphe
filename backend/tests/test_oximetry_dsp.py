import numpy as np
import pytest

from app.processing.oximetry.dsp import MAX_BPM, MIN_BPM, analyse
from app.processing.oximetry.tracking import PeakVoter
from tests.oximetry_signals import ppg_window


@pytest.mark.parametrize("bpm", [48, 60, 72, 95, 130, 165])
def test_heart_rate_is_recovered_from_a_clean_pulse(bpm):
    channel = analyse(*ppg_window(bpm, seconds=8))
    assert channel is not None
    assert channel.bpm == pytest.approx(bpm, abs=1.5)
    assert channel.quality > 0.6


def test_pulse_amplitude_relative_to_the_light_is_recovered():
    for pct in (0.02, 0.05, 0.1):
        channel = analyse(*ppg_window(72, pulse_pct=pct))
        # Fundamental plus the first harmonic of the test pulse: 1.06 times its fundamental.
        assert channel.pulse_pct == pytest.approx(pct * 1.06, rel=0.15)


def test_a_longer_window_is_at_least_as_good():
    short = analyse(*ppg_window(80, seconds=5, noise_mv=8))
    long = analyse(*ppg_window(80, seconds=12, noise_mv=8))
    assert abs(long.bpm - 80) <= abs(short.bpm - 80) + 0.5


def test_a_peak_at_the_edge_of_the_range_is_never_a_pulse():
    """Noise has a highest peak too: at the bottom of the range it is the drift, not a "40 bpm"."""
    for seconds in (5, 8, 12):
        for seed in range(40):
            c = analyse(*ppg_window(72, seconds, pulse_pct=0.0, noise_mv=3, seed=seed))
            if c.quality > 0:
                assert MIN_BPM + 1 < c.bpm < MAX_BPM - 1


def test_a_pulse_stands_out_of_the_spectrum_far_more_than_noise_does():
    """The prominence of the highest peak is what tells them apart (AUC 0.94 on real sessions)."""
    noise = [
        analyse(*ppg_window(72, 8, pulse_pct=0.0, noise_mv=n, seed=s)).prominence
        for s in range(60)
        for n in (1, 3, 10)
    ]
    faint = [
        analyse(*ppg_window(80, 8, pulse_pct=0.01, noise_mv=10, seed=s)).prominence
        for s in range(30)
    ]
    assert np.percentile(noise, 95) < 20
    assert np.median(faint) > 40
    assert np.percentile(faint, 10) > np.percentile(noise, 95)


def test_a_noisy_pulse_scores_lower_than_a_clean_one():
    clean = analyse(*ppg_window(72, pulse_pct=0.005, noise_mv=1))
    noisy = analyse(*ppg_window(72, pulse_pct=0.005, noise_mv=25))
    assert noisy.quality < clean.quality


def test_a_saturated_photodiode_is_unusable():
    ac, dc, dark, gain = ppg_window(72)
    channel = analyse(ac, dc + 3.0, dark, gain)
    assert channel.saturated and channel.quality == 0


def test_too_short_a_window_is_refused():
    ac, dc, dark, gain = ppg_window(72, seconds=1.0)
    assert analyse(ac, dc, dark, gain) is None
    assert analyse(np.array([1.65] * 10), np.array([1.0] * 10), 0.2, 101.0) is None


# --- deciding from several windows ---------------------------------------------------------


def votes(voter, *peaks):
    for time, bpm, prominence, block in peaks:
        voter.add(bpm, prominence, time, block)
    return voter.decide(peaks[-1][0])


def test_agreeing_windows_of_different_blocks_give_a_rate():
    voter = PeakVoter()
    result = votes(
        voter,
        (0, 75.0, 14, 1),
        (2, 75.5, 13, 1),
        (4, 74.8, 15, 1),
        (30, 75.2, 12, 2),
        (32, 76, 14, 2),
    )
    assert result is not None and result[0] == pytest.approx(75.3, abs=0.6)


def test_overlapping_windows_of_one_block_are_not_enough_unless_the_pulse_is_clear():
    """A burst of movement fills a block with the same broad bump: not four independent votes."""
    weak = votes(PeakVoter(), *[(t, 125.0, 12, 1) for t in (0, 2, 4, 6, 8)])
    assert weak is None
    clear = votes(PeakVoter(), *[(t, 75.0, 40, 1) for t in (0, 2, 4, 6, 8)])
    assert clear is not None and clear[0] == pytest.approx(75.0)


def test_scattered_peaks_do_not_agree_and_faint_ones_do_not_vote():
    scattered = votes(
        PeakVoter(), (0, 60.0, 20, 1), (2, 90.0, 20, 1), (30, 120.0, 20, 2), (32, 150.0, 20, 2)
    )
    assert scattered is None
    faint = votes(PeakVoter(), *[(t, 75.0, 8, k) for t, k in ((0, 1), (2, 1), (30, 2), (32, 2))])
    assert faint is None


def test_old_votes_expire():
    voter = PeakVoter(history_s=60)
    for t, k in ((0, 1), (2, 1), (4, 2), (6, 2)):
        voter.add(75.0, 20, t, k)
    assert voter.decide(10) is not None
    assert voter.decide(200) is None
