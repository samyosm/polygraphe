"""Firmware images for over-the-air updates.

The operator uploads the image PlatformIO built (``firmware.bin``); a device downloads it when
told to install it. Images are kept by the SHA-256 of their content, with a little metadata
beside them. Only the shape of an ESP32 application image is checked here: whoever may upload
(the operator) decides what runs on the devices.
"""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
"""An OTA slot holds under 2 MB, but a merged image (bootloader and all) is larger."""
MIN_BYTES = 64 * 1024
ESP_IMAGE_MAGIC = 0xE9
ESP32_CHIP_ID = 0x0000


class FirmwareError(ValueError):
    """The upload is not an ESP32 application image."""


@dataclass(frozen=True, slots=True)
class FirmwareImage:
    id: str
    """SHA-256 of the image, in hexadecimal."""
    md5: str
    """What the device checks the download against (the ESP32 updater verifies MD5)."""
    size: int
    version: str
    name: str
    uploaded_at: str


def _check_image(data: bytes) -> None:
    if len(data) < MIN_BYTES:
        raise FirmwareError("too small to be a firmware image")
    if len(data) > MAX_BYTES:
        raise FirmwareError("too large")
    if data[0] != ESP_IMAGE_MAGIC:
        raise FirmwareError("not an ESP32 application image (wrong magic byte)")
    if not 1 <= data[1] <= 16:
        raise FirmwareError("not an ESP32 application image (bad segment count)")
    if int.from_bytes(data[12:14], "little") != ESP32_CHIP_ID:
        raise FirmwareError("built for another chip than the ESP32")


class FirmwareStore:
    def __init__(self, directory: str | Path) -> None:
        self._dir = Path(directory)

    def save(self, data: bytes, version: str = "", name: str = "") -> FirmwareImage:
        _check_image(data)
        sha = hashlib.sha256(data).hexdigest()
        image = FirmwareImage(
            id=sha,
            md5=hashlib.md5(data, usedforsecurity=False).hexdigest(),
            size=len(data),
            version=version.strip()[:64],
            name=name.strip()[:128],
            uploaded_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        self._dir.mkdir(parents=True, exist_ok=True)
        (self._dir / f"{sha}.bin").write_bytes(data)
        (self._dir / f"{sha}.json").write_text(json.dumps(asdict(image)))
        return image

    def list(self) -> list[FirmwareImage]:
        if not self._dir.is_dir():
            return []
        images = []
        for meta in self._dir.glob("*.json"):
            try:
                images.append(FirmwareImage(**json.loads(meta.read_text())))
            except (OSError, ValueError, TypeError):
                continue
        return sorted(images, key=lambda i: i.uploaded_at, reverse=True)

    def get(self, image_id: str) -> FirmwareImage | None:
        if not _is_id(image_id):
            return None
        try:
            return FirmwareImage(**json.loads((self._dir / f"{image_id}.json").read_text()))
        except (OSError, ValueError, TypeError):
            return None

    def path(self, image_id: str) -> Path | None:
        path = self._dir / f"{image_id}.bin"
        return path if _is_id(image_id) and path.is_file() else None

    def delete(self, image_id: str) -> bool:
        if not _is_id(image_id):
            return False
        removed = False
        for suffix in ("bin", "json"):
            path = self._dir / f"{image_id}.{suffix}"
            if path.is_file():
                path.unlink()
                removed = True
        return removed


def _is_id(value: str) -> bool:
    """A SHA-256 in hexadecimal: also what keeps a request from naming other files."""
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)
