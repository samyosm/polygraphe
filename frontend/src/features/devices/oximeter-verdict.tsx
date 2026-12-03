"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Tag, type TagColor } from "@/components/ui/tag";

const STATUSES = [
  "ok",
  "warming_up",
  "motion",
  "room_light",
  "saturated",
  "no_finger",
  "fault",
] as const;
type Status = (typeof STATUSES)[number] | "unknown";

const COLORS: Partial<Record<Status, TagColor>> = {
  ok: "green",
  warming_up: "blue",
  fault: "red",
};

export function toStatus(value: unknown): Status {
  return STATUSES.find((s) => s === value) ?? "unknown";
}

/** What the oximeter says about the finger: its status, what to do, and the values if valid. */
export function OximeterVerdict({
  status,
  reason,
  hr,
  spo2,
}: {
  status: unknown;
  reason?: string;
  hr?: number;
  spo2?: number;
}) {
  const t = useTranslations("measurements.oximeter");
  const format = useFormatter();
  const known = toStatus(status);
  // Values are only meaningful once the finger is there and the signal is clean.
  const reliable = known === "ok" || known === "warming_up";
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <Tag color={COLORS[known] ?? "gray"} pulse={known === "warming_up"}>
        {t(`status.${known}`)}
      </Tag>
      <span className="text-sm text-ink-muted">
        {known === "unknown" ? reason : t(`hint.${known}`)}
      </span>
      {reliable && (hr !== undefined || spo2 !== undefined) && (
        <span className="text-sm tabular-nums">
          {hr !== undefined &&
            `${format.number(hr, { maximumFractionDigits: 0 })} bpm`}
          {hr !== undefined && spo2 !== undefined && " · "}
          {spo2 !== undefined &&
            `${format.number(spo2, { maximumFractionDigits: 0 })} %`}
        </span>
      )}
    </div>
  );
}
