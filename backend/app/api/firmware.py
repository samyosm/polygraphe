import logging
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from fastapi.responses import FileResponse

from app.api.deps import DeviceOrOperatorDep, OperatorDep, ServicesDep
from app.api.devices import DeviceId
from app.api.schemas import CommandOut, FirmwareOut, InstallFirmware
from app.control import DeviceNotConnectedError
from app.firmware import FirmwareError
from app.firmware.store import MAX_BYTES

logger = logging.getLogger(__name__)

router = APIRouter(tags=["firmware"])

ImageId = Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")]


@router.get("/firmware")
async def list_firmware(services: ServicesDep) -> list[FirmwareOut]:
    """The uploaded images, newest first."""
    return [FirmwareOut.from_domain(i) for i in services.firmware.list()]


@router.post("/firmware", status_code=status.HTTP_201_CREATED, dependencies=[OperatorDep])
async def upload_firmware(
    request: Request,
    services: ServicesDep,
    version: Annotated[str, Query(max_length=64)] = "",
    name: Annotated[str, Query(max_length=128)] = "",
) -> FirmwareOut:
    """Upload an ESP32 application image: the raw bytes of PlatformIO's ``firmware.bin`` as the
    request body (not a form)."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="Too large")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="Too large")
    try:
        image = services.firmware.save(bytes(data), version, name)
    except FirmwareError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    logger.info("Firmware %s (%d bytes) uploaded", image.id[:12], image.size)
    return FirmwareOut.from_domain(image)


@router.get("/firmware/{image_id}/download", dependencies=[DeviceOrOperatorDep])
async def download_firmware(image_id: ImageId, services: ServicesDep) -> FileResponse:
    """The image itself: what a device installs, or an operator saves to flash by cable."""
    path = services.firmware.path(image_id)
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown firmware")
    return FileResponse(path, media_type="application/octet-stream", filename="firmware.bin")


@router.delete(
    "/firmware/{image_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[OperatorDep]
)
async def delete_firmware(image_id: ImageId, services: ServicesDep) -> None:
    if not services.firmware.delete(image_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown firmware")


@router.post(
    "/devices/{device_id}/firmware",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[OperatorDep],
)
async def install_firmware(
    device_id: DeviceId, body: InstallFirmware, services: ServicesDep
) -> CommandOut:
    """Tell a connected device to download an uploaded image and install it. It reports its
    progress (``firmware.update`` events), then restarts into the new firmware."""
    image = services.firmware.get(body.id)
    if image is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown firmware")
    try:
        command_id = await services.hub.send_command(
            device_id,
            "firmware.update",
            {"id": image.id, "md5": image.md5, "size": image.size},
        )
    except DeviceNotConnectedError:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="This device is not connected or takes no commands"
        ) from None
    return CommandOut(id=command_id)
