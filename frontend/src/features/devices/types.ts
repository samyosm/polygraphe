/** What a device reports over its live websocket (see "Device protocol" in backend/README.md). */

export type CheckStatus = "ok" | "warn" | "fail" | "info";

export interface Check {
  run: number;
  /** converters, dark, leds, ac, light */
  test: string;
  status: CheckStatus;
  title: string;
  detail: string;
}

/** How a photodiode board reacted to a LED (see diag.cpp). */
export const RESPONSE = {
  none: 0,
  sees: 1,
  saturated: 2,
  step: 3,
  backwards: 4,
  unclear: 5,
} as const;

export interface Matrix {
  run: number;
  currents_ma: number[];
  /** Rows: LED of board 1-4. Columns: photodiode board 1-4. Volts, at the highest current. */
  delta: number[][];
  response: number[][];
  present: boolean[];
}

export interface DiagSummary {
  ok: number;
  warn: number;
  fail: number;
  info: number;
}

export interface DiagRun {
  run: number;
  tests: string[];
  state: "running" | "done" | "aborted";
  checks: Check[];
  matrix?: Matrix;
  summary?: DiagSummary;
}

export type OximeterMode =
  | "starting"
  | "calibrating"
  | "cycle"
  | "hold"
  | "diagnosing"
  | "fault";

export interface OximeterState {
  mode: OximeterMode | string;
  /** Cycle: dark, ir, red. */
  phase?: string;
  /** Cycle, in the dark: the LED that comes next. */
  next?: string;
  /** Cycle, LED on: settling or measuring. */
  stage?: string;
  elapsed_ms?: number;
  target_ms?: number;
  samples?: number;
  target_samples?: number;
  /** Calibrating: dark, ir, red. */
  step?: string;
  /** Hold: board whose LED is on (0: all off). */
  board?: number;
  diag?: { run: number; test: string; step: number; steps: number };
  /** Board whose LED is on right now, 0 if none. */
  led: number;
  ma: number;
  ir_ma: number;
  red_ma: number;
  /** [red photodiode, IR photodiode], volts. */
  dark: number[];
  dc: number[];
  ac: number[];
  converters: { a: boolean; b: boolean };
  stream: boolean;
}

export interface OximeterSettings {
  red_led: number;
  ir_led: number;
  red_pd: number;
  ir_pd: number;
  /** One per board 1-4. */
  gain: number[];
  spo2_a: number;
  spo2_b: number;
}

export interface OximeterConfig extends OximeterSettings {
  defaults: OximeterSettings;
}

export interface DeviceInfo {
  firmware: string;
  build: string;
  chip: string;
  uptime_s: number;
  heap_free: number;
  rssi: number;
  ip: string;
  sensors: string[];
}

export interface LogLine {
  /** Unix milliseconds, when the server received it. */
  time: number;
  level: "info" | "warn" | "error";
  source: string;
  text: string;
}

export interface Ack {
  id: string;
  command: string;
  ok: boolean;
  error?: string;
  time: number;
}

export interface RawEvent {
  time: number;
  name: string;
  data: unknown;
}

/** idle: sensors off. preview: on, to check them, nothing stored. recording: on, and stored. */
export type AcquisitionState = "idle" | "preview" | "recording";

/** The oximeter's latest verdict, live: how the operator checks the finger before recording. */
export interface OximeterResult {
  status: string;
  reason: string;
  hr_valid: boolean;
  spo2_valid: boolean;
  hr?: number;
  spo2?: number;
  ratio?: number;
  recording: boolean;
  /** Unix ms, when the server received it. */
  at: number;
}

export interface GsrReading {
  /** False once the sensor stopped. */
  active: boolean;
  voltage?: number;
  /** Missing when the voltage is out of range (no skin contact, or not calibrated). */
  conductance?: number;
  resistance?: number;
  at: number;
}

/** One step of what the oximeter does, with when it began and ended (Unix ms). */
export interface Segment {
  key: string;
  start: number;
  end?: number;
}

/** What an over-the-air update is doing, as the device reports it. */
export interface FirmwareUpdate {
  state: "starting" | "downloading" | "installed" | "failed" | string;
  id: string;
  percent?: number;
  detail?: string;
  /** Unix ms. */
  at: number;
}

export interface DeviceSnapshot {
  /** The first snapshot of the server arrived. */
  loaded: boolean;
  connected: boolean;
  controllable: boolean;
  info?: DeviceInfo;
  state?: OximeterState;
  /** Unix ms of the last state event, to tell when the device went quiet. */
  stateAt?: number;
  acquisition?: AcquisitionState;
  update?: FirmwareUpdate;
  result?: OximeterResult;
  gsr?: GsrReading;
  /** The recent steps of the oximeter, oldest first. */
  segments: Segment[];
  config?: OximeterConfig;
  diag?: DiagRun;
  logs: LogLine[];
  acks: Ack[];
  events: RawEvent[];
}

export interface StoredEvent {
  name: string;
  data: unknown;
  timestamp: string;
}

export type LiveMessage =
  | {
      kind: "snapshot";
      connected: boolean;
      controllable: boolean;
      latest: Record<string, StoredEvent>;
      history: StoredEvent[];
    }
  | ({ kind: "event" } & StoredEvent)
  | { kind: "connection"; connected: boolean };
