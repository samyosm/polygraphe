import json

import pytest
from starlette.websockets import WebSocketDisconnect

from app.control import DeviceHub, DeviceNotConnectedError
from app.domain import Stage
from tests.conftest import TOKEN

DEVICE = f"/ws/devices/bench?token={TOKEN}"


def event(name, data=None, retain=None):
    message = {"event": name, "data": data or {}}
    if retain:
        message["retain"] = retain
    return json.dumps(message)


# --- hub ---------------------------------------------------------------------------------


def test_hub_keeps_latest_and_history_but_not_streams():
    hub = DeviceHub()
    hub.publish_event("d", "state", {"n": 1}, "latest")
    hub.publish_event("d", "state", {"n": 2}, "latest")
    hub.publish_event("d", "log", {"text": "a"})
    hub.publish_event("d", "log", {"text": "b"}, "history")
    hub.publish_event("d", "samples", {"x": 1}, "none")

    snapshot = hub.snapshot("d")
    assert snapshot.latest["state"].data == {"n": 2}
    assert [e.data["text"] for e in snapshot.history] == ["a", "b"]
    assert "samples" not in snapshot.latest
    assert not snapshot.connected


def test_hub_history_is_bounded():
    hub = DeviceHub()
    for i in range(1000):
        hub.publish_event("d", "log", {"i": i})
    history = hub.snapshot("d").history
    assert len(history) < 1000
    assert history[-1].data == {"i": 999}


async def test_hub_command_needs_a_connected_device():
    hub = DeviceHub()
    with pytest.raises(DeviceNotConnectedError):
        await hub.send_command("nobody", "calibrate", {})

    sent = []

    async def send(frame):
        sent.append(frame)

    with hub.attach("d", send):
        command_id = await hub.send_command("d", "calibrate", {"x": 1})
    assert sent == [{"command": "calibrate", "id": command_id, "args": {"x": 1}}]
    with pytest.raises(DeviceNotConnectedError):
        await hub.send_command("d", "calibrate", {})


# --- through the API ---------------------------------------------------------------------


def test_events_are_relayed_to_watchers_and_not_stored(anonymous):
    with anonymous.websocket_connect(DEVICE) as device:
        device.send_text(event("oximeter.state", {"mode": "cycle"}, "latest"))
        device.send_text(event("log", {"text": "hello"}))
        device.send_text('{"type": "heart_rate", "value": 70}')
        # Frames are handled in order: the answer to an invalid one means the rest is done.
        device.send_text("{}")
        assert device.receive_json()["status"] == "error"
        with anonymous.websocket_connect("/devices/bench/live") as live:
            snapshot = live.receive_json()
            assert snapshot["kind"] == "snapshot"
            assert snapshot["connected"] and snapshot["controllable"]
            assert snapshot["latest"]["oximeter.state"]["data"] == {"mode": "cycle"}
            assert [e["name"] for e in snapshot["history"]] == ["log"]

            device.send_text(event("log", {"text": "later"}))
            message = live.receive_json()
            assert message["kind"] == "event"
            assert message["name"] == "log"
            assert message["data"] == {"text": "later"}

    stored = anonymous.app.state.services.measurements.inner
    assert {m.kind for m in stored.all(Stage.RAW)} == {"heart_rate"}


def test_watchers_hear_when_the_device_disconnects(anonymous):
    with anonymous.websocket_connect("/devices/bench/live") as live:
        assert live.receive_json()["connected"] is False
        with anonymous.websocket_connect(DEVICE):
            assert live.receive_json() == {"kind": "connection", "connected": True}
        assert live.receive_json() == {"kind": "connection", "connected": False}


def test_a_frame_may_mix_measurements_and_events(anonymous):
    frame = json.dumps(
        [
            {"type": "heart_rate", "value": 71},
            {"event": "log", "data": {"text": "x"}},
        ]
    )
    with anonymous.websocket_connect(DEVICE) as device:
        device.send_text(frame)
        device.send_text("{}")  # invalid: the server answers, so the first frame is done
        assert device.receive_json()["status"] == "error"
    snapshot = anonymous.app.state.services.hub.snapshot("bench")
    assert [e.name for e in snapshot.history] == ["log"]


def test_operator_commands_reach_the_device(client):
    with client.websocket_connect(DEVICE) as device:
        device.send_text(event("hello"))
        response = client.post(
            "/devices/bench/commands",
            json={"command": "diagnose", "args": {"tests": ["leds"]}},
        )
        assert response.status_code == 202
        assert device.receive_json() == {
            "command": "diagnose",
            "id": response.json()["id"],
            "args": {"tests": ["leds"]},
        }


def test_commands_require_the_operator(anonymous):
    with anonymous.websocket_connect(DEVICE):
        response = anonymous.post("/devices/bench/commands", json={"command": "calibrate"})
    assert response.status_code == 401


def test_command_to_an_absent_device_is_404(client):
    response = client.post("/devices/nobody/commands", json={"command": "calibrate"})
    assert response.status_code == 404


@pytest.mark.parametrize(
    "body",
    [{"command": "not valid!"}, {"command": ""}, {"command": "x", "args": {"blob": "a" * 5000}}],
)
def test_bad_commands_are_rejected(client, body):
    with client.websocket_connect(DEVICE):
        assert client.post("/devices/bench/commands", json=body).status_code == 422


def test_the_dummy_device_takes_no_commands(client):
    services = client.app.state.services
    assert not services.hub.is_controllable("dummy-1")
    assert client.post("/devices/dummy-1/commands", json={"command": "x"}).status_code == 404


def test_device_websocket_still_rejects_a_bad_token(anonymous):
    with pytest.raises(WebSocketDisconnect), anonymous.websocket_connect("/ws/devices/bench"):
        pass


# --- an empty text field read back from InfluxDB -------------------------------------------


def test_empty_text_fields_survive_a_round_trip_through_influx():
    from datetime import UTC, datetime

    from influxdb_client.client.flux_table import FluxRecord

    from app.api.schemas import MeasurementOut
    from app.domain import Stage
    from app.storage.measurements.influx import _group_records

    when = datetime(2026, 12, 3, tzinfo=UTC)

    def record(field, value):
        return FluxRecord(
            0,
            {
                "result": "_result",
                "table": 0,
                "_measurement": "oximeter_status",
                "device_id": "d",
                "_time": when,
                "_field": field,
                "_value": value,
            },
        )

    # What Influx returns for {"status": "ok", "reason": ""}: the empty string comes back as null.
    [measurement] = _group_records([record("status", "ok"), record("reason", None)])
    assert dict(measurement.fields) == {"status": "ok", "reason": ""}
    # The API must be able to send it (it answered 500 before).
    assert MeasurementOut.from_domain(Stage.RAW, measurement).fields["reason"] == ""


# --- the operator decides when a device measures ---------------------------------------------


def acquisition(state):
    return event("device.acquisition", {"state": state}, "latest")


def test_starting_a_trial_turns_the_device_on_and_stopping_turns_it_off(client):
    trial_id = client.post("/trials", json={"title": "t"}).json()["id"]
    with client.websocket_connect(DEVICE) as device:
        device.send_text(acquisition("idle"))
        client.post(f"/trials/{trial_id}/start", json={"device_id": "bench"})
        assert device.receive_json()["args"] == {"state": "recording"}
        client.post(f"/trials/{trial_id}/stop")
        assert device.receive_json()["args"] == {"state": "idle"}


def test_a_device_that_reboots_during_a_recording_is_told_to_resume(client):
    trial_id = client.post("/trials", json={"title": "t"}).json()["id"]
    client.post(f"/trials/{trial_id}/start", json={"device_id": "bench"})  # not connected yet
    with client.websocket_connect(DEVICE) as device:
        device.send_text(acquisition("idle"))  # what a freshly booted device says
        command = device.receive_json()
        assert command["command"] == "acquisition.set"
        assert command["args"] == {"state": "recording"}


def test_the_device_stays_idle_when_no_trial_records_it(client):
    with client.websocket_connect(DEVICE) as device:
        device.send_text(acquisition("recording"))  # e.g. the server restarted meanwhile
        assert device.receive_json()["args"] == {"state": "idle"}


async def test_reconcile_follows_the_trials_and_leaves_previews_alone():
    hub = DeviceHub()
    sent = []

    async def send(frame):
        sent.append(frame["args"]["state"])

    trial = {"id": None}
    from app.control import AcquisitionService

    service = AcquisitionService(hub, lambda device_id: trial["id"])
    report = lambda state: hub.publish_event("d", "device.acquisition", {"state": state}, "latest")  # noqa: E731

    with hub.attach("d", send):
        await service.reconcile("d")  # nothing reported yet (an older firmware): nothing to do
        report("idle")
        await service.reconcile("d")
        assert sent == []

        trial["id"] = "t1"
        await service.reconcile("d")
        assert sent == ["recording"]
        report("recording")
        await service.reconcile("d")
        assert sent == ["recording"]

        trial["id"] = None
        await service.reconcile("d")
        assert sent == ["recording", "idle"]

        report("preview")  # the operator is checking the sensors: not ours to stop
        await service.reconcile("d")
        assert sent == ["recording", "idle"]
