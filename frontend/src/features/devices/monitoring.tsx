"use client";

import { Play, Restart, Stop } from "@carbon/icons-react";
import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { TimeSeriesChart } from "@/features/measurements/time-series-chart";
import { AcquisitionCard } from "./acquisition";
import { ActivityCard } from "./activity-card";
import { ProcessTimeline } from "./process-timeline";
import type { DeviceStore } from "./store";
import type { DeviceSnapshot } from "./types";
import type { Control } from "./use-control";

const WAVEFORM_SECONDS = 20;

/** The light and pulse waveforms, to follow the finger and the signal in real time. */
export function LiveWaveforms({ store }: { store: DeviceStore }) {
  const t = useTranslations("devices");
  const fields = useMemo(
    () => [
      { key: "red", label: t("monitoring.redPd") },
      { key: "ir", label: t("monitoring.irPd") },
    ],
    [t],
  );
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Waveform
        title={t("monitoring.light")}
        hint={t("monitoring.lightHint")}
        series={store.samples.dc}
        fields={fields}
      />
      <Waveform
        title={t("monitoring.pulse")}
        hint={t("monitoring.pulseHint")}
        series={store.samples.pulse}
        fields={fields}
      />
    </div>
  );
}

export function Monitoring({
  store,
  snapshot,
  control,
}: {
  store: DeviceStore;
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices");
  const fields = useMemo(
    () => [
      { key: "red", label: t("monitoring.redPd") },
      { key: "ir", label: t("monitoring.irPd") },
    ],
    [t],
  );

  return (
    <div className="flex flex-col gap-6">
      <AcquisitionCard snapshot={snapshot} control={control} />
      <ActivityCard state={snapshot.state} stateAt={snapshot.stateAt} />
      <ProcessTimeline snapshot={snapshot} />
      <Controls snapshot={snapshot} control={control} />

      <section className="flex flex-col gap-4">
        <h3 className="text-xl font-light">{t("monitoring.waveforms")}</h3>
        <div className="grid gap-4 lg:grid-cols-2">
          <Waveform
            title={t("monitoring.light")}
            hint={t("monitoring.lightHint")}
            series={store.samples.dc}
            fields={fields}
          />
          <Waveform
            title={t("monitoring.pulse")}
            hint={t("monitoring.pulseHint")}
            series={store.samples.pulse}
            fields={fields}
          />
        </div>
      </section>
    </div>
  );
}

export function Waveform({
  title,
  hint,
  series,
  fields,
}: {
  title: string;
  hint: string;
  series: DeviceStore["samples"]["dc"];
  fields: { key: string; label: string }[];
}) {
  return (
    <section className="flex flex-col gap-3 bg-layer p-4">
      <header className="flex flex-col gap-1">
        <h4>{title}</h4>
        <ul className="flex gap-3 text-xs text-ink-muted">
          {fields.map((field, i) => (
            <li key={field.key} className="flex items-center gap-1.5">
              <span
                className="size-2"
                style={{ backgroundColor: `var(--color-chart-${(i % 6) + 1})` }}
              />
              {field.label}
            </li>
          ))}
        </ul>
        <p className="text-xs text-ink-muted">{hint}</p>
      </header>
      <TimeSeriesChart
        series={series}
        fields={fields}
        live
        windowSeconds={WAVEFORM_SECONDS}
      />
    </section>
  );
}

function Controls({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices");
  const [board, setBoard] = useState("1");
  const [ma, setMa] = useState("5");
  const config = snapshot.config;
  const role = (b: number) =>
    b === config?.red_led
      ? ` (${t("led.red")})`
      : b === config?.ir_led
        ? ` (${t("led.ir")})`
        : "";
  const disabled = !control.enabled || control.pending;

  return (
    <section className="flex flex-col gap-4 border border-line p-4">
      <h3 className="text-xl font-light">{t("controls.title")}</h3>
      <div className="flex flex-wrap gap-px">
        <Button
          icon={Restart}
          disabled={disabled}
          onClick={() => control.send("oximeter.calibrate")}
        >
          {t("controls.calibrate")}
        </Button>
        <Button
          variant="secondary"
          icon={Play}
          disabled={disabled}
          onClick={() => control.send("oximeter.run")}
        >
          {t("controls.run")}
        </Button>
        <Button
          variant="danger"
          icon={Stop}
          disabled={disabled}
          onClick={() => control.send("oximeter.stop")}
        >
          {t("controls.stop")}
        </Button>
      </div>
      <p className="text-sm text-ink-muted">{t("controls.hint")}</p>

      <div className="flex flex-wrap items-end gap-px">
        <Field label={t("controls.holdBoard")} className="w-56">
          <Select value={board} onChange={(e) => setBoard(e.target.value)}>
            {[1, 2, 3, 4].map((b) => (
              <option key={b} value={b}>
                {t("controls.board", { board: b })}
                {role(b)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t("controls.holdCurrent")} className="w-32">
          <TextInput
            type="number"
            min={1}
            max={37}
            step={0.5}
            value={ma}
            onChange={(e) => setMa(e.target.value)}
          />
        </Field>
        <Button
          variant="tertiary"
          disabled={disabled || !(Number(ma) >= 1 && Number(ma) <= 37)}
          onClick={() =>
            control.send("oximeter.hold", {
              board: Number(board),
              ma: Number(ma),
            })
          }
        >
          {t("controls.hold")}
        </Button>
      </div>
      <p className="text-sm text-ink-muted">{t("controls.holdHint")}</p>

      {!control.enabled && (
        <p className="text-sm text-ink-muted">{t("controls.needsOperator")}</p>
      )}
      {control.error && (
        <p role="alert" className="text-sm text-tag-red-ink">
          {control.error}
        </p>
      )}
    </section>
  );
}
