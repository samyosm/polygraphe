"use client";

import { useState, useSyncExternalStore } from "react";
import { useReconnectingSocket } from "@/lib/use-reconnecting-socket";
import { DeviceStore } from "./store";
import type { LiveMessage } from "./types";

/**
 * Follows a device live: everything it reports, in a store. Reconnects by itself, and the
 * server starts each connection with the device's latest state.
 */
export function useDevice(deviceId: string | null) {
  const [store] = useState(() => new DeviceStore());
  const socket = useReconnectingSocket({
    path: deviceId ? `/devices/${encodeURIComponent(deviceId)}/live` : null,
    onMessage: (data) => store.handle(data as LiveMessage),
  });
  const snapshot = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  return { store, snapshot, socket };
}
