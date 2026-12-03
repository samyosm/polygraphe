"use client";

import { useFormatter, useTranslations } from "next-intl";
import { useState } from "react";
import { cn } from "@/components/ui/cn";
import { Tag } from "@/components/ui/tag";
import type { Firmware } from "@/lib/api/types";
import { Configuration } from "./configuration";
import { Console } from "./console";
import { Diagnosis } from "./diagnosis";
import { FirmwarePanel } from "./firmware";
import { Monitoring } from "./monitoring";
import type { DeviceSnapshot } from "./types";
import { useControl } from "./use-control";
import { useDevice } from "./use-device";

const TABS = [
  "monitoring",
  "diagnosis",
  "configuration",
  "firmware",
  "console",
] as const;
type Tab = (typeof TABS)[number];

/** Everything about one device: what it does, tests, settings, logs. Updates live. */
export function DevicePanel({
  deviceId,
  operator,
  firmware,
}: {
  deviceId: string;
  operator: boolean;
  firmware: Firmware[];
}) {
  const t = useTranslations("devices");
  const { store, snapshot } = useDevice(deviceId);
  const [tab, setTab] = useState<Tab>("monitoring");
  const control = useControl(deviceId, operator && snapshot.controllable);
  const hasOximeter =
    snapshot.state !== undefined || snapshot.info?.sensors.includes("oximeter");

  return (
    <div className="flex flex-col gap-8">
      <header className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="font-mono text-3xl font-light">{deviceId}</h1>
          {snapshot.loaded && (
            <Tag color={snapshot.connected ? "green" : "gray"}>
              {snapshot.connected ? t("connected") : t("disconnected")}
            </Tag>
          )}
        </div>
        <DeviceInfoLine snapshot={snapshot} />
        {snapshot.connected && !snapshot.controllable && (
          <p className="text-sm text-ink-muted">{t("notControllable")}</p>
        )}
        {snapshot.controllable && !operator && (
          <p className="text-sm text-ink-muted">{t("operatorHint")}</p>
        )}
      </header>

      <div
        role="tablist"
        className="flex gap-px overflow-x-auto border-b border-line"
      >
        {TABS.map((id) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            onClick={() => setTab(id)}
            className={cn(
              "h-12 shrink-0 border-b-2 px-4 text-sm outline-none focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-focus",
              tab === id
                ? "border-interactive text-ink"
                : "border-transparent text-ink-muted hover:bg-layer-hover",
            )}
          >
            {t(`tabs.${id}`)}
          </button>
        ))}
      </div>

      {tab === "firmware" ? (
        <div role="tabpanel">
          <FirmwarePanel
            deviceId={deviceId}
            images={firmware}
            snapshot={snapshot}
            operator={operator}
          />
        </div>
      ) : tab !== "console" && !hasOximeter ? (
        <p className="text-ink-muted">
          {snapshot.loaded ? t("noOximeter") : t("loading")}
        </p>
      ) : (
        <div role="tabpanel">
          {tab === "monitoring" && (
            <Monitoring store={store} snapshot={snapshot} control={control} />
          )}
          {tab === "diagnosis" && (
            <Diagnosis snapshot={snapshot} control={control} />
          )}
          {tab === "configuration" && (
            <Configuration snapshot={snapshot} control={control} />
          )}
          {tab === "console" && (
            <Console snapshot={snapshot} control={control} />
          )}
        </div>
      )}
    </div>
  );
}

function DeviceInfoLine({ snapshot }: { snapshot: DeviceSnapshot }) {
  const t = useTranslations("devices.info");
  const format = useFormatter();
  const info = snapshot.info;
  if (!info) return null;
  const hours = Math.floor(info.uptime_s / 3600);
  const minutes = Math.floor((info.uptime_s % 3600) / 60);
  const items = [
    info.chip,
    t("firmware", { version: info.firmware }),
    info.ip,
    t("signal", { rssi: info.rssi }),
    t("uptime", { hours, minutes }),
    t("memory", {
      kb: format.number(Math.round(info.heap_free / 1024)),
    }),
  ];
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-ink-muted">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}
