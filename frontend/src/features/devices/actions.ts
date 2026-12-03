"use server";

import { getTranslations } from "next-intl/server";
import { operatorApi } from "@/lib/api/operator";

export type CommandResult = { id: string } | { error: string };

/**
 * Asks a device to do something. Needs operator mode. The device acknowledges with an `ack`
 * event, then reports what it does through its events: nothing is waited for here.
 */
export async function sendCommand(
  deviceId: string,
  command: string,
  args: Record<string, unknown> = {},
): Promise<CommandResult> {
  const { data, response } = await (await operatorApi()).POST(
    "/devices/{device_id}/commands",
    { params: { path: { device_id: deviceId } }, body: { command, args } },
  );
  if (data) return { id: data.id };

  const t = await getTranslations("errors");
  const keys: Record<number, "unauthorized" | "deviceAbsent" | "invalid"> = {
    401: "unauthorized",
    404: "deviceAbsent",
    422: "invalid",
  };
  return { error: t(keys[response.status] ?? "unexpected") };
}

/** Tells a connected device to download an uploaded firmware image and install it. */
export async function installFirmware(
  deviceId: string,
  imageId: string,
): Promise<CommandResult> {
  const { data, response } = await (await operatorApi()).POST(
    "/devices/{device_id}/firmware",
    { params: { path: { device_id: deviceId } }, body: { id: imageId } },
  );
  if (data) return { id: data.id };
  return failure(response);
}

export async function deleteFirmware(
  imageId: string,
): Promise<CommandResult | undefined> {
  const { response } = await (await operatorApi()).DELETE(
    "/firmware/{image_id}",
    {
      params: { path: { image_id: imageId } },
    },
  );
  return response.ok ? undefined : failure(response);
}

async function failure(response: Response): Promise<{ error: string }> {
  const t = await getTranslations("errors");
  const keys: Record<number, "unauthorized" | "deviceAbsent" | "invalid"> = {
    401: "unauthorized",
    404: "deviceAbsent",
    422: "invalid",
  };
  return { error: t(keys[response.status] ?? "unexpected") };
}
