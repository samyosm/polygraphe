"use client";

import { useFormatter, useTranslations } from "next-intl";
import { useSyncExternalStore } from "react";
import { useActivityText } from "@/features/devices/activity-card";
import { LiveWaveforms } from "@/features/devices/monitoring";
import { OximeterVerdict } from "@/features/devices/oximeter-verdict";
import { TimelineBar } from "@/features/devices/process-timeline";
import { useDevice } from "@/features/devices/use-device";
import type { MeasurementStore } from "./store";

const KIND = "oximeter_status";

/**
 * The oximeter on a trial: its verdict on the finger (valid values, or what to do: insert a
 * finger, keep still, cover the sensor) and, while the trial is live, what it is doing now.
 * Live, from the device; for a finished trial, the last status that was stored.
 */
export function OximeterStatus({
  store,
  deviceId,
}: {
  store: MeasurementStore;
  /** The device being recorded: its live state is shown next to the verdict. */
  deviceId?: string;
}) {
  const t = useTranslations("measurements.oximeter");
  const format = useFormatter();
  const { store: deviceStore, snapshot } = useDevice(deviceId ?? null);
  const activity = useActivityText(snapshot.state);
  const stored = useSyncExternalStore(
    store.states.subscribe,
    () => store.states.get(KIND),
    () => undefined,
  );
  const live = snapshot.result;
  // Neither a verdict nor a live device: not an oximeter, nothing to show.
  if (!stored && !live && !activity && !deviceId) return null;

  const updatedAt = live ? live.at : stored ? stored.time * 1000 : undefined;
  const storedReason =
    typeof stored?.fields.reason === "string" ? stored.fields.reason : "";

  return (
    <section className="flex flex-col gap-3 bg-layer p-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h3>{t("title")}</h3>
        {live || stored ? (
          <OximeterVerdict
            status={live ? live.status : stored?.fields.status}
            reason={live ? live.reason : storedReason}
            hr={live?.hr_valid ? live.hr : undefined}
            spo2={live?.spo2_valid ? live.spo2 : undefined}
          />
        ) : (
          <span className="text-sm text-ink-muted">{t("noResultYet")}</span>
        )}
        {updatedAt !== undefined && (
          <span className="ml-auto text-xs text-ink-muted tabular-nums">
            {t("updated", {
              time: format.dateTime(new Date(updatedAt), {
                timeStyle: "medium",
              }),
            })}
          </span>
        )}
      </div>
      {activity && (
        <div className="flex flex-col gap-2">
          <p className="text-sm">
            <span className="text-ink-muted">{t("now")} </span>
            {activity.text}
          </p>
          <TimelineBar snapshot={snapshot} />
        </div>
      )}
      {deviceId && <LiveWaveforms store={deviceStore} />}
    </section>
  );
}
