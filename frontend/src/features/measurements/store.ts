import type { Measurement, Stage } from "@/lib/api/types";
import { Emitter } from "@/lib/emitter";

/**
 * Kinds that describe a device's state (text and flags) rather than measure something: only
 * the latest message is kept, and they are never charted.
 */
export const STATE_KINDS: ReadonlySet<string> = new Set(["oximeter_status"]);

/** Longer silences than this (s) are drawn as gaps, e.g. between two recording periods. */
const GAP_SECONDS = 10;

export interface DeviceState {
  /** Unix seconds. */
  time: number;
  fields: Measurement["fields"];
}

/** The latest message of each state kind. */
export class StateStore extends Emitter {
  private states = new Map<string, DeviceState>();

  /** The same object until a newer message replaces it, as useSyncExternalStore requires. */
  get = (kind: string) => this.states.get(kind);

  set(kind: string, state: DeviceState) {
    const current = this.states.get(kind);
    if (current && state.time <= current.time) return;
    this.states.set(kind, state);
    this.emit();
  }
}

/**
 * One time series (a stage + kind pair), stored column-wise as uPlot wants it:
 * a shared time column (Unix seconds) and one value column per numeric field.
 */
export class Series extends Emitter {
  readonly times: number[] = [];
  private columns = new Map<string, (number | null)[]>();
  /** Replaced (never mutated) when a field appears, so it can be used as a dependency. */
  fields: readonly string[] = [];

  constructor(
    readonly stage: Stage,
    readonly kind: string,
    /** Oldest points are dropped beyond this many (a live waveform runs for hours). */
    private readonly maxPoints = Number.POSITIVE_INFINITY,
  ) {
    super();
  }

  /** Appends a point. Points not newer than the last one are ignored (duplicates). */
  append(time: number, values: Record<string, number>): boolean {
    const last = this.times.at(-1);
    if (last !== undefined && time <= last) return false;
    if (last !== undefined && time - last > GAP_SECONDS)
      this.pushRow((last + time) / 2, {});
    this.pushRow(time, values);
    this.trim();
    this.emit();
    return true;
  }

  /** In chunks, so the cost of dropping the oldest points is not paid on every append. */
  private trim() {
    const excess = this.times.length - this.maxPoints;
    if (excess < this.maxPoints / 4) return;
    this.times.splice(0, excess);
    for (const column of this.columns.values()) column.splice(0, excess);
  }

  column(field: string): readonly (number | null)[] {
    return this.columns.get(field) ?? [];
  }

  latest(field: string): number | null {
    return this.columns.get(field)?.at(-1) ?? null;
  }

  private pushRow(time: number, values: Record<string, number>) {
    for (const field of Object.keys(values)) {
      if (!this.columns.has(field)) {
        this.columns.set(field, new Array(this.times.length).fill(null));
        this.fields = [...this.fields, field];
      }
    }
    this.times.push(time);
    for (const [field, column] of this.columns)
      column.push(values[field] ?? null);
  }
}

const seriesKey = (stage: Stage, kind: string) => `${stage}/${kind}`;

/** Every series of a trial. Notifies subscribers only when a new series appears. */
export class MeasurementStore extends Emitter {
  readonly states = new StateStore();
  private series = new Map<string, Series>();
  private list: readonly Series[] = [];
  /** Original ISO timestamp of the newest point, to resume a live feed without losing precision. */
  latestTimestamp: string | undefined;
  private latestTime = Number.NEGATIVE_INFINITY;

  constructor(initial: Measurement[] = []) {
    super();
    for (const measurement of initial) this.add(measurement);
  }

  getSeries = () => this.list;

  add(measurement: Measurement) {
    const time = Date.parse(measurement.timestamp) / 1000;
    if (Number.isNaN(time)) return;

    let appended: boolean;
    if (STATE_KINDS.has(measurement.kind)) {
      this.states.set(measurement.kind, { time, fields: measurement.fields });
      appended = true;
    } else {
      const values = numericFields(measurement.fields);
      if (Object.keys(values).length === 0) return;
      appended = this.getOrCreate(measurement.stage, measurement.kind).append(
        time,
        values,
      );
    }
    if (appended && time > this.latestTime) {
      this.latestTime = time;
      this.latestTimestamp = measurement.timestamp;
    }
  }

  private getOrCreate(stage: Stage, kind: string): Series {
    const key = seriesKey(stage, kind);
    let series = this.series.get(key);
    if (!series) {
      series = new Series(stage, kind);
      this.series.set(key, series);
      this.list = [...this.list, series];
      this.emit();
    }
    return series;
  }
}

function numericFields(fields: Measurement["fields"]): Record<string, number> {
  const values: Record<string, number> = {};
  for (const [field, value] of Object.entries(fields)) {
    if (typeof value === "number" && Number.isFinite(value))
      values[field] = value;
  }
  return values;
}
