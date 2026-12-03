import statistics
from collections.abc import Sequence
from datetime import timedelta

from app.domain import Measurement, kinds
from app.processing.base import WindowedProcessor
from app.processing.gsr import OpenCircuitBaseline, conductance

# Fewer samples than this and there is no baseline worth comparing to yet.
MIN_SAMPLES = 10


class GsrActivityProcessor(WindowedProcessor):
    """Skin conductance from the module's voltage, and what makes it readable: how it moves.

    The device sends only the voltage. From the last ``window`` this produces, every second:

    - ``gsr_conductance``: ``conductance`` (µS) and ``resistance`` (Ω) of the latest second;
    - ``gsr_level``: ``level`` (mean of the last ``smoothing``, µS, noise removed) and
      ``baseline`` (median of the window, µS: conductance drifts slowly, the *tonic* level,
      which differs from person to person and from one placement of the electrodes to the next);
    - ``gsr_variation``: ``change`` = ``level - baseline`` (µS), about 0 at rest and rising
      during a response (the *phasic* part), and ``relative`` the same in % of the baseline.
    """

    name = "gsr_activity"
    input_kinds = frozenset({kinds.GSR})
    interval = timedelta(seconds=1)
    window = timedelta(seconds=60)
    smoothing = timedelta(seconds=2)

    def __init__(self, baseline: OpenCircuitBaseline | None = None, supply_mv: float = 3300.0):
        self._baseline = baseline or OpenCircuitBaseline()
        self._supply_mv = supply_mv

    def _conductances(self, data: list[Measurement]) -> list[tuple[Measurement, float, float]]:
        """(measurement, µS, Ω) of the samples that touch the skin. Older firmwares computed
        the conductance themselves: it is used when it is there."""
        for m in data:
            voltage = m.fields.get("voltage")
            if isinstance(voltage, int | float):
                self._baseline.observe(m.device_id, float(voltage), m.timestamp.timestamp())
        converted = []
        for m in data:
            ready = m.fields.get("conductance")
            if isinstance(ready, int | float) and not isinstance(ready, bool) and ready > 0:
                converted.append((m, float(ready), 1e6 / float(ready)))
                continue
            voltage = m.fields.get("voltage")
            open_mv = self._baseline.open_circuit_mv(m.device_id)
            if isinstance(voltage, int | float) and open_mv is not None:
                result = conductance(float(voltage), open_mv, self._supply_mv)
                if result:
                    converted.append((m, *result))
        return converted

    def process(self, data: list[Measurement]) -> Sequence[Measurement]:
        samples = self._conductances(data)
        if len(samples) < MIN_SAMPLES:
            return []

        latest = samples[-1][0].timestamp
        recent = [(c, r) for m, c, r in samples if latest - m.timestamp <= self.smoothing]
        last_second = [c for m, c, _ in samples if latest - m.timestamp <= timedelta(seconds=1)]
        level = statistics.fmean(c for c, _ in recent)
        baseline = statistics.median(c for _, c, _ in samples)
        change = level - baseline
        device_id = data[-1].device_id
        return [
            Measurement(
                kind=kinds.GSR_CONDUCTANCE,
                device_id=device_id,
                fields={
                    "conductance": statistics.fmean(last_second),
                    "resistance": statistics.fmean(r for _, r in recent),
                },
                timestamp=latest,
            ),
            Measurement(
                kind=kinds.GSR_LEVEL,
                device_id=device_id,
                fields={"level": level, "baseline": baseline},
                timestamp=latest,
            ),
            Measurement(
                kind=kinds.GSR_VARIATION,
                device_id=device_id,
                fields={
                    "change": change,
                    "relative": 100 * change / baseline if baseline > 0 else 0.0,
                },
                timestamp=latest,
            ),
        ]
