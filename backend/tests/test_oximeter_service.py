import json

from app.domain import Stage, kinds
from tests.conftest import TOKEN
from tests.oximetry_signals import device_batches

DEVICE = f"/ws/devices/bench?token={TOKEN}"
START_MS = 1_800_000_000_000


def send_cycle(device, seconds=45, **kwargs):
    for data, _ in device_batches(seconds, epoch_ms=START_MS, **kwargs):
        device.send_text(json.dumps({"event": "oximeter.raw", "data": data, "retain": "none"}))
    # Frames are handled in order: the answer to an invalid one means the rest is done.
    device.send_text("{}")
    assert device.receive_json()["status"] == "error"


def stored(client, stage, kind):
    return [m for m in client.app.state.services.measurements.inner.all(stage) if m.kind == kind]


def test_a_check_gives_live_results_and_stores_nothing(client):
    with client.websocket_connect("/devices/bench/live") as live:
        live.receive_json()  # the snapshot
        with client.websocket_connect(DEVICE) as device:
            device.send_text(
                json.dumps(
                    {
                        "event": "oximeter.config",
                        "data": {"spo2_a": 110, "spo2_b": 25},
                        "retain": "latest",
                    }
                )
            )
            send_cycle(device, 45)
        names = []
        results = []
        while True:
            message = live.receive_json()
            if message["kind"] == "connection":
                if message["connected"] is False:
                    break
                continue
            names.append(message["name"])
            if message["name"] == "oximeter.result":
                results.append(message["data"])
    assert "oximeter.samples" in names  # the live waveform
    assert "oximeter.raw" not in names  # raw batches are not broadcast
    assert len(results) >= 5  # results during one cycle, not one per cycle
    assert results[-1]["hr_valid"] and abs(results[-1]["hr"] - 75) < 3
    assert results[-1]["recording"] is False
    # Nothing is stored: nobody asked for a recording.
    assert stored(client, Stage.RAW, kinds.OXIMETER_RAW) == []
    assert stored(client, Stage.PROCESSED, kinds.HEART_RATE) == []


def test_a_recording_stores_the_samples_and_the_processed_results(client):
    trial = client.post("/trials", json={"title": "t"}).json()
    with client.websocket_connect(DEVICE) as device:
        client.post(f"/trials/{trial['id']}/start", json={"device_id": "bench"})
        device.receive_json()  # the acquisition command
        send_cycle(device, 45)
        client.post(f"/trials/{trial['id']}/stop")

    samples = stored(client, Stage.RAW, kinds.OXIMETER_RAW)
    assert len(samples) == 45 * 50
    assert {"red_dc", "ir_dc", "red_ac", "ir_ac", "led", "block", "settled"} <= set(
        samples[0].fields
    )
    heart_rates = stored(client, Stage.PROCESSED, kinds.HEART_RATE)
    spo2 = stored(client, Stage.PROCESSED, kinds.SPO2)
    assert len(heart_rates) >= 5
    assert {"value", "raw", "quality"} <= set(heart_rates[0].fields)
    assert abs(heart_rates[-1].fields["value"] - 75) < 3
    assert spo2 and 80 <= spo2[-1].fields["value"] <= 100
    assert stored(client, Stage.PROCESSED, kinds.OXIMETER_STATUS)


def test_the_trial_endpoint_leaves_the_bulk_samples_out(client):
    from datetime import UTC, datetime

    # The samples carry the device's clock: give the trial a clock that covers them.
    trials = client.app.state.services.trials
    at = {"now": START_MS / 1000 - 1}
    trials._clock = lambda: datetime.fromtimestamp(at["now"], UTC)

    trial = client.post("/trials", json={"title": "t"}).json()
    with client.websocket_connect(DEVICE) as device:
        client.post(f"/trials/{trial['id']}/start", json={"device_id": "bench"})
        device.receive_json()
        send_cycle(device, 30)
        at["now"] = START_MS / 1000 + 40
        client.post(f"/trials/{trial['id']}/stop")

    plain = client.get(f"/trials/{trial['id']}/measurements").json()
    assert kinds.OXIMETER_RAW not in {m["kind"] for m in plain}
    assert any(m["kind"] == "heart_rate" for m in plain)
    bulk = client.get(f"/trials/{trial['id']}/measurements", params={"include_bulk": True}).json()
    assert sum(m["kind"] == kinds.OXIMETER_RAW for m in bulk) == 30 * 50


def test_a_malformed_batch_does_not_break_the_connection(anonymous):
    with anonymous.websocket_connect(DEVICE) as device:
        device.send_text(json.dumps({"event": "oximeter.raw", "data": {"blk": [1]}}))
        device.send_text(json.dumps({"event": "oximeter.raw", "data": "nonsense"}))
        device.send_text("{}")
        assert device.receive_json()["status"] == "error"  # still answering


def test_the_gsr_reading_gets_its_conductance_from_the_server(anonymous):
    with anonymous.websocket_connect(DEVICE) as device:
        for volts in (2130.0, 2131.0, 1500.0):  # open, open, fingers on
            device.send_text(
                json.dumps(
                    {
                        "event": "gsr.state",
                        "data": {"active": True, "voltage": volts},
                        "retain": "latest",
                    }
                )
            )
        device.send_text("{}")
        assert device.receive_json()["status"] == "error"
    reading = anonymous.app.state.services.hub.snapshot("bench").latest["gsr.state"].data
    assert reading["voltage"] == 1500.0
    assert reading["open_circuit_mv"] == 2131.0
    assert reading["conductance"] > 0 and reading["resistance"] > 0
