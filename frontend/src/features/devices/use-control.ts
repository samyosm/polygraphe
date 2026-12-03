"use client";

import { useCallback, useState, useTransition } from "react";
import { sendCommand } from "./actions";

/**
 * Sends commands to a device. `enabled` is false for visitors who are not operators and for
 * devices that take no commands: the controls are then shown but inactive.
 */
export function useControl(deviceId: string, enabled: boolean) {
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState<string>();

  // Stable, so effects can use it (e.g. a keep-alive) without restarting on every render.
  const send = useCallback(
    (command: string, args: Record<string, unknown> = {}) => {
      if (!enabled) return;
      startTransition(async () => {
        const result = await sendCommand(deviceId, command, args);
        setError("error" in result ? result.error : undefined);
      });
    },
    [deviceId, enabled],
  );

  return { send, pending, error, enabled };
}

export type Control = ReturnType<typeof useControl>;
