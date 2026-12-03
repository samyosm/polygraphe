import hashlib

import pytest
from fastapi.testclient import TestClient

from app.firmware import FirmwareError, FirmwareStore
from tests.conftest import TOKEN

DEVICE = f"/ws/devices/bench?token={TOKEN}"


def image(size=200_000, magic=0xE9, segments=3, chip=0):
    """What the first bytes of an ESP32 application image look like, then filler."""
    header = bytes([magic, segments, 2, 0x20]) + bytes(8) + chip.to_bytes(2, "little") + bytes(2)
    return header + bytes(range(256)) * ((size - len(header)) // 256 + 1)


def upload(client, data, **params):
    return client.post(
        "/firmware",
        content=data,
        params=params,
        headers={"Content-Type": "application/octet-stream"},
    )


def test_an_operator_uploads_and_the_image_is_listed(client):
    data = image()
    response = upload(client, data, version="0.3.0", name="firmware.bin")
    assert response.status_code == 201
    body = response.json()
    assert body["id"] == hashlib.sha256(data).hexdigest()
    assert body["size"] == len(data)
    assert body["version"] == "0.3.0"
    assert [i["id"] for i in client.get("/firmware").json()] == [body["id"]]


def test_uploading_needs_the_operator(client):
    assert upload(signed_out(client), image()).status_code == 401


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not firmware at all" * 10_000,
        image(magic=0x7F),
        image(chip=5),
        image(segments=0),
        image(size=1000),
    ],
)
def test_what_is_not_an_esp32_image_is_refused(client, data):
    """A bad image would brick a board, so the shape is checked."""
    assert upload(client, data).status_code == 422
    assert client.get("/firmware").json() == []


def test_a_huge_upload_is_refused(client):
    assert upload(client, image(size=5 * 1024 * 1024)).status_code == 413


def signed_out(client):
    """A client over the same app with no session (the fixtures share one client)."""
    return TestClient(client.app)


def test_the_device_downloads_with_its_token_and_the_operator_with_a_session(client):
    anonymous = signed_out(client)
    data = image()
    image_id = upload(client, data).json()["id"]
    url = f"/firmware/{image_id}/download"

    by_device = anonymous.get(url, params={"token": TOKEN})
    assert by_device.status_code == 200 and by_device.content == data
    assert anonymous.get(url, headers={"Authorization": f"Bearer {TOKEN}"}).content == data
    assert client.get(url).content == data  # the operator's session

    assert anonymous.get(url).status_code == 401
    assert anonymous.get(url, params={"token": "wrong"}).status_code == 401


def test_nothing_else_can_be_fetched_by_naming_a_path(client):
    assert client.get("/firmware/../../etc/passwd/download").status_code in (404, 422)
    assert client.get(f"/firmware/{'0' * 64}/download").status_code == 404
    assert client.get("/firmware/not-a-hash/download").status_code == 422


def test_the_operator_can_delete(client):
    image_id = upload(client, image()).json()["id"]
    assert client.delete(f"/firmware/{image_id}").status_code == 204
    assert client.get("/firmware").json() == []
    assert client.delete(f"/firmware/{image_id}").status_code == 404


def test_installing_tells_the_device_what_to_download_and_how_to_check_it(client):
    data = image()
    uploaded = upload(client, data).json()
    with client.websocket_connect(DEVICE) as device:
        response = client.post("/devices/bench/firmware", json={"id": uploaded["id"]})
        assert response.status_code == 202
        command = device.receive_json()
    assert command["command"] == "firmware.update"
    assert command["args"] == {
        "id": uploaded["id"],
        "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
        "size": len(data),
    }


def test_installing_needs_a_known_image_a_connected_device_and_the_operator(client):
    anonymous = signed_out(client)
    image_id = upload(client, image()).json()["id"]
    assert client.post("/devices/nobody/firmware", json={"id": image_id}).status_code == 404
    with client.websocket_connect(DEVICE):
        assert client.post("/devices/bench/firmware", json={"id": "f" * 64}).status_code == 404
        assert anonymous.post("/devices/bench/firmware", json={"id": image_id}).status_code == 401


def test_the_store_checks_the_image_itself(tmp_path):
    store = FirmwareStore(tmp_path)
    with pytest.raises(FirmwareError):
        store.save(b"x" * 100_000)
    saved = store.save(image())
    assert store.get(saved.id) == saved
    assert store.path(saved.id).read_bytes() == image()
    assert store.get("../x") is None and store.path("../x") is None
