"use client";

import { useFormatter, useTranslations } from "next-intl";
import { describeActivity } from "./activity";
import type { OximeterState } from "./types";
import { useNow } from "./use-now";

/** No state for this long (ms) and the device has probably stopped answering. */
const STALE_MS = 5000;

/** Translated sentence for the oximeter's current activity. Shared with the trial page. */
export function useActivityText(state: OximeterState | undefined) {
  const t = useTranslations("devices");
  const format = useFormatter();
  if (!state) return undefined;
  const activity = describeActivity(state);
  const { led, next, board, ma, samples, target, test, step, steps } =
    activity.values;
  const name = (id?: string) =>
    id ? t(`led.${id === "red" ? "red" : "ir"}`) : "";
  const testName = test ? t(`diagnosis.tests.${test as "dark"}.name`) : "";
  const capitalised = (id?: string) =>
    name(id).replace(/^./, (c) => c.toUpperCase());
  return {
    progress: activity.progress,
    text: t(`activity.${activity.key}`, {
      led: name(led),
      Led: capitalised(led),
      next: name(next),
      board: board ?? 0,
      ma: format.number(ma ?? 0, { maximumFractionDigits: 1 }),
      samples: samples ?? 0,
      target: target ?? 0,
      test: testName,
      step: step ?? 0,
      steps: steps ?? 0,
    }),
  };
}

export function ProgressBar({ value }: { value: number }) {
  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(value * 100)}
      className="h-1 w-full bg-line"
    >
      <div
        className="h-full bg-interactive transition-[width] duration-500"
        style={{ width: `${Math.round(value * 100)}%` }}
      />
    </div>
  );
}

/** "Right now it is…": what the oximeter does, which LED is on, how long it takes. */
export function ActivityCard({
  state,
  stateAt,
}: {
  state: OximeterState | undefined;
  stateAt?: number;
}) {
  const t = useTranslations("devices");
  const format = useFormatter();
  const now = useNow();
  const activity = useActivityText(state);
  if (!state || !activity) {
    return (
      <section className="bg-layer p-4 text-ink-muted">
        {t("activity.waiting")}
      </section>
    );
  }
  const quiet = stateAt && now ? now - stateAt : 0;
  const stale = quiet > STALE_MS;

  return (
    <section className="flex flex-col gap-3 bg-layer p-4">
      <p className="text-xs tracking-[0.32px] text-ink-muted">
        {t("activity.title")}
      </p>
      <p className="text-2xl font-light">{activity.text}</p>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
        <Fact
          label={t("activity.led")}
          value={
            state.led
              ? t("activity.ledOn", {
                  board: state.led,
                  ma: format.number(state.ma, { maximumFractionDigits: 1 }),
                })
              : t("activity.ledOff")
          }
        />
        <Fact
          label={t("activity.irCurrent")}
          value={`${format.number(state.ir_ma, { maximumFractionDigits: 1 })} mA`}
        />
        <Fact
          label={t("activity.redCurrent")}
          value={`${format.number(state.red_ma, { maximumFractionDigits: 1 })} mA`}
        />
        <Fact
          label={t("activity.converters")}
          value={
            state.converters.a && state.converters.b
              ? t("activity.convertersOk")
              : t("activity.convertersMissing", {
                  missing: [
                    !state.converters.a && "A",
                    !state.converters.b && "B",
                  ]
                    .filter(Boolean)
                    .join(" + "),
                })
          }
        />
      </dl>
      {stale && (
        <p className="text-sm text-tag-red-ink">
          {t("activity.stale", { seconds: Math.round(quiet / 1000) })}
        </p>
      )}
    </section>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col">
      <dt className="text-xs text-ink-muted">{label}</dt>
      <dd className="tabular-nums">{value}</dd>
    </div>
  );
}
