from datetime import timedelta

import pytest

from app.bus import StoredMeasurements
from app.domain import Measurement, Stage, kinds
from app.domain.measurement import utc_now
from app.processing import ProcessingContext, ProcessingEngine
from app.processing.processors import (
    GsrActivityProcessor,
    HeartRateStatsProcessor,
    SpO2StatsProcessor,
)


def samples(kind, values, device="dev", end=None):
    end = end or utc_now()
    return [
        Measurement.single(kind, device, v, end - timedelta(seconds=len(values) - i))
        for i, v in enumerate(values)
    ]


def test_heart_rate_stats_drop_outliers():
    [result] = HeartRateStatsProcessor().process(samples(kinds.HEART_RATE, [60, 70, 80, 500]))
    assert result.kind == kinds.HEART_RATE_STATS
    assert result.fields["mean"] == 70
    assert result.fields["count"] == 3
    assert result.fields["rejected"] == 1


def test_processors_return_nothing_without_data():
    assert HeartRateStatsProcessor().process([]) == []
    assert SpO2StatsProcessor().process([]) == []


def test_spo2_desaturation_flag():
    [ok] = SpO2StatsProcessor().process(samples(kinds.SPO2, [97, 98, 96]))
    [low] = SpO2StatsProcessor().process(samples(kinds.SPO2, [97, 88, 96]))
    assert ok.fields["desaturation"] is False
    assert low.fields["desaturation"] is True


async def test_run_fetches_window_and_stores_processed(repository):
    now = utc_now()
    old = samples(kinds.HEART_RATE, [200], end=now - timedelta(minutes=5))
    recent = samples(kinds.HEART_RATE, [70, 72, 74], end=now)
    other_device = samples(kinds.HEART_RATE, [150], device="other", end=now)
    await repository.write(Stage.RAW, old + recent + other_device)

    await HeartRateStatsProcessor().run(ProcessingContext("dev", repository, now))

    [stored] = repository.all(Stage.PROCESSED)
    assert stored.fields["mean"] == 72
    assert stored.device_id == "dev"


async def test_engine_only_runs_for_devices_with_new_data(repository):
    now = utc_now()
    await repository.write(Stage.RAW, samples(kinds.HEART_RATE, [70], end=now))
    processor = HeartRateStatsProcessor()
    engine = ProcessingEngine(repository, [processor], clock=lambda: now)

    await engine.run_pending(processor)
    assert repository.all(Stage.PROCESSED) == []

    # Irrelevant kind.
    engine.on_measurements(StoredMeasurements(Stage.RAW, samples(kinds.SPO2, [98])))
    await engine.run_pending(processor)
    assert repository.all(Stage.PROCESSED) == []

    engine.on_measurements(StoredMeasurements(Stage.PROCESSED, samples(kinds.HEART_RATE, [70])))
    await engine.run_pending(processor)
    assert repository.all(Stage.PROCESSED) == []

    engine.on_measurements(StoredMeasurements(Stage.RAW, samples(kinds.HEART_RATE, [70])))
    await engine.run_pending(processor)
    assert len(repository.all(Stage.PROCESSED)) == 1


def gsr_samples(values, device="dev", end=None):
    end = end or utc_now()
    return [
        Measurement(
            kinds.GSR,
            device,
            {"conductance": v, "resistance": 1e6 / v, "voltage": 1200.0},
            end - timedelta(seconds=(len(values) - i) * 0.1),
        )
        for i, v in enumerate(values)
    ]


def test_gsr_activity_is_flat_at_rest():
    conductance, level, variation = GsrActivityProcessor().process(gsr_samples([4.0] * 50))
    assert (conductance.kind, level.kind, variation.kind) == (
        kinds.GSR_CONDUCTANCE,
        kinds.GSR_LEVEL,
        kinds.GSR_VARIATION,
    )
    assert conductance.fields["conductance"] == 4.0
    assert level.fields["level"] == level.fields["baseline"] == 4.0
    assert variation.fields["change"] == 0
    assert variation.fields["relative"] == 0


def test_gsr_activity_shows_a_response_above_the_baseline():
    # A long stretch at 4 µS, then a burst to 5 µS in the last second.
    _, _, variation = GsrActivityProcessor().process(gsr_samples([4.0] * 590 + [5.0] * 10))
    assert 0.2 < variation.fields["change"] < 1.0
    assert variation.fields["relative"] > 5


def test_gsr_activity_ignores_samples_without_conductance_and_waits_for_enough_data():
    out_of_range = [Measurement.single(kinds.GSR, "dev", 0) for _ in range(20)]
    for m in out_of_range:
        assert "conductance" not in m.fields
    assert GsrActivityProcessor().process(out_of_range) == []
    assert GsrActivityProcessor().process(gsr_samples([4.0] * 3)) == []


def voltage_samples(volts, device="dev", end=None):
    end = end or utc_now()
    return [
        Measurement(
            kinds.GSR, device, {"voltage": v}, end - timedelta(seconds=(len(volts) - i) * 0.1)
        )
        for i, v in enumerate(volts)
    ]


def test_gsr_conductance_is_computed_here_from_the_voltage():
    from app.processing.gsr import OpenCircuitBaseline

    baseline = OpenCircuitBaseline()
    # Nothing touching for a while (the module reads 2130 mV), then fingers on the electrodes.
    open_air = voltage_samples([2130.0] * 30, end=utc_now() - timedelta(seconds=10))
    touching = voltage_samples([1500.0] * 30)
    processor = GsrActivityProcessor(baseline)
    conductance, level, _ = processor.process(open_air + touching)
    assert conductance.fields["conductance"] > 0
    assert conductance.fields["resistance"] == pytest.approx(
        1e6 / conductance.fields["conductance"]
    )
    # R = 10000 (3300 + 2 * 1500) / (2130 - 1500) = 100 kOhm, i.e. 10 microsiemens.
    assert level.fields["level"] == pytest.approx(10.0, rel=0.01)


def test_the_open_circuit_voltage_is_measured_not_assumed():
    """The module of this project reads about 2130 mV open, not the 1650 mV the firmware assumed,
    so a fixed value never gave a conductance."""
    from app.processing.gsr import OpenCircuitBaseline, conductance

    baseline = OpenCircuitBaseline()
    assert baseline.open_circuit_mv("d") is None
    for second, volts in enumerate([2125, 2131, 2129, 1700, 1650]):
        baseline.observe("d", volts, second)
    assert baseline.open_circuit_mv("d") == 2131
    assert conductance(1650, 2131) is not None
    assert conductance(2131, 2131) is None  # no contact: no conductance
    assert OpenCircuitBaseline(fixed_mv=2000).open_circuit_mv("d") == 2000
