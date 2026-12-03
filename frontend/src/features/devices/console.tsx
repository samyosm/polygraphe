"use client";

import { Restart, Send } from "@carbon/icons-react";
import { useFormatter, useTranslations } from "next-intl";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Field, Select, TextArea, TextInput } from "@/components/ui/field";
import type { DeviceSnapshot } from "./types";
import type { Control } from "./use-control";

export function Console({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  return (
    <div className="flex flex-col gap-10">
      <Log snapshot={snapshot} />
      <Developer snapshot={snapshot} control={control} />
    </div>
  );
}

function Log({ snapshot }: { snapshot: DeviceSnapshot }) {
  const t = useTranslations("devices.console");
  const format = useFormatter();
  // Lines before this one are hidden ("clear" only empties the view).
  const [from, setFrom] = useState(0);
  const lines = snapshot.logs.slice(from);
  const box = useRef<HTMLDivElement>(null);
  const stuck = useRef(true);

  // Follow the end of the log, unless the reader scrolled up.
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs when a line arrives
  useEffect(() => {
    const el = box.current;
    if (el && stuck.current) el.scrollTop = el.scrollHeight;
  }, [lines.length]);

  return (
    <section className="flex flex-col gap-3">
      <header className="flex items-center justify-between gap-4">
        <h2 className="text-2xl font-light">{t("log")}</h2>
        <Button
          variant="ghost"
          onClick={() => setFrom(snapshot.logs.length)}
          disabled={lines.length === 0}
        >
          {t("clear")}
        </Button>
      </header>
      <div
        ref={box}
        onScroll={(e) => {
          const el = e.currentTarget;
          stuck.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
        className="h-96 overflow-y-auto bg-shell p-3 font-mono text-xs text-white"
      >
        {lines.length === 0 ? (
          <p className="text-ink-placeholder">{t("empty")}</p>
        ) : (
          lines.map((line) => (
            <p
              key={`${line.time}|${line.text}`}
              className={cn(
                "whitespace-pre-wrap break-words",
                line.level === "warn" && "text-yellow-300",
                line.level === "error" && "text-red-400",
              )}
            >
              <span className="text-ink-placeholder">
                {format.dateTime(new Date(line.time), { timeStyle: "medium" })}
              </span>{" "}
              {line.text}
            </p>
          ))
        )}
      </div>
    </section>
  );
}

function Developer({
  snapshot,
  control,
}: {
  snapshot: DeviceSnapshot;
  control: Control;
}) {
  const t = useTranslations("devices.console");
  const format = useFormatter();
  const [command, setCommand] = useState("oximeter.refresh");
  const [args, setArgs] = useState("{}");
  const [filter, setFilter] = useState("");
  const disabled = !control.enabled || control.pending;

  let parsed: Record<string, unknown> | undefined;
  try {
    const value = JSON.parse(args || "{}");
    if (value && typeof value === "object" && !Array.isArray(value))
      parsed = value;
  } catch {
    parsed = undefined;
  }

  const names = [...new Set(snapshot.events.map((e) => e.name))].sort();
  const events = snapshot.events
    .filter((e) => !filter || e.name === filter)
    .slice(-100)
    .reverse();

  return (
    <section className="flex flex-col gap-8">
      <h2 className="text-2xl font-light">{t("developer")}</h2>

      <div className="flex flex-col gap-3">
        <h3 className="text-base">{t("device")}</h3>
        <div className="flex flex-wrap gap-px">
          <Button
            variant="secondary"
            icon={Restart}
            disabled={disabled}
            onClick={() => control.send("info")}
          >
            {t("refresh")}
          </Button>
          <Button
            variant="danger"
            disabled={disabled}
            onClick={() => {
              if (window.confirm(t("rebootConfirm"))) control.send("reboot");
            }}
          >
            {t("reboot")}
          </Button>
        </div>
        <p className="text-sm text-ink-muted">{t("deviceHint")}</p>
      </div>

      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (parsed) control.send(command.trim(), parsed);
        }}
      >
        <h3 className="text-base">{t("rawCommand")}</h3>
        <p className="text-sm text-ink-muted">{t("rawHint")}</p>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={t("command")}>
            <TextInput
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              className="font-mono"
              spellCheck={false}
            />
          </Field>
          <Field label={t("arguments")} hint="JSON">
            <TextArea
              value={args}
              onChange={(e) => setArgs(e.target.value)}
              className="min-h-10 font-mono"
              spellCheck={false}
            />
          </Field>
        </div>
        <div className="flex items-center gap-4">
          <Button
            type="submit"
            icon={Send}
            disabled={disabled || !parsed || !command.trim()}
          >
            {t("send")}
          </Button>
          {!parsed && (
            <p role="alert" className="text-sm text-tag-red-ink">
              {t("badJson")}
            </p>
          )}
        </div>
        {control.error && (
          <p role="alert" className="text-sm text-tag-red-ink">
            {control.error}
          </p>
        )}
        {snapshot.acks.length > 0 && (
          <ul className="flex flex-col gap-1 text-sm">
            {[...snapshot.acks].reverse().map((ack) => (
              <li key={`${ack.id}|${ack.time}`} className="font-mono text-xs">
                <span className="text-ink-muted">
                  {format.dateTime(new Date(ack.time), { timeStyle: "medium" })}
                </span>{" "}
                {ack.command}{" "}
                <span
                  className={ack.ok ? "text-tag-green-ink" : "text-tag-red-ink"}
                >
                  {ack.ok ? t("accepted") : `${t("refused")}: ${ack.error}`}
                </span>
              </li>
            ))}
          </ul>
        )}
      </form>

      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <h3 className="text-base">{t("events")}</h3>
          <Field label={t("filter")} className="w-64">
            <Select value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="">{t("allEvents")}</option>
              {names.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </Select>
          </Field>
        </div>
        <div className="max-h-96 overflow-y-auto bg-layer p-3 font-mono text-xs">
          {events.length === 0 ? (
            <p className="text-ink-muted">{t("empty")}</p>
          ) : (
            events.map((event) => (
              <details
                key={`${event.time}|${event.name}|${JSON.stringify(event.data).length}`}
              >
                <summary className="cursor-pointer">
                  <span className="text-ink-muted">
                    {format.dateTime(new Date(event.time), {
                      timeStyle: "medium",
                    })}
                  </span>{" "}
                  {event.name}
                </summary>
                <pre className="overflow-x-auto py-2 pl-4">
                  {JSON.stringify(event.data, null, 2)}
                </pre>
              </details>
            ))
          )}
        </div>
      </div>
    </section>
  );
}
