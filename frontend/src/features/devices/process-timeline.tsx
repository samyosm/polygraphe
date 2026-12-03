"use client";

import { CheckmarkFilled, CircleDash, InProgress } from "@carbon/icons-react";
import { useFormatter, useTranslations } from "next-intl";
import { cn } from "@/components/ui/cn";
import { ProgressBar } from "./activity-card";
import { buildTimeline, type Timeline, type TimelineRow } from "./timeline";
import type { DeviceSnapshot } from "./types";
import { useNow } from "./use-now";

/** The timeline of what the oximeter does, rebuilt a few times a second so it moves. */
export function useTimeline(snapshot: DeviceSnapshot): Timeline | undefined {
  const now = useNow(250);
  return buildTimeline(snapshot, now);
}

const seconds = (ms: number) => ms / 1000;

function useRowLabel() {
  const t = useTranslations("devices");
  return (id: string) =>
    id in DIAGNOSIS
      ? t(`diagnosis.tests.${id as "dark"}.name`)
      : t(`timeline.rows.${id as "dark_ir"}`);
}
const DIAGNOSIS = { converters: 1, dark: 1, leds: 1, ac: 1, light: 1 };

/** The full process, step by step: what is done and how long it took, what is happening and
 * how far along, what comes next and how long it usually takes. */
export function ProcessTimeline({ snapshot }: { snapshot: DeviceSnapshot }) {
  const t = useTranslations("devices.timeline");
  const format = useFormatter();
  const timeline = useTimeline(snapshot);
  const label = useRowLabel();
  if (!timeline) return null;

  const one = (ms: number) =>
    format.number(seconds(ms), { maximumFractionDigits: 1 });

  const timeText = (row: TimelineRow) =>
    row.id === "result"
      ? ""
      : row.status === "done"
        ? t("took", { s: one(row.durationMs) })
        : row.status === "current"
          ? t("elapsed", {
              s: one(
                Math.min(
                  row.elapsedMs ?? 0,
                  row.targetMs ?? Number.POSITIVE_INFINITY,
                ),
              ),
              of: one(row.targetMs ?? 0),
            })
          : t("usually", { s: one(row.durationMs) });

  return (
    <section className="flex flex-col gap-3">
      <header className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
        <h3 className="text-xl font-light">{t(`title.${timeline.kind}`)}</h3>
        <p className="text-sm text-ink-muted">
          {timeline.kind === "cycle" && timeline.nextResultMs !== undefined
            ? t("nextResult", {
                s: format.number(Math.ceil(seconds(timeline.nextResultMs)), {
                  maximumFractionDigits: 0,
                }),
              })
            : t("total", {
                s: format.number(Math.round(seconds(timeline.totalMs))),
              })}
        </p>
      </header>
      <ol className="flex flex-col">
        {timeline.rows.map((row) => (
          <Row
            key={row.id}
            row={row}
            label={label(row.id)}
            time={timeText(row)}
          />
        ))}
      </ol>
      {timeline.kind === "cycle" && (
        <p className="text-xs text-ink-muted">
          {t("cycleNote", {
            s: format.number(Math.round(seconds(timeline.totalMs))),
          })}
        </p>
      )}
    </section>
  );
}

function Row({
  row,
  label,
  time,
}: {
  row: TimelineRow;
  label: string;
  time: string;
}) {
  const Icon =
    row.status === "done"
      ? CheckmarkFilled
      : row.status === "current"
        ? InProgress
        : CircleDash;
  const isResult = row.id === "result";
  return (
    <li
      aria-current={row.status === "current" ? "step" : undefined}
      className={cn(
        "flex flex-col gap-2 border-b border-line py-2.5",
        row.status === "pending" && "text-ink-muted",
        isResult && "border-dashed",
      )}
    >
      <div className="flex items-center gap-3">
        <span
          className={cn(
            row.status === "done" && "text-tag-green-ink",
            row.status === "current" && "text-interactive",
          )}
        >
          <Icon size={18} aria-hidden />
        </span>
        <span
          className={cn(
            "flex-1",
            row.status === "current" && "font-medium",
            isResult && "italic",
          )}
        >
          {label}
        </span>
        <span className="text-sm tabular-nums text-ink-muted">{time}</span>
      </div>
      {row.status === "current" && row.targetMs ? (
        <div className="pl-9">
          <ProgressBar
            value={Math.min(1, (row.elapsedMs ?? 0) / row.targetMs)}
          />
        </div>
      ) : null}
    </li>
  );
}

/** The same process as one bar, for small spaces: each step as wide as it lasts. */
export function TimelineBar({ snapshot }: { snapshot: DeviceSnapshot }) {
  const timeline = useTimeline(snapshot);
  const label = useRowLabel();
  if (!timeline) return null;
  const steps = timeline.rows.filter((row) => row.durationMs > 0);
  return (
    <ol className="flex h-2 w-full gap-px" aria-hidden>
      {steps.map((row) => {
        const fill =
          row.status === "done"
            ? 1
            : row.status === "current" && row.targetMs
              ? Math.min(1, (row.elapsedMs ?? 0) / row.targetMs)
              : 0;
        return (
          <li
            key={row.id}
            title={label(row.id)}
            className="relative bg-line"
            style={{ flexGrow: row.durationMs, flexBasis: 0 }}
          >
            <span
              className="absolute inset-y-0 left-0 bg-interactive"
              style={{ width: `${Math.round(fill * 100)}%` }}
            />
          </li>
        );
      })}
    </ol>
  );
}
