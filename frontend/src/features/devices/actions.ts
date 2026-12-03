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
