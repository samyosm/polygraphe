"use client";

import { Play, Stop } from "@carbon/icons-react";
import { useFormatter, useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Tag, type TagColor } from "@/components/ui/tag";
import { useActivityText } from "./activity-card";
import { OximeterVerdict } from "./oximeter-verdict";
import { TimelineBar } from "./process-timeline";
import type { AcquisitionState, DeviceSnapshot } from "./types";
import { type Control, useControl } from "./use-control";
import { useDevice } from "./use-device";

const COLORS: Record<AcquisitionState, TagColor> = {
  idle: "gray",
  preview: "blue",
  recording: "red",
};

/** What the sensors see right now: the oximeter's verdict on the finger, the skin contact. */
export function LiveSensors({ snapshot }: { snapshot: DeviceSnapshot }) {
  const t = useTranslations("devices.sensors");
  const format = useFormatter();
  const state = snapshot.acquisition ?? "idle";
  const gsr = snapshot.gsr;
  const result = snapshot.result;
  const hasOximeter =
    snapshot.state !== undefined || snapshot.result !== undefined;
  const hasGsr = gsr !== undefined || snapshot.info?.sensors.includes("gsr");

  return (
    <dl className="flex flex-col gap-3">
      {hasOximeter && (
        <div className="flex flex-col gap-1">
          <dt className="text-xs text-ink-muted">{t("oximeter")}</dt>
          <dd>
            {state === "idle" ? (
              <span className="text-sm text-ink-muted">{t("off")}</span>
            ) : result ? (
              <OximeterVerdict
                status={result.status}
                reason={result.reason}
                hr={result.hr_valid ? result.hr : undefined}
                spo2={result.spo2_valid ? result.spo2 : undefined}
              />
            ) : (
              <span className="text-sm text-ink-muted">{t("noResultYet")}</span>
            )}
          </dd>
        </div>
      )}
      {hasGsr && (
        <div className="flex flex-col gap-1">
          <dt className="text-xs text-ink-muted">{t("gsr")}</dt>
          <dd className="text-sm">
            {!gsr?.active ? (
              <span className="text-ink-muted">{t("off")}</span>
            ) : gsr.conductance !== undefined ? (
              <span className="tabular-nums">
                {format.number(gsr.conductance, { maximumFractionDigits: 2 })}{" "}
                µS
                <span className="text-ink-muted">
                  {" · "}
                  {format.number(gsr.voltage ?? 0, {
                    maximumFractionDigits: 0,
                  })}{" "}
                  mV
                </span>
              </span>
            ) : (
              <span className="text-ink-muted">
                {t("outOfRange", {
                  mv: format.number(gsr.voltage ?? 0, {
                    maximumFractionDigits: 0,
                  }),
                })}
              </span>
            )}
          </dd>
        </div>
      )}
    </dl>
  );
}

/** Starts and stops a check of the sensors (nothing stored); recording belongs to the trial. */
function Buttons({
  state,
  control,
}: {
  state: AcquisitionState;
  control: Control;
}) {
  const t = useTranslations("devices.acquisition");
  const disabled = !control.enabled || control.pending;
  if (state === "recording") return null;
  return state === "idle" ? (
    <Button
      icon={Play}
      disabled={disabled}
      onClick={() => control.send("acquisition.set", { state: "preview" })}
    >
      {t("check")}
    </Button>
  ) : (
    <Button
      variant="secondary"
      icon={Stop}
      disabled={disabled}
      onClick={() => control.send("acquisition.set", { state: "idle" })}
    >
      {t("stopCheck")}
    </Button>
  );
}

/** The device page: are the sensors off, being checked, or recording for a trial? */
export function AcquisitionCard({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices.acquisition");
  const state = snapshot.acquisition ?? "idle";
  return (
    <section className="flex flex-col gap-4 border border-line p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-xl font-light">{t("title")}</h3>
        <Tag color={COLORS[state]} pulse={state === "recording"}>
          {t(`state.${state}`)}
        </Tag>
      </div>
      <p className="max-w-3xl text-sm text-ink-muted">{t(`hint.${state}`)}</p>
      <div className="flex flex-wrap items-center gap-4">
        <Buttons state={state} control={control} />
        {!control.enabled && (
          <p className="text-sm text-ink-muted">{t("needsOperator")}</p>
        )}
      </div>
      {control.error && (
        <p role="alert" className="text-sm text-tag-red-ink">
          {control.error}
        </p>
      )}
      <LiveSensors snapshot={snapshot} />
    </section>
  );
}

/**
 * On the trial page, before starting: check that the finger is well placed and the person is
 * still, with what the sensors see live, then start the recording. Nothing is stored meanwhile.
 */
export function SensorCheck({ deviceId }: { deviceId: string }) {
  const t = useTranslations("devices.acquisition");
  const { snapshot } = useDevice(deviceId);
  const control = useControl(deviceId, snapshot.controllable);
  const activity = useActivityText(snapshot.state);
  // A simulated device has nothing to check, and nothing to wait for.
  if (!snapshot.loaded || !snapshot.controllable) return null;
  const state = snapshot.acquisition ?? "idle";

  return (
    <section className="flex flex-col gap-3 border border-line p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-base">{t("checkTitle")}</h3>
        <Tag color={COLORS[state]}>{t(`state.${state}`)}</Tag>
      </div>
      <p className="max-w-3xl text-sm text-ink-muted">{t("checkHint")}</p>
      <div>
        <Buttons state={state} control={control} />
      </div>
      {control.error && (
        <p role="alert" className="text-sm text-tag-red-ink">
          {control.error}
        </p>
      )}
      {state !== "idle" && (
        <div className="flex flex-col gap-3">
          <LiveSensors snapshot={snapshot} />
          {activity && <p className="text-sm">{activity.text}</p>}
          <TimelineBar snapshot={snapshot} />
        </div>
      )}
    </section>
  );
}
