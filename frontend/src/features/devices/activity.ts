import type { OximeterState } from "./types";

/** What the oximeter is doing, as a translation key and its values, plus how far along it is. */
export interface Activity {
  /** Under `devices.activity`. */
  key:
    | "starting"
    | "idle"
    | "calibratingDark"
    | "calibratingIr"
    | "calibratingRed"
    | "dark"
    | "settling"
    | "measuring"
    | "stopped"
    | "hold"
    | "diagnosing"
    | "shineLight"
    | "fault"
    | "unknown";
  values: {
    led?: "ir" | "red";
    next?: "ir" | "red";
    board?: number;
    ma?: number;
    samples?: number;
    target?: number;
    test?: string;
    step?: number;
    steps?: number;
  };
  /** 0 to 1, when it is known. */
  progress?: number;
}

const ratio = (done?: number, total?: number) =>
  done === undefined || !total ? undefined : Math.min(1, done / total);

const led = (value?: string) => (value === "red" ? "red" : "ir");

export function describeActivity(state: OximeterState): Activity {
  switch (state.mode) {
    case "starting":
      return { key: "starting", values: {} };
    case "idle":
      return { key: "idle", values: {} };
    case "calibrating":
      return {
        key:
          state.step === "ir"
            ? "calibratingIr"
            : state.step === "red"
              ? "calibratingRed"
              : "calibratingDark",
        values: {},
      };
    case "cycle": {
      const progress = ratio(state.elapsed_ms, state.target_ms);
      if (state.phase === "dark")
        return { key: "dark", values: { next: led(state.next) }, progress };
      if (state.stage === "measuring")
        return {
          key: "measuring",
          values: {
            led: led(state.phase),
            samples: state.samples,
            target: state.target_samples,
          },
          progress: ratio(state.samples, state.target_samples),
        };
      return { key: "settling", values: { led: led(state.phase) }, progress };
    }
    case "hold":
      return state.board
        ? {
            key: "hold",
            values: { board: state.board, ma: state.ma },
          }
        : { key: "stopped", values: {} };
    case "diagnosing": {
      const diag = state.diag;
      return {
        key: diag?.test === "light" ? "shineLight" : "diagnosing",
        values: { test: diag?.test, step: diag?.step, steps: diag?.steps },
        progress: ratio(diag?.step, diag?.steps),
      };
    }
    case "fault":
      return { key: "fault", values: {} };
    default:
      return { key: "unknown", values: {} };
  }
}
