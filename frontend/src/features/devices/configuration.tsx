"use client";

import { Save } from "@carbon/icons-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import type { DeviceSnapshot, OximeterSettings } from "./types";
import type { Control } from "./use-control";

/** Settings as typed in the form: strings until they are sent. */
interface Draft {
  red_led: string;
  ir_led: string;
  red_pd: string;
  ir_pd: string;
  gain: string[];
  spo2_a: string;
  spo2_b: string;
}

const toDraft = (s: OximeterSettings): Draft => ({
  red_led: String(s.red_led),
  ir_led: String(s.ir_led),
  red_pd: String(s.red_pd),
  ir_pd: String(s.ir_pd),
  gain: s.gain.map(String),
  spo2_a: String(s.spo2_a),
  spo2_b: String(s.spo2_b),
});

const BOARDS = [1, 2, 3, 4];

export function Configuration({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices.configuration");
  const config = snapshot.config;
  if (!config) return <p className="text-ink-muted">{t("waiting")}</p>;
  // Reset when the device reports other settings (saved from here, or from another page).
  return (
    <Form key={JSON.stringify(config)} config={config} control={control} />
  );
}

function Form({
  config,
  control,
}: {
  config: NonNullable<DeviceSnapshot["config"]>;
  control: Control;
}) {
  const t = useTranslations("devices.configuration");
  const [draft, setDraft] = useState(() => toDraft(config));
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));

  const saved = JSON.stringify(toDraft(config));
  const dirty = JSON.stringify(draft) !== saved;
  const defaults = JSON.stringify(toDraft(config.defaults)) === saved;

  const gains = draft.gain.map(Number);
  const a = Number(draft.spo2_a);
  const b = Number(draft.spo2_b);
  const problem =
    draft.red_led === draft.ir_led
      ? t("sameLed")
      : gains.some((g) => !(g >= 1 && g <= 1000))
        ? t("badGain")
        : !(a >= 50 && a <= 150) || !(b >= 1 && b <= 100)
          ? t("badSpo2")
          : undefined;
  const disabled = !control.enabled || control.pending;

  const board = (
    key: "red_led" | "ir_led" | "red_pd" | "ir_pd",
    label: string,
    hint: string,
  ) => (
    <Field label={label} hint={hint}>
      <Select value={draft[key]} onChange={(e) => set(key, e.target.value)}>
        {BOARDS.map((n) => (
          <option key={n} value={n}>
            {t("board", { board: n })}
          </option>
        ))}
      </Select>
    </Field>
  );

  return (
    <form
      className="flex max-w-3xl flex-col gap-8"
      onSubmit={(e) => {
        e.preventDefault();
        if (problem || !dirty) return;
        control.send("oximeter.set_config", {
          red_led: Number(draft.red_led),
          ir_led: Number(draft.ir_led),
          red_pd: Number(draft.red_pd),
          ir_pd: Number(draft.ir_pd),
          gain: gains,
          spo2_a: a,
          spo2_b: b,
        });
      }}
    >
      <p className="text-sm text-ink-muted">{t("intro")}</p>

      <fieldset className="flex flex-col gap-4">
        <legend className="mb-2 text-xl font-light">{t("boards")}</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          {board("red_led", t("redLed"), t("redLedHint"))}
          {board("ir_led", t("irLed"), t("irLedHint"))}
          {board("red_pd", t("redPd"), t("redPdHint"))}
          {board("ir_pd", t("irPd"), t("irPdHint"))}
        </div>
      </fieldset>

      <fieldset className="flex flex-col gap-4">
        <legend className="mb-2 text-xl font-light">{t("gains")}</legend>
        <p className="text-sm text-ink-muted">{t("gainsHint")}</p>
        <div className="grid gap-4 sm:grid-cols-4">
          {BOARDS.map((n, i) => (
            <Field key={n} label={t("board", { board: n })}>
              <TextInput
                type="number"
                min={1}
                max={1000}
                step="any"
                value={draft.gain[i]}
                onChange={(e) =>
                  set(
                    "gain",
                    draft.gain.map((g, j) => (j === i ? e.target.value : g)),
                  )
                }
              />
            </Field>
          ))}
        </div>
      </fieldset>

      <fieldset className="flex flex-col gap-4">
        <legend className="mb-2 text-xl font-light">{t("spo2")}</legend>
        <p className="text-sm text-ink-muted">{t("spo2Hint")}</p>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="A">
            <TextInput
              type="number"
              min={50}
              max={150}
              step="any"
              value={draft.spo2_a}
              onChange={(e) => set("spo2_a", e.target.value)}
            />
          </Field>
          <Field label="B">
            <TextInput
              type="number"
              min={1}
              max={100}
              step="any"
              value={draft.spo2_b}
              onChange={(e) => set("spo2_b", e.target.value)}
            />
          </Field>
        </div>
      </fieldset>

      <div className="flex flex-wrap items-center gap-px">
        <Button
          type="submit"
          icon={Save}
          disabled={disabled || !dirty || problem !== undefined}
        >
          {t("save")}
        </Button>
        <Button
          variant="secondary"
          disabled={!dirty}
          onClick={() => setDraft(toDraft(config))}
        >
          {t("revert")}
        </Button>
        <Button
          variant="tertiary"
          disabled={disabled || defaults}
          onClick={() => control.send("oximeter.reset_config")}
        >
          {t("defaults")}
        </Button>
      </div>
      {problem && dirty && (
        <p role="alert" className="text-sm text-tag-red-ink">
          {problem}
        </p>
      )}
      <p className="text-sm text-ink-muted">{t("saveHint")}</p>
      {!control.enabled && (
        <p className="text-sm text-ink-muted">{t("needsOperator")}</p>
      )}
      {control.error && (
        <p role="alert" className="text-sm text-tag-red-ink">
          {control.error}
        </p>
      )}
    </form>
  );
}
