import numpy as np
import pytest

from app.processing.oximetry import Batch, OximeterStream
from tests.oximetry_signals import device_batches


def run(seconds, **kwargs):
    stream = OximeterStream()
    results = []
    for data, at in device_batches(seconds, **kwargs):
        results += stream.feed(Batch.parse(data), arrival=1_000_000 + at)
    return results


def test_results_come_often_while_the_cycle_runs():
    """The old design gave one heart rate per 28 s cycle at best."""
    results = run(120, bpm=75, spo2=96)
    heart_rates = [r for r in results if r.heart_rate_updated]
    gaps = np.diff([r.time for r in heart_rates])
    assert len(heart_rates) >= 25, len(heart_rates)  # one per ~4 s, against one per 28 s
    assert float(np.median(gaps)) <= 3.0
    # Starts as soon as a block has five settled seconds.
    assert heart_rates[0].time - 1_000_000 < 12


@pytest.mark.parametrize("bpm", [58, 75, 104])
def test_heart_rate_is_accurate(bpm):
    results = run(90, bpm=bpm)
    late = [r.heart_rate.value for r in results if r.heart_rate and r.time - 1_000_000 > 20]
    assert late
    assert np.median(late) == pytest.approx(bpm, abs=2.0)
    assert max(abs(v - bpm) for v in late) < 5


@pytest.mark.parametrize("truth", [92.0, 96.0, 99.0])
def test_spo2_follows_the_ratio_of_ratios(truth):
    results = run(150, spo2=truth)
    late = [r.spo2.value for r in results if r.spo2 and r.time - 1_000_000 > 60]
    assert late
    assert np.median(late) == pytest.approx(truth, abs=2.0)


def test_a_low_spo2_is_not_pulled_up_to_the_usual_one():
    """The prior only helps when evidence is thin: given a clean signal, a true 88 shows."""
    results = run(240, spo2=88.0)
    late = [r.spo2.value for r in results if r.spo2 and r.time - 1_000_000 > 150]
    assert np.median(late) == pytest.approx(88.0, abs=2.5)


def test_values_stay_in_their_ranges():
    for seed in range(5):
        for r in run(120, spo2=96.0, noise_mv=20, seed=seed):
            if r.spo2:
                assert 80.0 <= r.spo2.value <= 100.0
            if r.heart_rate:
                assert 40.0 <= r.heart_rate.value <= 180.0


def test_every_value_keeps_its_raw_estimate_and_a_quality():
    results = run(100)
    spo2s = [r.spo2 for r in results if r.spo2]
    assert spo2s
    for tracked in spo2s:
        assert 0.0 <= tracked.quality <= 1.0
        assert tracked.raw != 0


def test_no_finger_gives_no_values():
    results = run(90, finger=False, ma=(1.0, 1.0))
    assert results
    assert all(r.heart_rate is None and r.spo2 is None for r in results)
    assert {r.status for r in results} == {"no_finger"}


def test_a_good_recording_ends_up_ok():
    results = run(120)
    assert results[-1].status == "ok"
    assert results[-1].heart_rate is not None and results[-1].spo2 is not None


def test_malformed_batches_are_refused():
    with pytest.raises(ValueError):
        Batch.parse(
            {
                "blk": [1, 2],
                "ph": [1],
                "st": [1, 1],
                "dc": [[1, 2], [1, 2]],
                "ac": [[1, 2], [1, 2]],
                "gain": [1, 1],
                "ma": [1, 1],
            }
        )
    with pytest.raises((ValueError, KeyError)):
        Batch.parse(
            {
                "blk": [],
                "ph": [],
                "st": [],
                "dc": [[], []],
                "ac": [[], []],
                "gain": [1, 1],
                "ma": [1, 1],
            }
        )
