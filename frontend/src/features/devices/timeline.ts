import type { DeviceSnapshot, OximeterState, Segment } from "./types";

/**
 * The oximeter's process laid out in time: every step of what it is doing, the ones already
 * done (with how long they really took), the current one (how far along), and the ones to come
 * (how long they usually take). So one can follow it, not only see the current step.
 */

export type RowStatus = "done" | "current" | "pending";

export interface TimelineRow {
  /** Translation key under `devices.timeline.rows`, or a diagnosis test. */
  id: string;
  status: RowStatus;
  /** Milliseconds: the real time when done, the usual one when pending, at least what has
   * elapsed when current. */
  durationMs: number;
  /** Current step only. */
  elapsedMs?: number;
  targetMs?: number;
}

export interface Timeline {
  kind: "cycle" | "calibration" | "diagnosis";
  rows: TimelineRow[];
  totalMs: number;
  /** Cycle only: when the next heart rate comes. */
  nextResultMs?: number;
}

// How long each step usually takes (cf. oximeter.cpp). The signal needs 1.5 to 4.5 s to settle.
const DARK_MS = 600;
const SETTLE_MS = 2500;
const IR_MEASURE_MS = 8000;
const RED_MEASURE_MS = 14000;

const CYCLE: { id: string; key: string; ms: number }[] = [
  { id: "dark_ir", key: "dark:ir", ms: DARK_MS },
  { id: "ir_settling", key: "ir_settling", ms: SETTLE_MS },
  { id: "ir_measuring", key: "ir_measuring", ms: IR_MEASURE_MS },
  { id: "result", key: "", ms: 0 },
  { id: "dark_red", key: "dark:red", ms: DARK_MS },
  { id: "red_settling", key: "red_settling", ms: SETTLE_MS },
  { id: "red_measuring", key: "red_measuring", ms: RED_MEASURE_MS },
];
const RESULT_ROW = 3;
const LAST_IR_ROW = 2;

const CALIBRATION = [
  { id: "cal_dark", key: "calibrating:dark", ms: 1000 },
  { id: "cal_ir", key: "calibrating:ir", ms: 3000 },
  { id: "cal_red", key: "calibrating:red", ms: 3000 },
];

// Rough durations of the diagnosis tests (a test that needs a finger or a light takes longer).
const DIAGNOSIS_MS: Record<string, number> = {
  converters: 1000,
  dark: 5500,
  leds: 14000,
  ac: 17000,
  light: 15000,
};

/** How long the last completed step with this key took. */
function lastDuration(segments: Segment[], key: string): number | undefined {
  for (let i = segments.length - 1; i >= 0; i--) {
    const segment = segments[i];
    if (segment.key === key && segment.end !== undefined)
      return segment.end - segment.start;
  }
  return undefined;
}

function currentCycleIndex(state: OximeterState): number {
  if (state.phase === "dark") return state.next === "red" ? 4 : 0;
  if (state.phase === "ir") return state.stage === "measuring" ? 2 : 1;
  return state.stage === "measuring" ? 6 : 5;
}

function build(
  steps: { id: string; key: string; ms: number }[],
  current: number,
  segments: Segment[],
  elapsedMs: number,
  targetMs: number,
  skip: (index: number) => boolean = () => false,
): TimelineRow[] {
  return steps.map((step, i) => {
    if (skip(i))
      return {
        id: step.id,
        status: i < current ? "done" : "pending",
        durationMs: 0,
      };
    if (i < current)
      return {
        id: step.id,
        status: "done",
        durationMs: lastDuration(segments, step.key) ?? step.ms,
      };
    if (i === current)
      return {
        id: step.id,
        status: "current",
        durationMs: Math.max(targetMs, elapsedMs),
        elapsedMs,
        targetMs,
      };
    return { id: step.id, status: "pending", durationMs: step.ms };
  });
}

const sum = (rows: TimelineRow[]) =>
  rows.reduce((total, row) => total + row.durationMs, 0);

/** `now` and the snapshot's state time give the live elapsed time between two state events. */
export function buildTimeline(
  snapshot: DeviceSnapshot,
  now: number,
): Timeline | undefined {
  const state = snapshot.state;
  if (!state) return undefined;
  const sinceState =
    snapshot.stateAt && now ? Math.max(0, now - snapshot.stateAt) : 0;

  switch (state.mode) {
    case "cycle": {
      const index = currentCycleIndex(state);
      const elapsed = (state.elapsed_ms ?? 0) + sinceState;
      const target = state.target_ms ?? CYCLE[index].ms;
      const rows = build(
        CYCLE,
        index,
        snapshot.segments,
        elapsed,
        target,
        (i) => i === RESULT_ROW,
      );
      // The heart rate is reported when the IR block ends.
      rows[RESULT_ROW].status = index > LAST_IR_ROW ? "done" : "pending";
      const remaining = (from: number, to: number) =>
        rows
          .slice(from, to + 1)
          .reduce(
            (total, row) =>
              total +
              (row.status === "current"
                ? Math.max(0, (row.targetMs ?? 0) - (row.elapsedMs ?? 0))
                : row.status === "pending"
                  ? row.durationMs
                  : 0),
            0,
          );
      const nextResultMs =
        index <= LAST_IR_ROW
          ? remaining(index, LAST_IR_ROW)
          : remaining(index, CYCLE.length - 1) +
            CYCLE.slice(0, LAST_IR_ROW + 1).reduce(
              (total, step) => total + step.ms,
              0,
            );
      return { kind: "cycle", rows, totalMs: sum(rows), nextResultMs };
    }
    case "calibrating": {
      const index = Math.max(
        0,
        CALIBRATION.findIndex(
          (step) => step.key === `calibrating:${state.step}`,
        ),
      );
      const rows = build(
        CALIBRATION,
        index,
        snapshot.segments,
        lastSegmentElapsed(snapshot, `calibrating:${state.step}`, now),
        CALIBRATION[index].ms,
      );
      return { kind: "calibration", rows, totalMs: sum(rows) };
    }
    case "diagnosing": {
      const run = state.diag?.run;
      const tests =
        snapshot.diag &&
        snapshot.diag.run === run &&
        snapshot.diag.tests.length > 0
          ? snapshot.diag.tests
          : state.diag?.test
            ? [state.diag.test]
            : [];
      const steps = tests.map((test) => ({
        id: test,
        key: `diag:${test}`,
        ms: DIAGNOSIS_MS[test] ?? 5000,
      }));
      const index = Math.max(0, tests.indexOf(state.diag?.test ?? ""));
      if (steps.length === 0) return undefined;
      const rows = build(
        steps,
        index,
        snapshot.segments,
        lastSegmentElapsed(snapshot, `diag:${state.diag?.test}`, now),
        steps[index].ms,
      );
      return { kind: "diagnosis", rows, totalMs: sum(rows) };
    }
    default:
      return undefined;
  }
}

/** How long the step in progress has lasted, by the step log. */
function lastSegmentElapsed(
  snapshot: DeviceSnapshot,
  key: string,
  now: number,
) {
  const segment = snapshot.segments.at(-1);
  return segment && segment.key === key && now
    ? Math.max(0, now - segment.start)
    : 0;
}
