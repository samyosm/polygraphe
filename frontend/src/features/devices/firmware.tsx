"use client";

import { Download, TrashCan, Upload } from "@carbon/icons-react";
import { useRouter } from "next/navigation";
import { useFormatter, useTranslations } from "next-intl";
import { useRef, useState, useTransition } from "react";
import { Button } from "@/components/ui/button";
import { Field, TextInput } from "@/components/ui/field";
import type { Firmware } from "@/lib/api/types";
import { deleteFirmware, installFirmware } from "./actions";
import { ProgressBar } from "./activity-card";
import type { DeviceSnapshot } from "./types";
import { useNow } from "./use-now";

/** How long a finished update is still shown, and how long one that went quiet is believed. */
const FINISHED_SHOWN_MS = 5 * 60 * 1000;
const STALE_MS = 3 * 60 * 1000;

/**
 * Updating the firmware from the website: upload the image PlatformIO built (firmware.bin),
 * then tell the board to install it. The board downloads it from the server, checks it, writes
 * it to its other application slot and restarts; the cable is only needed the very first time.
 */
export function FirmwarePanel({
  deviceId,
  images,
  snapshot,
  operator,
}: {
  deviceId: string;
  images: Firmware[];
  snapshot: DeviceSnapshot;
  operator: boolean;
}) {
  const t = useTranslations("devices.firmware");
  const format = useFormatter();
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState<string>();
  const [uploading, setUploading] = useState(false);
  const [version, setVersion] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const now = useNow(5000);
  // The server remembers the last update's events: once it is over, show it for a few minutes
  // only, or it would linger after the board is back on its new version.
  const lastUpdate = snapshot.update;
  const over =
    lastUpdate?.state === "installed" || lastUpdate?.state === "failed";
  const update =
    lastUpdate &&
    now &&
    now - lastUpdate.at > (over ? FINISHED_SHOWN_MS : STALE_MS)
      ? undefined
      : lastUpdate;
  const busy = update?.state === "starting" || update?.state === "downloading";
  const can = operator && snapshot.controllable && !pending && !busy;

  async function upload() {
    const chosen = file.current?.files?.[0];
    if (!chosen) return;
    setUploading(true);
    setError(undefined);
    try {
      const query = new URLSearchParams({ name: chosen.name });
      if (version.trim()) query.set("version", version.trim());
      const response = await fetch(`/firmware-upload?${query}`, {
        method: "POST",
        body: chosen,
      });
      if (response.ok) {
        setVersion("");
        if (file.current) file.current.value = "";
        router.refresh();
      } else {
        const body = await response.json().catch(() => undefined);
        setError(
          typeof body?.detail === "string" ? body.detail : t("uploadFailed"),
        );
      }
    } finally {
      setUploading(false);
    }
  }

  const run = (
    action: () => Promise<{ error: string } | { id: string } | undefined>,
  ) =>
    startTransition(async () => {
      const result = await action();
      setError(result && "error" in result ? result.error : undefined);
      router.refresh();
    });

  return (
    <div className="flex flex-col gap-8">
      <section className="flex flex-col gap-2">
        <h2 className="text-2xl font-light">{t("running")}</h2>
        <p className="text-sm text-ink-muted">
          {snapshot.info
            ? t("runningInfo", {
                version: snapshot.info.firmware,
                build: snapshot.info.build,
              })
            : t("unknown")}
        </p>
      </section>

      {update && (
        <section
          className="flex flex-col gap-2 bg-layer p-4"
          aria-live="polite"
        >
          <p className="text-lg">
            {update.state === "downloading"
              ? t("downloading", { percent: update.percent ?? 0 })
              : update.state === "failed"
                ? t("failed", { detail: update.detail ?? "" })
                : update.state === "installed"
                  ? t("installed")
                  : t("starting")}
          </p>
          {update.state === "downloading" && (
            <ProgressBar value={(update.percent ?? 0) / 100} />
          )}
          {update.state === "installed" && (
            <p className="text-sm text-ink-muted">{t("installedHint")}</p>
          )}
        </section>
      )}

      <section className="flex flex-col gap-4">
        <h2 className="text-2xl font-light">{t("uploaded")}</h2>
        {images.length === 0 ? (
          <p className="text-ink-muted">{t("none")}</p>
        ) : (
          <ul className="flex flex-col">
            {images.map((image) => (
              <li
                key={image.id}
                className="flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-line py-3"
              >
                <div className="flex min-w-48 flex-1 flex-col">
                  <span>{image.version || image.name || t("unnamed")}</span>
                  <span className="text-xs text-ink-muted">
                    {format.dateTime(new Date(image.uploaded_at), {
                      dateStyle: "medium",
                      timeStyle: "short",
                    })}{" "}
                    · {format.number(Math.round(image.size / 1024))} KB ·{" "}
                    <span className="font-mono">{image.id.slice(0, 10)}</span>
                  </span>
                </div>
                <div className="flex flex-wrap gap-px">
                  <Button
                    disabled={!can}
                    onClick={() => {
                      if (window.confirm(t("installConfirm"))) {
                        run(() => installFirmware(deviceId, image.id));
                      }
                    }}
                  >
                    {t("install")}
                  </Button>
                  {operator && (
                    <>
                      <a
                        href={`/firmware-download/${image.id}`}
                        className="inline-flex h-12 items-center gap-4 px-4 text-sm text-interactive hover:bg-layer-hover"
                      >
                        {t("download")}
                        <Download size={16} aria-hidden />
                      </a>
                      <Button
                        variant="ghost"
                        icon={TrashCan}
                        disabled={pending}
                        onClick={() => {
                          if (window.confirm(t("deleteConfirm"))) {
                            run(() => deleteFirmware(image.id));
                          }
                        }}
                      >
                        {t("delete")}
                      </Button>
                    </>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
        {!snapshot.controllable && (
          <p className="text-sm text-ink-muted">{t("notConnected")}</p>
        )}
      </section>

      {operator ? (
        <section className="flex max-w-2xl flex-col gap-4">
          <h2 className="text-2xl font-light">{t("uploadTitle")}</h2>
          <p className="text-sm text-ink-muted">{t("uploadHint")}</p>
          <div className="flex flex-wrap items-end gap-4">
            <Field label={t("file")}>
              <input
                ref={file}
                type="file"
                accept=".bin"
                className="text-sm file:mr-4 file:h-10 file:border-0 file:bg-layer file:px-4"
              />
            </Field>
            <Field label={t("version")} hint={t("optional")} className="w-48">
              <TextInput
                value={version}
                onChange={(e) => setVersion(e.target.value)}
              />
            </Field>
            <Button icon={Upload} disabled={uploading} onClick={upload}>
              {uploading ? t("uploading") : t("upload")}
            </Button>
          </div>
        </section>
      ) : (
        <p className="text-sm text-ink-muted">{t("needsOperator")}</p>
      )}

      {error && (
        <p role="alert" className="text-sm text-tag-red-ink">
          {error}
        </p>
      )}

      <section className="flex max-w-3xl flex-col gap-2 text-sm text-ink-muted">
        <h3 className="text-base text-ink">{t("firstTimeTitle")}</h3>
        <p>{t("firstTime")}</p>
        <pre className="overflow-x-auto bg-layer p-3 font-mono text-xs text-ink">
          {`esptool.py --chip esp32 --port <PORT> write_flash 0x10000 firmware.bin`}
        </pre>
        <p>{t("careful")}</p>
      </section>
    </div>
  );
}
