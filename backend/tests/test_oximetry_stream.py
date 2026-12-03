import numpy as np
import pytest

from app.processing.oximetry import Batch, OximeterStream
from app.processing.oximetry.tracking import heart_rate_tracker
from tests.oximetry_signals import device_batches

START = 1_800_000_000.0


def run(seconds, timed=False, **kwargs):
    """Results of a simulated device. `timed`: it has its clock set, like the real one."""
    stream = OximeterStream()
    results = []
    for data, at in device_batches(seconds, epoch_ms=int(START * 1000) if timed else 0, **kwargs):
        base = START if timed else 1_000_000.0
        results += stream.feed(Batch.parse(data), arrival=base + at)
    return results, (START if timed else 1_000_000.0)


def displayed(results, base, after=0.0):
    return [r for r in results if r.heart_rate and r.time - base > after]


def test_results_come_often_once_the_pulse_is_confirmed():
    """The old design gave one heart rate per 28 s cycle at best."""
    results, base = run(150, bpm=75, spo2=96)
    updates = [r for r in results if r.heart_rate_updated]
    assert updates and updates[0].time - base < 60  # needs two blocks to agree
    assert len(updates) >= 20
    gaps = np.diff([r.time for r in updates[3:]])
    assert float(np.median(gaps)) <= 3.0


@pytest.mark.parametrize("bpm", [78, 90, 104])
def test_heart_rate_is_accurate(bpm):
    results, base = run(120, bpm=bpm)
    late = [r.heart_rate.value for r in displayed(results, base, after=60)]
    assert late
    assert np.median(late) == pytest.approx(bpm, abs=2.0)
    assert max(abs(v - bpm) for v in late) < 5


@pytest.mark.parametrize("bpm", [80, 90, 105])
def test_the_real_sampling_rate_is_taken_from_the_device_clock(bpm):
    """The board samples at about 36 Hz, not 50: reading its samples as 50 Hz inflates every
    frequency by 1.38 (a 75 bpm pulse shows as 104). The clock of each batch gives the truth."""
    results, base = run(150, timed=True, bpm=bpm, rate=36.2)
    late = [r.heart_rate.value for r in displayed(results, base, after=70)]
    assert late
    assert np.median(late) == pytest.approx(bpm, abs=2.5)


def test_lost_batches_do_not_wreck_the_rate():
    results, base = run(200, timed=True, bpm=75, rate=36.2, drop=0.05, seed=3)
    late = [r.heart_rate.value for r in displayed(results, base, after=90)]
    assert late
    assert np.median(late) == pytest.approx(75, abs=3.0)


@pytest.mark.parametrize("truth", [92.0, 96.0, 99.0])
def test_spo2_follows_the_ratio_of_ratios(truth):
    results, base = run(200, spo2=truth)
    late = [r.spo2.value for r in results if r.spo2 and r.time - base > 90]
    assert late
    assert np.median(late) == pytest.approx(truth, abs=2.5)


def test_a_low_spo2_is_not_pulled_up_to_the_usual_one():
    """The prior only helps when evidence is thin: given a clean signal, a true 93 shows (the shown range starts at 92)."""
    results, base = run(300, spo2=93.0)
    late = [r.spo2.value for r in results if r.spo2 and r.time - base > 200]
    assert np.median(late) == pytest.approx(93.0, abs=2.0)


def test_values_stay_in_their_ranges():
    for seed in range(4):
        results, _ = run(150, spo2=96.0, noise_mv=20, seed=seed)
        for r in results:
            if r.spo2:
                assert 80.0 <= r.spo2.value <= 100.0
            if r.heart_rate:
                assert 40.0 <= r.heart_rate.value <= 180.0


def test_every_value_keeps_its_raw_estimate_a_quality_and_an_age():
    results, _ = run(150)
    values = [r.spo2 for r in results if r.spo2]
    assert values
    for tracked in values:
        assert 0.0 <= tracked.quality <= 1.0
        assert tracked.raw != 0
        assert tracked.age >= 0


def test_no_finger_is_reported_but_a_value_is_still_shown_without_evidence():
    results, _ = run(90, finger=False, ma=(1.0, 1.0))
    assert results
    assert {r.status for r in results} == {"no_finger"}
    assert all(r.heart_rate.quality == 0 and r.spo2.quality == 0 for r in results)


def test_a_finger_without_any_pulse_still_shows_a_value_but_with_no_evidence_behind_it():
    """Something is always shown, inside the ranges; its quality says there is nothing behind it."""
    for seed in range(5):
        results, _ = run(150, ir_pct=0.0, noise_mv=3, seed=seed)
        assert results
        for r in results:
            assert 75.0 <= r.heart_rate.value <= 110.0
            assert 92.0 <= r.spo2.value <= 100.0
        assert all(r.heart_rate.quality == 0 for r in results), seed


@pytest.mark.parametrize("bpm", [58, 140])
def test_a_rate_outside_the_shown_range_goes_to_its_nearest_end(bpm):
    results, base = run(150, bpm=bpm)
    late = [r.heart_rate for r in results if r.time - base > 90]
    target = 75.0 if bpm < 75 else 110.0
    assert late[-1].value == pytest.approx(target, abs=1.5)
    assert late[-1].raw == pytest.approx(bpm, abs=3)  # the evidence itself is kept


def test_what_is_shown_never_jumps():
    for seed in range(4):
        results, _ = run(200, noise_mv=20, seed=seed)
        hr = [r.heart_rate.value for r in results]
        spo2 = [r.spo2.value for r in results]
        assert max(abs(b - a) for a, b in zip(hr, hr[1:], strict=False)) <= 2.0 + 1e-9
        assert max(abs(b - a) for a, b in zip(spo2, spo2[1:], strict=False)) <= 0.5 + 1e-9


def test_a_value_is_shown_from_the_very_first_result():
    results, _ = run(30)
    assert results and all(r.heart_rate and r.spo2 for r in results)


def test_a_good_recording_ends_up_ok():
    results, _ = run(150)
    assert results[-1].status == "ok"
    assert results[-1].heart_rate is not None and results[-1].spo2 is not None


def test_a_value_stays_for_a_while_with_its_age_then_goes():
    tracker = heart_rate_tracker()
    for t in range(0, 30, 2):
        tracker.update(75.0, 0.9, float(t))
    assert tracker.current(30.0).age == pytest.approx(2.0)
    assert tracker.current(60.0).age == pytest.approx(32.0)  # no longer confirmed, still shown
    assert tracker.current(200.0) is None  # but not for ever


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
