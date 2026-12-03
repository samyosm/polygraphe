import { Series } from "@/features/measurements/store";
import { Emitter } from "@/lib/emitter";
import type {
  Ack,
  AcquisitionState,
  Check,
  DeviceInfo,
  DeviceSnapshot,
  DiagRun,
  DiagSummary,
  FirmwareUpdate,
  GsrReading,
  LiveMessage,
  LogLine,
  Matrix,
  OximeterConfig,
  OximeterResult,
  OximeterState,
  Segment,
  StoredEvent,
} from "./types";

const MAX_LOGS = 400;
const MAX_ACKS = 20;
const MAX_EVENTS = 300;
const MAX_SEGMENTS = 60;
/** 50 samples per second: a minute of waveform. */
const MAX_SAMPLES = 3000;

const initial = (): DeviceSnapshot => ({
  loaded: false,
  connected: false,
  controllable: false,
  logs: [],
  acks: [],
  events: [],
  segments: [],
});

const keepLast = <T>(items: T[], item: T, max: number) =>
  [...items, item].slice(-max);

/** Pure: the snapshot after one event. */
export function applyEvent(
  snapshot: DeviceSnapshot,
  name: string,
  data: unknown,
  time: number,
): DeviceSnapshot {
  const next = {
    ...snapshot,
    events: keepLast(snapshot.events, { time, name, data }, MAX_EVENTS),
  };
  const d = data as Record<string, unknown>;

  switch (name) {
    case "device.info":
      return { ...next, info: data as DeviceInfo };
    case "device.acquisition":
      return { ...next, acquisition: d.state as AcquisitionState };
    case "oximeter.result":
      return {
        ...next,
        result: { ...(d as object), at: time } as OximeterResult,
      };
    case "firmware.update":
      return {
        ...next,
        update: { ...(d as object), at: time } as FirmwareUpdate,
      };
    case "gsr.state":
      return { ...next, gsr: { ...(d as object), at: time } as GsrReading };
    case "oximeter.state": {
      const state = data as OximeterState;
      return {
        ...next,
        state,
        stateAt: time,
        segments: trackSegments(snapshot.segments, segmentKey(state), time),
      };
    }
    case "oximeter.config":
      return { ...next, config: data as OximeterConfig };
    case "log":
      return {
        ...next,
        logs: keepLast(
          snapshot.logs,
          { ...(d as object), time } as LogLine,
          MAX_LOGS,
        ),
      };
    case "ack":
      return {
        ...next,
        acks: keepLast(
          snapshot.acks,
          { ...(d as object), time } as Ack,
          MAX_ACKS,
        ),
      };
    case "oximeter.diag": {
      const run = d.run as number;
      if (d.state === "started") {
        const fresh: DiagRun = {
          run,
          tests: (d.tests as string[]) ?? [],
          state: "running",
          checks: [],
        };
        return { ...next, diag: fresh };
      }
      const diag = snapshot.diag;
      if (!diag || diag.run !== run) return next;
      return {
        ...next,
        diag: {
          ...diag,
          state: d.state === "aborted" ? "aborted" : "done",
          summary: d as unknown as DiagSummary,
        },
      };
    }
    case "oximeter.check": {
      const check = data as Check;
      const diag = ongoing(snapshot.diag, check.run);
      return { ...next, diag: { ...diag, checks: [...diag.checks, check] } };
    }
    case "oximeter.matrix": {
      const matrix = data as Matrix;
      const diag = ongoing(snapshot.diag, matrix.run);
      return { ...next, diag: { ...diag, matrix } };
    }
    default:
      return next;
  }
}

/** What the oximeter is doing, as a key: it changes whenever a new step begins. */
export function segmentKey(state: OximeterState): string {
  switch (state.mode) {
    case "cycle":
      return state.phase === "dark"
        ? `dark:${state.next}`
        : `${state.phase}_${state.stage}`;
    case "calibrating":
      return `calibrating:${state.step}`;
    case "diagnosing":
      return `diag:${state.diag?.test ?? ""}`;
    default:
      return state.mode;
  }
}

/** Closes the step that ended and opens the one that began. */
function trackSegments(
  segments: Segment[],
  key: string,
  time: number,
): Segment[] {
  const last = segments.at(-1);
  if (last?.key === key) return segments;
  const closed = last ? [...segments.slice(0, -1), { ...last, end: time }] : [];
  return [...closed, { key, start: time }].slice(-MAX_SEGMENTS);
}

/** The run an event belongs to (a page opened mid-run missed its start). */
function ongoing(diag: DiagRun | undefined, run: number): DiagRun {
  return diag?.run === run
    ? diag
    : { run, tests: [], state: "running", checks: [] };
}

/**
 * Everything a device reports, as one store (read with useSyncExternalStore), plus the live
 * waveform of the oximeter as bounded time series (read by the charts, not through React).
 */
export class DeviceStore extends Emitter {
  private snapshot = initial();

  /** Light level (DC), pulse signal (AC) and its filtered form, each for the two photodiodes. */
  readonly samples = {
    dc: new Series("raw", "oximeter.dc", MAX_SAMPLES),
    ac: new Series("raw", "oximeter.ac", MAX_SAMPLES),
    pulse: new Series("raw", "oximeter.pulse", MAX_SAMPLES),
  };
  private lastSampleTime = Number.NEGATIVE_INFINITY;

  getSnapshot = () => this.snapshot;

  handle = (message: LiveMessage) => {
    switch (message.kind) {
      case "snapshot":
        this.snapshot = this.fromSnapshot(message);
        break;
      case "event":
        this.event(message);
        break;
      case "connection":
        this.snapshot = { ...this.snapshot, connected: message.connected };
        break;
    }
    this.emit();
  };

  private fromSnapshot(
    message: Extract<LiveMessage, { kind: "snapshot" }>,
  ): DeviceSnapshot {
    let snapshot: DeviceSnapshot = {
      ...initial(),
      loaded: true,
      connected: message.connected,
      controllable: message.controllable,
    };
    const replay = (event: StoredEvent) => {
      snapshot = applyEvent(
        snapshot,
        event.name,
        event.data,
        Date.parse(event.timestamp),
      );
    };
    for (const event of Object.values(message.latest)) replay(event);
    for (const event of message.history) replay(event);
    return snapshot;
  }

  private event(event: StoredEvent) {
    const time = Date.parse(event.timestamp);
    if (event.name === "oximeter.samples") {
      this.addSamples(event.data as SampleBatch, time / 1000);
      return;
    }
    this.snapshot = applyEvent(this.snapshot, event.name, event.data, time);
  }

  /** The batch arrives all at once: its samples are spread back over the time they took. */
  private addSamples(batch: SampleBatch, arrival: number) {
    const dt = batch.dt_ms / 1000;
    const count = batch.dc[0].length;
    let start = arrival - (count - 1) * dt;
    // Batches follow each other: keep a steady rate rather than the jitter of the network.
    const expected = this.lastSampleTime + dt;
    if (Math.abs(expected - start) < 0.5) start = expected;
    for (let i = 0; i < count; i++) {
      const time = start + i * dt;
      const point = (series: number[][]) => ({
        red: series[0][i],
        ir: series[1][i],
      });
      this.samples.dc.append(time, point(batch.dc));
      this.samples.ac.append(time, point(batch.ac));
      this.samples.pulse.append(time, point(batch.pulse));
    }
    this.lastSampleTime = start + (count - 1) * dt;
  }
}

interface SampleBatch {
  dt_ms: number;
  led: number[];
  /** [red photodiode, IR photodiode][sample] */
  dc: number[][];
  ac: number[][];
  pulse: number[][];
}
