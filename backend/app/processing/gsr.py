"""Skin conductance from the voltage of the Grove GSR module.

The device only sends the voltage (it processes nothing). The module outputs a voltage that
drops as the skin between the electrodes conducts more; Seeed's formula turns it into a
resistance: ``R = (1024 + 2x) * 10000 / (512 - x)``, with ``x`` the 10-bit reading at the
supply voltage and 512 the reading with nothing touching the electrodes. In volts:

    R = 10000 * (supply + 2 * v) / (open_circuit - v)

where ``open_circuit`` is the voltage with nothing touching. It depends on the module's
potentiometer, so rather than being a number somebody must get right it is *measured*: it is
the highest voltage the module read recently (the electrodes are open before someone puts
their fingers on them). A setting can pin it instead.
"""

from collections import defaultdict, deque

MIN_DROP_MV = 20.0
"""Below this drop from the open-circuit voltage there is no contact worth a conductance."""


def conductance(voltage_mv: float, open_circuit_mv: float, supply_mv: float = 3300.0):
    """(conductance in µS, resistance in Ω), or None without contact (or without a baseline)."""
    drop = open_circuit_mv - voltage_mv
    if drop < MIN_DROP_MV or voltage_mv <= 0:
        return None
    ohms = 10000.0 * (supply_mv + 2 * voltage_mv) / drop
    return 1e6 / ohms, ohms


class OpenCircuitBaseline:
    """The voltage of each device's module with nothing touching it."""

    def __init__(self, fixed_mv: float | None = None, window_s: float = 300.0) -> None:
        self._fixed = fixed_mv
        self._window = window_s
        # Per device, the highest voltage of each second, newest last.
        self._seen: dict[str, deque[tuple[int, float]]] = defaultdict(deque)

    def observe(self, device_id: str, voltage_mv: float, time_s: float) -> None:
        if not 0 < voltage_mv <= 3300:
            return
        seen = self._seen[device_id]
        second = int(time_s)
        if seen and seen[-1][0] == second:
            seen[-1] = (second, max(seen[-1][1], voltage_mv))
        else:
            seen.append((second, voltage_mv))
        while seen and seen[0][0] < second - self._window:
            seen.popleft()

    def open_circuit_mv(self, device_id: str) -> float | None:
        if self._fixed is not None:
            return self._fixed
        seen = self._seen.get(device_id)
        return max(v for _, v in seen) if seen else None


def live_reading(
    baseline: OpenCircuitBaseline,
    supply_mv: float,
    device_id: str,
    reading: dict,
    time_s: float,
) -> dict:
    """A reading the device reported (just the voltage), with its conductance for the website."""
    voltage = reading.get("voltage")
    if not reading.get("active", True) or not isinstance(voltage, int | float):
        return reading
    baseline.observe(device_id, float(voltage), time_s)
    open_mv = baseline.open_circuit_mv(device_id)
    enriched = dict(reading)
    if open_mv is not None:
        enriched["open_circuit_mv"] = open_mv
        result = conductance(float(voltage), open_mv, supply_mv)
        if result:
            enriched["conductance"], enriched["resistance"] = result
    return enriched
