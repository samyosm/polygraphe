"use client";

import {
  CheckmarkFilled,
  ErrorFilled,
  InformationFilled,
  Play,
  Stop,
  WarningAltFilled,
} from "@carbon/icons-react";
import { useFormatter, useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { ProgressBar, useActivityText } from "./activity-card";
import {
  type Check,
  type CheckStatus,
  type DeviceSnapshot,
  type DiagRun,
  type Matrix,
  type OximeterConfig,
  RESPONSE,
} from "./types";
import type { Control } from "./use-control";

const TESTS = ["converters", "dark", "leds", "ac", "light"] as const;
type Test = (typeof TESTS)[number];

const STATUS_STYLE: Record<CheckStatus, string> = {
  ok: "text-tag-green-ink",
  warn: "text-warning-ink",
  fail: "text-tag-red-ink",
  info: "text-ink-muted",
};

const STATUS_ICON = {
  ok: CheckmarkFilled,
  warn: WarningAltFilled,
  fail: ErrorFilled,
  info: InformationFilled,
};

export function Diagnosis({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices.diagnosis");
  const running = snapshot.state?.mode === "diagnosing";
  const disabled = !control.enabled || control.pending || running;
  const diag = snapshot.diag;

  return (
    <div className="flex flex-col gap-8">
      <section className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-4">
          <Button
            icon={Play}
            disabled={disabled}
            onClick={() =>
              control.send("oximeter.diagnose", { tests: ["all"] })
            }
          >
            {t("runAll")}
          </Button>
          <p className="max-w-2xl text-sm text-ink-muted">{t("runAllHint")}</p>
        </div>

        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {TESTS.map((test) => (
            <li key={test} className="flex flex-col gap-3 bg-layer p-4">
              <h3 className="text-base">{t(`tests.${test}.name`)}</h3>
              <p className="flex-1 text-sm text-ink-muted">
                {t(`tests.${test}.description`)}
              </p>
              <Button
                variant="tertiary"
                className="w-fit"
                disabled={disabled}
                onClick={() =>
                  control.send("oximeter.diagnose", { tests: [test] })
                }
              >
                {t("run")}
              </Button>
            </li>
          ))}
        </ul>
        {!control.enabled && (
          <p className="text-sm text-ink-muted">{t("needsOperator")}</p>
        )}
        {control.error && (
          <p role="alert" className="text-sm text-tag-red-ink">
            {control.error}
          </p>
        )}
      </section>

      {running && <Running snapshot={snapshot} control={control} />}
      {diag ? (
        <Results diag={diag} config={snapshot.config} />
      ) : (
        !running && <p className="text-ink-muted">{t("none")}</p>
      )}
    </div>
  );
}

function Running({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices.diagnosis");
  const activity = useActivityText(snapshot.state);
  const shining = snapshot.state?.diag?.test === "light";
  return (
    <section
      className={cn(
        "flex flex-col gap-3 p-4",
        shining ? "bg-warning-bg" : "bg-layer",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <p className="text-xl font-light">{activity?.text}</p>
        <Button
          variant="danger"
          icon={Stop}
          disabled={!control.enabled || control.pending}
          onClick={() => control.send("oximeter.stop")}
        >
          {t("stop")}
        </Button>
      </div>
      {activity?.progress !== undefined && (
        <ProgressBar value={activity.progress} />
      )}
      {shining && <p className="text-sm">{t("shineHint")}</p>}
    </section>
  );
}

function Results({
  diag,
  config,
}: {
  diag: DiagRun;
  config: OximeterConfig | undefined;
}) {
  const t = useTranslations("devices.diagnosis");
  const summary = diag.summary;
  const byTest = new Map<string, Check[]>();
  for (const check of diag.checks) {
    byTest.set(check.test, [...(byTest.get(check.test) ?? []), check]);
  }

  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-wrap items-baseline gap-x-6 gap-y-1 border-b border-line pb-2">
        <h2 className="text-2xl font-light">{t("results")}</h2>
        <p className="text-sm text-ink-muted">
          {diag.state === "running"
            ? t("running")
            : diag.state === "aborted"
              ? t("stopped")
              : summary
                ? t("summary", { fail: summary.fail, warn: summary.warn })
                : ""}
        </p>
      </header>
      <p className="text-xs text-ink-muted">{t("englishNote")}</p>

      {diag.matrix && <MatrixTable matrix={diag.matrix} config={config} />}

      {[...byTest.entries()].map(([test, checks]) => (
        <section key={test} className="flex flex-col gap-1">
          <h3 className="text-base">{t(`tests.${test as Test}.name`)}</h3>
          <ul className="flex flex-col">
            {checks.map((check) => (
              <CheckRow key={`${check.title}|${check.detail}`} check={check} />
            ))}
          </ul>
        </section>
      ))}
    </section>
  );
}

function CheckRow({ check }: { check: Check }) {
  const t = useTranslations("devices.diagnosis");
  const Icon = STATUS_ICON[check.status];
  return (
    <li className="flex gap-3 border-b border-line py-3">
      <span className={cn("mt-0.5", STATUS_STYLE[check.status])}>
        <Icon size={20} aria-label={t(`status.${check.status}`)} />
      </span>
      <div className="flex flex-col gap-0.5">
        <p>{check.title}</p>
        <p className="text-sm text-ink-muted">{check.detail}</p>
      </div>
    </li>
  );
}

/** Which photodiode (columns) reacted to which LED (rows), and by how much. */
function MatrixTable({
  matrix,
  config,
}: {
  matrix: Matrix;
  config: OximeterConfig | undefined;
}) {
  const t = useTranslations("devices.diagnosis.matrix");
  const tl = useTranslations("devices.led");
  const format = useFormatter();
  const ledRole = (b: number) =>
    b === config?.red_led ? tl("red") : b === config?.ir_led ? tl("ir") : "";
  const pdRole = (b: number) =>
    b === config?.red_pd ? tl("red") : b === config?.ir_pd ? tl("ir") : "";

  const cell = (response: number) =>
    response === RESPONSE.sees || response === RESPONSE.saturated
      ? "bg-tag-green-bg text-tag-green-ink"
      : response === RESPONSE.backwards
        ? "bg-tag-red-bg text-tag-red-ink"
        : response === RESPONSE.step || response === RESPONSE.unclear
          ? "bg-warning-bg text-warning-ink"
          : "bg-layer text-ink-muted";
  const label = (response: number) =>
    response === RESPONSE.sees
      ? t("sees")
      : response === RESPONSE.saturated
        ? t("saturated")
        : response === RESPONSE.backwards
          ? t("backwards")
          : response === RESPONSE.step
            ? t("step")
            : response === RESPONSE.unclear
              ? t("unclear")
              : t("none");

  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-base">{t("title")}</h3>
      <p className="text-sm text-ink-muted">{t("explain")}</p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-xl border-separate border-spacing-px text-sm">
          <thead>
            <tr>
              <th className="p-2 text-left text-xs font-normal text-ink-muted">
                {t("corner")}
              </th>
              {[1, 2, 3, 4].map((pd) => (
                <th key={pd} className="bg-layer p-2 text-left font-normal">
                  {t("photodiode", { board: pd })}
                  <span className="block text-xs text-ink-muted">
                    {pdRole(pd) && t("roleOfPd", { role: pdRole(pd) })}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {[1, 2, 3, 4].map((led) => (
              <tr key={led}>
                <th className="bg-layer p-2 text-left font-normal">
                  {t("led", { board: led })}
                  <span className="block text-xs text-ink-muted">
                    {ledRole(led) && t("roleOfLed", { role: ledRole(led) })}
                  </span>
                </th>
                {[1, 2, 3, 4].map((pd) => {
                  const present = matrix.present[pd - 1];
                  const response = matrix.response[led - 1][pd - 1];
                  return (
                    <td
                      key={pd}
                      className={cn(
                        "p-2",
                        present ? cell(response) : "bg-layer text-ink-disabled",
                      )}
                    >
                      {present ? (
                        <>
                          <span className="block">{label(response)}</span>
                          <span className="block text-xs tabular-nums">
                            {format.number(matrix.delta[led - 1][pd - 1], {
                              signDisplay: "always",
                              maximumFractionDigits: 3,
                            })}{" "}
                            V
                          </span>
                        </>
                      ) : (
                        t("absent")
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-ink-muted">
        {t("measuredAt", { ma: matrix.currents_ma.at(-1) ?? 0 })}
      </p>
    </section>
  );
}
