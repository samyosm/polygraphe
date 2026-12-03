// Pulse oximeter (heart rate + SpO2), with two photodiode boards read through two ADS1115.
//
// Idle until the operator starts the sensors (core/Acquisition.h); then it calibrates and cycles.
// Measurements below are sent (and stored) only while recording; previewing only shows them live.
// A red and an IR LED are lit one at a time in long blocks (the AC stage needs 1-3 s to settle
// after every switch), and each block is analysed on the ESP32. About every 25 s this sends:
//   heart_rate       value (bpm), only when the block gave a trustworthy rate
//   spo2             value (%), ratio (R), only when trustworthy
//   oximeter_status  status, reason (text), hr_valid, spo2_valid: what to tell the user when
//                    there is no value (insert a finger, keep still, cover the sensor)
// and these events for the website, which also controls the oximeter (commands below):
//   oximeter.state    what it is doing right now (idle, calibrating, measuring IR, ...), every s
//   oximeter.result   the latest heart rate / SpO2 / status, live, recording or not
//   oximeter.config   which board does what, gains, SpO2 line (editable, saved in flash)
//   oximeter.check, .matrix, .diag   results of the diagnosis (diag.cpp)
//   oximeter.samples  live DC / AC / pulse of the two photodiodes, only while someone watches
//   log               the lines it used to print on the serial port
// Commands (prefixed "oximeter."): calibrate, run, stop, hold {board, ma}, diagnose {tests},
// set_config {red_led, ir_led, red_pd, ir_pd, gain, spo2_a, spo2_b}, reset_config, stream
// {enabled}, refresh.
// Settings and wiring: OXIMETER_* in config.h. Hardware, circuit and findings: device/README.md.
//
// Threading: the measurement is a state machine sampled at 50 Hz with blocking I2C reads, so it
// runs in its own FreeRTOS task (started by start()). The task never touches the uplink: it
// posts results and events to queues, which loop() empties on the Arduino loop's core, and the
// commands come the other way through a queue. Nothing else may use the I2C bus, GPIO 4, 16-19
// or the ADS1115 without going through this file.
//
// The algorithms, timings and thresholds were tuned on real data: change them with care.

#include "internal.h"

#if OXIMETER_ENABLED

#include <Adafruit_ADS1X15.h>
#include <Preferences.h>
#include <Wire.h>
#include <esp_arduino_version.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include <stdarg.h>

#include <algorithm>

#include "core/Acquisition.h"
#include "core/Sensor.h"

namespace oxi {

Config cfg;

// ================= fixed hardware constants =================
const char* PD_NAME[2] = {"red PD", "IR PD "};
int PD_BOARD[2] = {1, 3};  // [0] red PD, [1] IR PD: follows cfg
const uint8_t PIN_SET = OXIMETER_PIN_SET;  // LED current, shared by all boards
const uint8_t LED_PIN[5] = {0, OXIMETER_PIN_LED_1, OXIMETER_PIN_LED_2, OXIMETER_PIN_LED_3,
                            OXIMETER_PIN_LED_4};
const float VREF = 0.206;           // dark DC output of every board
const float FS = 50;                // samples per second
const int N_IR = 400, N_RED = 700;  // IR blocks 8 s, red blocks 14 s
const int NMAX = 700, TRIM = 25, LMAX = NMAX - 2 * TRIM;
const unsigned long DARK_MS = 600, SETTLE_MIN = 1500, SETTLE_MAX = 4500;

#if ESP_ARDUINO_VERSION_MAJOR >= 3
#define LEDC_INIT() ledcAttach(PIN_SET, 20000, 10)
#define SET_DUTY(d) ledcWrite(PIN_SET, d)
#else
#define LEDC_INIT()            \
  do {                         \
    ledcSetup(0, 20000, 10);   \
    ledcAttachPin(PIN_SET, 0); \
  } while (0)
#define SET_DUTY(d) ledcWrite(0, d)
#endif

Adafruit_ADS1115 adsA, adsB;
bool okA = false, okB = false;

// ---------------- measurement state ----------------
const int P_DARK = 0, P_IR = 1, P_RED = 2;
// Never below 1 mA: the driver is not linear there.
const float LEVELS[] = {37, 30, 22, 16, 12, 9, 6.5, 4.5, 3.2, 2.2, 1.5, 1.0};
const int NLEV = sizeof(LEVELS) / sizeof(float);
const char* LED_NAME[2] = {"IR ", "RED"};
int lvl[2] = {0, 0};  // current level index: [0] IR, [1] RED
int ph = P_DARK, nextLed = P_IR;
bool measuring = false;
unsigned long phStart = 0, nextTick = 0;
float darkDC[2] = {0.2, 0.2}, darkBeforeRed[2] = {0.2, 0.2};
float acBuf[2][NMAX];
double dcSum[2], drkSum[2];
float dcMax[2];
int n = 0, drkN = 0, railHits[2];
float settleBuf[2][25];
int sbI = 0, sbN = 0;
float rtS[2][2][4];  // live filter memory (the pulse shown on the website)

// code: 0 OK, 1 unsure/no clear rhythm, 2 pulse too small, 3 moving/spikes, 4 no light/backwards,
// 5 saturated, 6 too few samples
struct Sig {
  float dcNet, dcMax, bpm, bpmBeats, cv, frac, amp, pct, art;
  int beats;
  const char* st;
  int code;
  int agree;
};
Sig cur[2][2], irNow[2], irPrev[2], redRes[2];
bool havePrevIR = false, haveRed = false;
float redW[2][LMAX];
int redL[2];
float redWsum[2], redVar[2];
float hrHist[3];
int hrN = 0, hrI = 0;
float rHist[5];
int rN = 0, rI = 0;
float HPc[5], LPc[5];

// ---------------- what the oximeter is doing, for the website ----------------
enum class Mode : uint8_t { Starting, Idle, Calibrating, Cycle, Hold, Diagnosing, Fault };
Mode mode = Mode::Starting;
const char* modeName(Mode m) {
  switch (m) {
    case Mode::Starting: return "starting";
    case Mode::Idle: return "idle";
    case Mode::Calibrating: return "calibrating";
    case Mode::Cycle: return "cycle";
    case Mode::Hold: return "hold";
    case Mode::Diagnosing: return "diagnosing";
    case Mode::Fault: return "fault";
  }
  return "";
}
int holdBoard = 0;  // Hold: board whose LED is on (0: all off)
float holdMa = 5;
const char* calibStep = "";
struct DiagStep {
  uint32_t run;
  const char* test;
  int step, steps;
} diagStep = {0, "", 0, 0};
uint32_t diagRun = 0;
uint32_t streamUntil = 0;  // live samples are sent until this time (millis), 0: not streaming
volatile bool abortFlag = false;
float lastDc[2], lastAc[2];
unsigned long lastState = 0;

// What one result block tells the website. Plain data with literals only, so it can go through
// a queue by value.
struct Report {
  bool hrValid;
  float hr;
  bool spo2Valid;
  float spo2, ratio;
  const char* status;  // ok, warming_up, motion, room_light, saturated, no_finger, fault
  const char* reason;  // what to do, empty when ok
};
QueueHandle_t reports = nullptr;

struct OutEvent {
  const char* name;
  Retain retain;
  JsonDocument* data;
};
QueueHandle_t events = nullptr;

enum class CmdType : uint8_t {
  Calibrate,
  Run,
  Hold,
  Diagnose,
  SetConfig,
  ResetConfig,
  Stream,
  Refresh
};
struct Cmd {
  CmdType type;
  uint8_t board;
  bool flag;
  float ma;
  uint32_t mask;
  Config cfg;
};
QueueHandle_t commands = nullptr;

// Statuses from least to most urgent: the most urgent reason found in a block is reported.
const char* const SEVERITY[] = {"ok",        "warming_up", "motion", "room_light",
                                "saturated", "no_finger",  "fault"};
int severity(const char* status) {
  for (int i = 0; i < (int)(sizeof(SEVERITY) / sizeof(SEVERITY[0])); i++)
    if (!strcmp(SEVERITY[i], status)) return i;
  return 0;
}
void raise(Report& r, const char* status, const char* reason) {
  if (severity(status) > severity(r.status)) {
    r.status = status;
    r.reason = reason;
  }
}

// ======================================================================
// settings (defaults from config.h, then whatever was saved from the website)
// ======================================================================
Config defaults() {
  Config c{};
  c.redLed = OXIMETER_RED_LED_BOARD;
  c.irLed = OXIMETER_IR_LED_BOARD;
  c.redPd = OXIMETER_RED_PD_BOARD;
  c.irPd = OXIMETER_IR_PD_BOARD;
  const float gain[5] = OXIMETER_GAIN;
  memcpy(c.gain, gain, sizeof gain);
  c.spo2A = OXIMETER_SPO2_A;
  c.spo2B = OXIMETER_SPO2_B;
  return c;
}

// Why a configuration cannot be used, or nullptr.
const char* invalid(const Config& c) {
  for (uint8_t b : {c.redLed, c.irLed, c.redPd, c.irPd})
    if (b < 1 || b > 4) return "boards are numbered 1 to 4";
  if (c.redLed == c.irLed) return "the red and IR LEDs need different boards";
  for (int b = 1; b <= 4; b++)
    if (!(c.gain[b] >= 1 && c.gain[b] <= 1000)) return "gains must be between 1 and 1000";
  if (!(c.spo2A >= 50 && c.spo2A <= 150)) return "SpO2 A must be between 50 and 150";
  if (!(c.spo2B >= 1 && c.spo2B <= 100)) return "SpO2 B must be between 1 and 100";
  return nullptr;
}

// A copy the Arduino loop can read to validate commands while the task owns `cfg`.
Config shared;
portMUX_TYPE sharedLock = portMUX_INITIALIZER_UNLOCKED;
Config sharedConfig() {
  portENTER_CRITICAL(&sharedLock);
  Config c = shared;
  portEXIT_CRITICAL(&sharedLock);
  return c;
}
void applyConfig() {
  PD_BOARD[0] = cfg.redPd;
  PD_BOARD[1] = cfg.irPd;
  portENTER_CRITICAL(&sharedLock);
  shared = cfg;
  portEXIT_CRITICAL(&sharedLock);
}

struct Stored {
  uint8_t version;
  Config cfg;
};
void loadConfig() {
  cfg = defaults();
  Preferences prefs;
  if (!prefs.begin("oximeter", true)) return;
  Stored s;
  if (prefs.getBytes("cfg", &s, sizeof s) == sizeof s && s.version == 1 && !invalid(s.cfg))
    cfg = s.cfg;
  prefs.end();
}
void saveConfig() {
  Preferences prefs;
  if (!prefs.begin("oximeter", false)) return;
  Stored s{1, cfg};
  prefs.putBytes("cfg", &s, sizeof s);
  prefs.end();
}
void forgetConfig() {
  Preferences prefs;
  if (!prefs.begin("oximeter", false)) return;
  prefs.remove("cfg");
  prefs.end();
}

// ======================================================================
// reporting: everything goes through queues, the uplink lives on the other core
// ======================================================================
void emit(const char* name, JsonDocument* data, Retain retain) {
  OutEvent e{name, retain, data};
  if (!events || xQueueSend(events, &e, 0) != pdTRUE) delete data;  // Queue full: drop it.
}

void note(const char* fmt, ...) {
  char buf[256];
  va_list args;
  va_start(args, fmt);
  vsnprintf(buf, sizeof buf, fmt, args);
  va_end(args);
  for (char* line = strtok(buf, "\n"); line; line = strtok(nullptr, "\n")) {
    Serial.println(line);
    auto* d = new JsonDocument;
    const bool fail = strstr(line, "[FAIL");
    const bool warn = fail ? false : (strstr(line, "!!") || strstr(line, "[WARN"));
    (*d)["source"] = "oximeter";
    (*d)["level"] = fail ? "error" : warn ? "warn" : "info";
    (*d)["text"] = String(line);
    emit("log", d);
  }
}
void noteln(const char* line) { note("%s", line); }

void fillConfig(JsonObject o, const Config& c) {
  o["red_led"] = c.redLed;
  o["ir_led"] = c.irLed;
  o["red_pd"] = c.redPd;
  o["ir_pd"] = c.irPd;
  JsonArray gain = o["gain"].to<JsonArray>();
  for (int b = 1; b <= 4; b++) gain.add(c.gain[b]);
  o["spo2_a"] = c.spo2A;
  o["spo2_b"] = c.spo2B;
}
void publishConfig() {
  auto* d = new JsonDocument;
  fillConfig(d->to<JsonObject>(), cfg);
  fillConfig((*d)["defaults"].to<JsonObject>(), defaults());
  emit("oximeter.config", d, Retain::Latest);
}

bool pdsPresent();
void publishState() {
  lastState = millis();
  auto* d = new JsonDocument;
  JsonDocument& s = *d;
  s["mode"] = modeName(mode);
  int ledBoard = 0;
  float ledMa = 0;
  switch (mode) {
    case Mode::Cycle:
      s["phase"] = ph == P_DARK ? "dark" : ph == P_IR ? "ir" : "red";
      if (ph == P_DARK) {
        s["next"] = nextLed == P_IR ? "ir" : "red";
      } else {
        s["stage"] = measuring ? "measuring" : "settling";
        ledBoard = ph == P_IR ? cfg.irLed : cfg.redLed;
        ledMa = LEVELS[lvl[ph == P_IR ? 0 : 1]];
      }
      s["elapsed_ms"] = millis() - phStart;
      s["target_ms"] = ph == P_DARK ? DARK_MS
                       : measuring  ? (ph == P_RED ? N_RED : N_IR) * 1000 / (int)FS
                                    : SETTLE_MAX;
      if (measuring) {
        s["samples"] = n;
        s["target_samples"] = ph == P_RED ? N_RED : N_IR;
      }
      break;
    case Mode::Calibrating:
      s["step"] = calibStep;
      break;
    case Mode::Hold:
      s["board"] = holdBoard;
      ledBoard = holdBoard;
      ledMa = holdBoard ? holdMa : 0;
      break;
    case Mode::Diagnosing: {
      JsonObject diag = s["diag"].to<JsonObject>();
      diag["run"] = diagStep.run;
      diag["test"] = diagStep.test;
      diag["step"] = diagStep.step;
      diag["steps"] = diagStep.steps;
      break;
    }
    default:
      break;
  }
  s["led"] = ledBoard;
  s["ma"] = ledMa;
  s["ir_ma"] = LEVELS[lvl[0]];
  s["red_ma"] = LEVELS[lvl[1]];
  JsonArray dark = s["dark"].to<JsonArray>();
  JsonArray dc = s["dc"].to<JsonArray>();
  JsonArray ac = s["ac"].to<JsonArray>();
  for (int p = 0; p < 2; p++) {
    dark.add(darkDC[p]);
    dc.add(lastDc[p]);
    ac.add(lastAc[p]);
  }
  JsonObject adc = s["converters"].to<JsonObject>();
  adc["a"] = okA;
  adc["b"] = okB;
  s["stream"] = streamUntil != 0;
  emit("oximeter.state", d, Retain::Latest);
}
void maybePublishState() {
  if (millis() - lastState >= 1000) publishState();
}

void setDiagStep(uint32_t run, const char* test, int step, int steps) {
  diagStep = {run, test, step, steps};
  publishState();
}

// ======================================================================
// hardware
// ======================================================================
bool boardPresent(int board) { return board <= 2 ? okA : okB; }
bool pdsPresent() { return boardPresent(cfg.redPd) && boardPresent(cfg.irPd); }

bool probeConverters() {
  okA = adsA.begin(OXIMETER_ADS_A);
  okB = adsB.begin(OXIMETER_ADS_B);
  if (okA) {
    adsA.setGain(GAIN_ONE);
    adsA.setDataRate(RATE_ADS1115_860SPS);
  }
  if (okB) {
    adsB.setGain(GAIN_ONE);
    adsB.setDataRate(RATE_ADS1115_860SPS);
  }
  return okA && okB;
}

float rd(int board, int ac) {  // two conversions averaged
  if (!boardPresent(board)) return -1;
  Adafruit_ADS1115& a = (board <= 2) ? adsA : adsB;
  int ch = ((board - 1) % 2) * 2 + ac;
  return 0.5f * (a.computeVolts(a.readADC_SingleEnded(ch)) +
                 a.computeVolts(a.readADC_SingleEnded(ch)));
}
float rdAvg(int board, int ac, int k) {
  float s = 0;
  for (int i = 0; i < k; i++) s += rd(board, ac);
  return s / k;
}
void allOff() {
  for (int b = 1; b <= 4; b++) digitalWrite(LED_PIN[b], LOW);
}
void setCurrent(float ma) {
  SET_DUTY(constrain((int)((ma / 1000.0 * 22.0) / (3.3 * 0.25) * 1023), 0, 1023));
}
void ledOn(int board, float ma) {
  allOff();
  setCurrent(ma);
  if (board) digitalWrite(LED_PIN[board], HIGH);
}

bool aborted() { return abortFlag; }
bool pause(uint32_t ms) {
  const uint32_t end = millis() + ms;
  while (static_cast<int32_t>(millis() - end) < 0) {
    if (abortFlag) return false;
    maybePublishState();
    vTaskDelay(pdMS_TO_TICKS(5));
  }
  return !abortFlag;
}

void startPhase(int p) {
  ph = p;
  phStart = millis();
  measuring = false;
  n = 0;
  drkN = 0;
  sbI = 0;
  sbN = 0;
  for (int i = 0; i < 2; i++) {
    dcSum[i] = 0;
    drkSum[i] = 0;
    railHits[i] = 0;
    dcMax[i] = 0;
  }
  if (p == P_IR) ledOn(cfg.irLed, LEVELS[lvl[0]]);
  else if (p == P_RED) ledOn(cfg.redLed, LEVELS[lvl[1]]);
  else allOff();
  nextTick = micros();
  publishState();
}


// ======================================================================
// signal processing
// ======================================================================
void designBQ(float* c, float f0, bool hp) {  // 2nd-order Butterworth (RBJ cookbook)
  float w0 = 2 * PI * f0 / FS, cw = cos(w0), al = sin(w0) / (2 * 0.7071f), a0 = 1 + al;
  if (hp) {
    c[0] = (1 + cw) / 2 / a0;
    c[1] = -(1 + cw) / a0;
    c[2] = (1 + cw) / 2 / a0;
  } else {
    c[0] = (1 - cw) / 2 / a0;
    c[1] = (1 - cw) / a0;
    c[2] = (1 - cw) / 2 / a0;
  }
  c[3] = -2 * cw / a0;
  c[4] = (1 - al) / a0;
}
void runBQ(const float* c, float* x, int M, bool rev, bool hp) {
  int i = rev ? M - 1 : 0, st = rev ? -1 : 1;
  float x1 = x[i], x2 = x[i], y1 = hp ? 0 : x[i], y2 = y1;
  for (int k = 0; k < M; k++, i += st) {
    float xi = x[i], y = c[0] * xi + c[1] * x1 + c[2] * x2 - c[3] * y1 - c[4] * y2;
    x2 = x1;
    x1 = xi;
    y2 = y1;
    y1 = y;
    x[i] = y;
  }
}
float stepBQ(const float* c, float* s, float x) {
  float y = c[0] * x + c[1] * s[0] + c[2] * s[1] - c[3] * s[2] - c[4] * s[3];
  s[1] = s[0];
  s[0] = x;
  s[3] = s[2];
  s[2] = y;
  return y;
}
// band-pass 0.5-4 Hz forwards+backwards, drop edges, clip spikes, Hann window. Returns usable
// length.
int prep(int p, float* x, float* xw, float& wsum, float& var, float& art) {
  static float t[NMAX], s[NMAX];
  int M = n;
  if (M < 3 * TRIM) return 0;
  double m = 0;
  for (int i = 0; i < M; i++) m += acBuf[p][i];
  m /= M;
  for (int i = 0; i < M; i++) t[i] = acBuf[p][i] - m;
  runBQ(HPc, t, M, false, true);
  runBQ(LPc, t, M, false, false);
  runBQ(HPc, t, M, true, true);
  runBQ(LPc, t, M, true, false);
  int L = M - 2 * TRIM;
  for (int i = 0; i < L; i++) {
    x[i] = t[i + TRIM];
    s[i] = fabsf(x[i]);
  }
  std::sort(s, s + L);
  float lim = 5 * 1.4826f * s[L / 2] + 1e-4f;
  int bad = 0;
  for (int i = 0; i < L; i++)
    if (fabsf(x[i]) > lim) {
      x[i] = x[i] > 0 ? lim : -lim;
      bad++;
    }
  art = 100.0f * (bad + railHits[p]) / L;
  double v = 0;
  for (int i = 0; i < L; i++) v += x[i] * x[i];
  var = v / L;
  wsum = 0;
  for (int i = 0; i < L; i++) {
    float w = 0.5f - 0.5f * cos(2 * PI * i / (L - 1));
    xw[i] = x[i] * w;
    wsum += w;
  }
  return L;
}
float ampAt(const float* xw, int L, float wsum, float bpm) {  // amplitude at one frequency
  float w = 2 * PI * (bpm / 60) / FS, c = 2 * cos(w), s1 = 0, s2 = 0;
  for (int i = 0; i < L; i++) {
    float s = xw[i] + c * s1 - s2;
    s2 = s1;
    s1 = s;
  }
  float pw = s1 * s1 + s2 * s2 - c * s1 * s2;
  if (pw < 0) pw = 0;
  return 2 * sqrt(pw) / wsum;
}
float pulseAmp(const float* xw, int L, float wsum, float bpm) {
  float a1 = ampAt(xw, L, wsum, bpm), a2 = ampAt(xw, L, wsum, 2 * bpm);
  return sqrt(a1 * a1 + a2 * a2);
}
float fracAt(const float* xw, int L, float wsum, float var, float bpm) {
  float a1 = ampAt(xw, L, wsum, bpm), a2 = ampAt(xw, L, wsum, 2 * bpm);
  return var > 0 ? fminf(1.0f, (a1 * a1 + a2 * a2) / 2 / var) : 0;
}
// pulse vs typical level at other frequencies
float snrAt(const float* xw, int L, float wsum, float bpm) {
  float a1 = ampAt(xw, L, wsum, bpm), a2 = ampAt(xw, L, wsum, 2 * bpm);
  float sig = (a1 * a1 + a2 * a2) / 2;
  double nz = 0;
  int k = 0;
  for (float b = 45; b <= 200; b += 3) {
    if (fabsf(b - bpm) < 18 || fabsf(b - 2 * bpm) < 18 || fabsf(b - bpm / 2) < 9) continue;
    float a = ampAt(xw, L, wsum, b);
    nz += a * a;
    k++;
  }
  return (k && nz > 0) ? sig / (nz / k) : 0;
}
float specHR(const float* xw, int L, float wsum) {  // harmonic-sum spectrum, 40-200 BPM
  static float S[330];
  int K = 0, bk = 0;
  float best = -1;
  for (float b = 40; b <= 200.01f; b += 0.5f, K++) {
    float a1 = ampAt(xw, L, wsum, b), a2 = ampAt(xw, L, wsum, 2 * b);
    S[K] = a1 * a1 + 0.5f * a2 * a2;
    if (S[K] > best) {
      best = S[K];
      bk = K;
    }
  }
  float b = 40 + 0.5f * bk;
  if (bk > 0 && bk < K - 1) {
    float y0 = S[bk - 1], y1 = S[bk], y2 = S[bk + 1], d = y0 - 2 * y1 + y2;
    if (d < 0) b += 0.5f * 0.5f * (y0 - y2) / d;
  }
  return b;
}
float beatHR(const float* x, int L, float& cv, int& nb) {  // count individual beats (dips)
  static int idx[64];
  static float ibi[64], s[64];
  double v = 0;
  for (int i = 0; i < L; i++) v += x[i] * x[i];
  float sd = sqrt(v / L);
  const int REF = (int)(0.3f * FS);
  nb = 0;
  cv = 1;
  for (int i = 5; i < L - 5 && nb < 64; i++) {
    if (x[i] > -0.5f * sd) continue;
    bool mn = true;
    for (int k = 1; k <= 5; k++)
      if (x[i] > x[i - k] || x[i] > x[i + k]) {
        mn = false;
        break;
      }
    if (!mn) continue;
    if (nb && i - idx[nb - 1] < REF) {
      if (x[i] < x[idx[nb - 1]]) idx[nb - 1] = i;
      continue;
    }
    idx[nb++] = i;
  }
  if (nb < 4) return 0;
  int k = 0;
  for (int j = 1; j < nb; j++) ibi[k++] = (idx[j] - idx[j - 1]) / FS;
  memcpy(s, ibi, k * sizeof(float));
  std::sort(s, s + k);
  float med = s[k / 2];
  double sum = 0, sq = 0;
  int c = 0;
  for (int j = 0; j < k; j++)
    if (ibi[j] > 0.6f * med && ibi[j] < 1.6f * med) {
      sum += ibi[j];
      sq += ibi[j] * ibi[j];
      c++;
    }
  if (c < 3) return 0;
  float mean = sum / c;
  cv = sqrt(fmax(0.0, sq / c - mean * mean)) / mean;
  return 60.0f / med;
}

// ---------------- analysis of one block ----------------
void analyse(int led, int p) {  // led 0 = IR, 1 = RED -> fills cur[led][p]
  Sig& s = cur[led][p];
  s = {0, 0, 0, 0, 1, 0, 0, 0, 0, 0, "OK", 0, 1};
  float dcMean = n ? dcSum[p] / n : 0;
  s.dcMax = dcMax[p];
  s.dcNet = dcMean - darkDC[p];
  static float x[NMAX], xw[NMAX];
  float wsum, var, art;
  int L = prep(p, x, xw, wsum, var, art);
  if (L == 0) {
    s.st = "too few samples";
    s.code = 6;
    return;
  }
  s.art = art;
  s.bpm = specHR(xw, L, wsum);
  s.bpmBeats = beatHR(x, L, s.cv, s.beats);
  if (s.bpmBeats > 0 && s.cv < 0.2f) {  // octave cross-check with the beat count
    if (fabsf(s.bpm / 2 - s.bpmBeats) < 0.1f * s.bpmBeats) s.bpm /= 2;
    else if (fabsf(s.bpm * 2 - s.bpmBeats) < 0.1f * s.bpmBeats) s.bpm *= 2;
  }
  if (s.bpmBeats > 0 && fabsf(s.bpm - s.bpmBeats) > 0.15f * s.bpm) s.agree = 0;
  s.amp = pulseAmp(xw, L, wsum, s.bpm);
  s.frac = fracAt(xw, L, wsum, var, s.bpm);
  s.pct = s.dcNet > 0 ? s.amp / cfg.gain[PD_BOARD[p]] / s.dcNet * 100 : 0;
  if (led == 1) {
    memcpy(redW[p], xw, L * sizeof(float));
    redL[p] = L;
    redWsum[p] = wsum;
    redVar[p] = var;
  }
  if (s.dcMax > 3.0f) {
    s.st = "SATURATED";
    s.code = 5;
  } else if (dcMean < 0.05f) {
    s.st = "PHOTODIODE BACKWARDS (output stuck at 0 V)";
    s.code = 4;
  } else if (s.dcNet < 0.01f) {
    s.st = "NO LIGHT from this LED";
    s.code = 4;
  } else if (s.art > 15) {
    s.st = "MOVING / SPIKES";
    s.code = 3;
  } else if (s.amp < 0.001f) {
    s.st = "PULSE TOO SMALL";
    s.code = 2;
  } else if (s.frac < 0.35f) {
    s.st = "NO CLEAR RHYTHM";
    s.code = 1;
  } else if (!s.agree) {
    s.st = "UNSURE (spectrum and beat count disagree)";
    s.code = 1;
  }
}


// ======================================================================
// LED current
// ======================================================================
int pickLevel(int ledBoard, const char* name) {
  for (int i = 0; i < NLEV; i++) {
    ledOn(ledBoard, LEVELS[i]);
    if (!pause(150)) {
      allOff();
      return NLEV - 1;
    }
    float d0 = rdAvg(PD_BOARD[0], 0, 8), d1 = rdAvg(PD_BOARD[1], 0, 8);
    if (fmaxf(d0, d1) < 2.2f) {
      allOff();
      note("  %s LED -> %5.2f mA | light: %s %+.3f V, %s %+.3f V\n", name, LEVELS[i],
                    PD_NAME[0], d0 - darkDC[0], PD_NAME[1], d1 - darkDC[1]);
      if (fmaxf(d0 - darkDC[0], d1 - darkDC[1]) < 0.02f)
        note("  !! %s LED: almost no light reaches either photodiode (type 'diag')\n",
                      name);
      return i;
    }
  }
  allOff();
  note("  !! %s LED saturates even at 1 mA: no finger, or light leaks around it\n", name);
  return NLEV - 1;
}
void adjustCurrent(int l) {  // gentle steps toward ~2 V on the brightest photodiode
  float mx = fmaxf(cur[l][0].dcMax, cur[l][1].dcMax);
  float net = fmaxf(cur[l][0].dcMax - darkDC[0], cur[l][1].dcMax - darkDC[1]);
  float now = LEVELS[lvl[l]], target;
  if (mx > 2.9f) target = now / 2.5f;
  else if (mx < 1.0f && net > 0.005f) target = now * fminf(4.0f, 1.8f / net);
  else if (mx < 1.0f) target = now * 4;
  else return;
  int old = lvl[l], i = 0;
  while (i < NLEV - 1 && LEVELS[i] > target) i++;
  lvl[l] = i;
  if (lvl[l] != old)
    note("  (%s LED current %.2f -> %.2f mA)\n", LED_NAME[l], LEVELS[old], LEVELS[lvl[l]]);
}
void darkWarnings() {
  for (int p = 0; p < 2; p++) {
    if (darkDC[p] < 0.15)
      note("  !! %s (board %d) dark %.3f V: below Vref -> photodiode BACKWARDS\n",
                    PD_NAME[p], PD_BOARD[p], darkDC[p]);
    else if (darkDC[p] > 0.40)
      note("  !! %s (board %d) dark %.3f V: ROOM LIGHT adds %.2f V -> cover the sensor\n",
                    PD_NAME[p], PD_BOARD[p], darkDC[p], darkDC[p] - VREF);
  }
}


// ======================================================================
// the result block
// ======================================================================
float median(const float* a, int k) {
  float t[8];
  for (int i = 0; i < k; i++) t[i] = a[i];
  std::sort(t, t + k);
  return t[k / 2];
}
void sigLine(int p, bool red) {
  Sig& s = red ? redRes[p] : irNow[p];
  note(
      "   %s LED: light %.3f V | pulse %6.1f mV (%.3f%%) | HR spectrum %5.1f, beats %5.1f (%d "
      "beats, +-%.0f%%) | rhythm %.2f | spikes %.0f%% | %s\n",
      red ? "RED" : "IR ", s.dcNet, s.amp * 1000, s.pct, s.bpm, s.bpmBeats, s.beats, s.cv * 100,
      s.frac, s.art, s.st);
}

// Prints the result block (as the standalone sketch did) and returns what the website gets.
Report report() {
  Report out = {false, 0, false, 0, 0, "ok", ""};
  noteln("===================================================================");
  note("LED current: IR %.2f mA, RED %.2f mA\n", LEVELS[lvl[0]], LEVELS[lvl[1]]);
  darkWarnings();
  for (int p = 0; p < 2; p++) {
    if (darkDC[p] < 0.15) raise(out, "fault", "photodiode backwards or faulty (dark level too low)");
    else if (darkDC[p] > 0.40)
      raise(out, "room_light", "room light reaches the sensor: cover it");
  }
  if (LEVELS[lvl[0]] <= 1.0f && fmaxf(irNow[0].dcMax, irNow[1].dcMax) > 2.0f) {
    noteln(">>> NO FINGER? IR light passes almost freely - insert a finger");
    raise(out, "no_finger", "IR light passes almost freely: insert a finger");
  }
  for (int p = 0; p < 2; p++) {
    note("%s (board %d)  (dark %.3f V)\n", PD_NAME[p], PD_BOARD[p], darkDC[p]);
    sigLine(p, false);
    if (haveRed) sigLine(p, true);
  }

  // heart rate: clean rhythm on which both methods agree, smoothed over the last 3
  int b = -1;
  float bf = 0;
  for (int p = 0; p < 2; p++)
    if (irNow[p].frac >= 0.35f && irNow[p].agree && irNow[p].art <= 15 && irNow[p].dcMax <= 3.0f &&
        irNow[p].frac > bf) {
      bf = irNow[p].frac;
      b = p;
    }
  if (b >= 0) {
    hrHist[hrI] = irNow[b].bpm;
    hrI = (hrI + 1) % 3;
    if (hrN < 3) hrN++;
    out.hrValid = true;
    out.hr = median(hrHist, hrN);
    note(
        ">>> HEART RATE %.0f BPM  (this block %.1f from %s, beat count %.1f; median of last %d)\n",
        out.hr, irNow[b].bpm, PD_NAME[b], irNow[b].bpmBeats, hrN);
  } else {
    noteln(">>> HEART RATE: ---  (IR pulse not clean on either photodiode; see reasons above)");
    for (int p = 0; p < 2; p++) {
      if (irNow[p].code == 5) raise(out, "saturated", "IR photodiode saturated: finger moved or too much light");
      else if (irNow[p].code == 4) raise(out, "fault", "no IR light reaches the photodiode: check the finger position and wiring");
      else if (irNow[p].code == 3) raise(out, "motion", "finger moving: keep still");
    }
    raise(out, "motion", "IR pulse not clean: keep still and cover the sensor");
  }

  // SpO2: red block compared with the IR blocks before and after it, on the photodiode that
  // sees red
  if (!haveRed || !havePrevIR) {
    noteln(">>> SpO2: waiting for a full IR -> RED -> IR sequence");
    raise(out, "warming_up", "waiting for a full IR-red-IR sequence");
  } else {
    // red light level: subtract the AVERAGE of the dark readings taken just before and just
    // after the red block
    float redNet[2], darkChange[2];
    for (int p = 0; p < 2; p++) {
      float raw = redRes[p].dcNet + darkBeforeRed[p];
      redNet[p] = raw - 0.5f * (darkBeforeRed[p] + darkDC[p]);
      darkChange[p] = darkDC[p] - darkBeforeRed[p];
    }
    int sp = redNet[0] >= redNet[1] ? 0 : 1;
    Sig &a = irPrev[sp], &c = irNow[sp], &r = redRes[sp];
    const char* why = nullptr;
    const char* whyStatus = "motion";
    const char* whyHint = "";
    if (redNet[sp] < 0.02f) {
      why = "no photodiode sees the red LED (backwards, or not facing it - type 'diag')";
      whyStatus = "fault";
      whyHint = "no red light reaches the photodiode: check the red LED and its aim";
    } else if (r.code >= 3) {
      why = r.st;
      whyStatus = r.code == 5 ? "saturated" : r.code == 4 ? "fault" : "motion";
      whyHint = r.code == 5   ? "red photodiode saturated: finger moved or too much light"
                : r.code == 4 ? "no red light reaches the photodiode: check the red LED and its aim"
                              : "finger moving during the red block: keep still";
    } else if (fabsf(darkChange[sp]) > 0.03f) {
      why = "room light changed during the red block - cover the sensor better";
      whyStatus = "room_light";
      whyHint = "room light changed during the measurement: cover the sensor better";
    } else if (a.code != 0 || c.code != 0) {
      why = "IR pulse on that photodiode not clean before AND after the red block";
      whyHint = "IR pulse not clean around the red block: keep still";
    } else if (fabsf(a.bpm - c.bpm) > 0.12f * c.bpm) {
      why = "heart rate changed between the two IR blocks";
      whyHint = "heart rate changed during the measurement: keep still";
    }
    if (why) {
      note(">>> SpO2: ---  (%s: %s)\n", PD_NAME[sp], why);
      raise(out, whyStatus, whyHint);
    } else {
      float bpm = 0.5f * (a.bpm + c.bpm);
      float ra = pulseAmp(redW[sp], redL[sp], redWsum[sp], bpm);
      float rf = fracAt(redW[sp], redL[sp], redWsum[sp], redVar[sp], bpm);
      float rs = snrAt(redW[sp], redL[sp], redWsum[sp], bpm);
      float rp = ra / cfg.gain[PD_BOARD[sp]] / redNet[sp] * 100;
      float ip = 0.5f * (a.pct + c.pct);
      note(
          "    red: light %.3f V (dark drift %+.0f mV) | pulse at %.1f BPM: %.1f mV (%.3f%%) | "
          "%.1fx above background (need 4x) | share %.0f%% | IR %.3f%%\n",
          redNet[sp], darkChange[sp] * 1000, bpm, ra * 1000, rp, rs, rf * 100, ip);
      if (rs < 4.0f) {
        noteln(
            ">>> SpO2: ---  (red pulse not clearly above the background: block room light, keep "
            "still)");
        raise(out, "room_light", "red pulse too weak: block room light and keep still");
      } else {
        float R = rp / ip;
        rHist[rI] = R;
        rI = (rI + 1) % 5;
        if (rN < 5) rN++;
        float Rm = median(rHist, rN);
        out.spo2Valid = true;
        out.spo2 = constrain(cfg.spo2A - cfg.spo2B * Rm, 0.0f, 100.0f);
        out.ratio = Rm;
        note(">>> SpO2 %.0f %%  (R now %.3f, median of last %d: %.3f)", out.spo2, R, rN, Rm);
      }
    }
  }
  // With no finger, or a fault, a "rate" is only noise: report nothing rather than garbage.
  if (severity(out.status) >= severity("no_finger")) {
    if (out.hrValid || out.spo2Valid)
      noteln(">>> (no finger or fault: the values above are not reported)");
    out.hrValid = false;
    out.spo2Valid = false;
  }
  noteln("===================================================================\n");
  return out;
}

// ======================================================================
// calibration and the measuring cycle
// ======================================================================
void beginCycle() {
  havePrevIR = haveRed = false;
  hrN = hrI = rN = rI = 0;
  nextLed = P_IR;
  mode = Mode::Cycle;
  startPhase(P_DARK);
}

// After anything that interrupts the cycle (calibration, a test): measuring again if the operator
// has the sensors on, otherwise back to idle with the LEDs off.
void resume() {
  if (Acquisition::active()) {
    beginCycle();
  } else {
    allOff();
    mode = Mode::Idle;
    publishState();
  }
}

// The photodiodes this configuration needs are not answering: nothing can be measured, but the
// diagnosis and the settings still work, to find out why.
bool requirePhotodiodes() {
  if (pdsPresent()) return true;
  allOff();
  mode = Mode::Fault;
  note("  !! ADS1115 for board %d / %d not answering: nothing to measure (run the diagnosis)",
       cfg.redPd, cfg.irPd);
  publishState();
  return false;
}

void calibrate() {
  if (!requirePhotodiodes()) return;
  mode = Mode::Calibrating;
  calibStep = "dark";
  publishState();
  noteln("=== CALIBRATION - finger in, sensor covered, keep still ===");
  allOff();
  if (!pause(400)) return;
  for (int p = 0; p < 2; p++) {
    darkDC[p] = rdAvg(PD_BOARD[p], 0, 16);
    note("  %s (board %d) dark DC %.3f V", PD_NAME[p], PD_BOARD[p], darkDC[p]);
  }
  darkWarnings();
  calibStep = "ir";
  publishState();
  lvl[0] = pickLevel(cfg.irLed, "IR ");
  if (aborted()) return;
  calibStep = "red";
  publishState();
  lvl[1] = pickLevel(cfg.redLed, "RED");
  if (aborted()) return;
  noteln("  Sequence: dark -> IR (8 s) -> dark -> RED (14 s) -> dark -> IR ... ; a result after "
         "every IR block.");
  resume();
}

// ======================================================================
// commands, run by the task
// ======================================================================
void handle(const Cmd& c) {
  switch (c.type) {
    case CmdType::Calibrate:
      calibrate();
      break;
    case CmdType::Run:
      if (requirePhotodiodes()) resume();
      break;
    case CmdType::Hold:
      holdBoard = c.board;
      holdMa = c.ma;
      mode = Mode::Hold;
      allOff();
      if (holdBoard) {
        ledOn(holdBoard, holdMa);
        note("Holding the LED of board %d on at %.1f mA", holdBoard, holdMa);
      } else {
        noteln("All LEDs off");
      }
      publishState();
      break;
    case CmdType::Diagnose: {
      const bool wasFault = mode == Mode::Fault;
      mode = Mode::Diagnosing;
      diagStep = {++diagRun, "", 0, 0};
      publishState();
      runDiagnosis(c.mask, diagRun);
      allOff();
      if (aborted()) {  // The command that stopped it is next.
        mode = Mode::Hold;
        holdBoard = 0;
      } else if (wasFault) {
        calibrate();  // It may have been fixed: start over.
      } else if (requirePhotodiodes()) {
        resume();
      }
      publishState();
      break;
    }
    case CmdType::SetConfig:
      cfg = c.cfg;
      applyConfig();
      saveConfig();
      note("Settings saved: red LED board %d, IR LED board %d, red PD board %d, IR PD board %d",
           cfg.redLed, cfg.irLed, cfg.redPd, cfg.irPd);
      publishConfig();
      calibrate();  // The boards changed: levels and darkness must be measured again.
      break;
    case CmdType::ResetConfig:
      forgetConfig();
      cfg = defaults();
      applyConfig();
      noteln("Settings reset to the defaults");
      publishConfig();
      calibrate();
      break;
    case CmdType::Stream:
      streamUntil = c.flag ? millis() + 60000 : 0;
      if (c.flag && streamUntil == 0) streamUntil = 1;
      break;
    case CmdType::Refresh:
      publishConfig();
      publishState();
      break;
  }
}

// ======================================================================
// live samples, for the website's monitoring chart
// ======================================================================
void addSample(const float dc[2], const float ac[2], const float pf[2], int led) {
  constexpr int BATCH = 10;  // 200 ms of samples per event
  static int count = 0;
  static float bdc[2][BATCH], bac[2][BATCH], bpf[2][BATCH];
  static int8_t bled[BATCH];
  if (streamUntil == 0 || static_cast<int32_t>(millis() - streamUntil) > 0) {
    streamUntil = 0;
    count = 0;
    return;
  }
  for (int p = 0; p < 2; p++) {
    bdc[p][count] = dc[p];
    bac[p][count] = ac[p];
    bpf[p][count] = pf[p];
  }
  bled[count] = led;
  if (++count < BATCH) return;
  count = 0;
  auto* d = new JsonDocument;
  (*d)["dt_ms"] = static_cast<int>(1000 / FS);
  JsonArray l = (*d)["led"].to<JsonArray>();
  for (int i = 0; i < BATCH; i++) l.add(bled[i]);
  const char* names[3] = {"dc", "ac", "pulse"};
  float* series[3] = {&bdc[0][0], &bac[0][0], &bpf[0][0]};
  for (int k = 0; k < 3; k++) {
    JsonArray both = (*d)[names[k]].to<JsonArray>();
    for (int p = 0; p < 2; p++) {
      JsonArray one = both.add<JsonArray>();
      for (int i = 0; i < BATCH; i++) one.add(series[k][p * BATCH + i]);
    }
  }
  emit("oximeter.samples", d, Retain::None);
}

// ======================================================================
// one pass of the measurement (the standalone sketch's loop())
// ======================================================================
void step() {
  Cmd c;
  while (xQueueReceive(commands, &c, 0) == pdTRUE) {
    abortFlag = false;
    handle(c);
  }
  maybePublishState();

  // The operator turns the sensors on and off (see core/Acquisition.h).
  const bool active = Acquisition::active();
  if (active && mode == Mode::Idle) {
    note("Sensors started: calibrating first (finger in, keep still)");
    calibrate();  // Ends in the cycle by itself, or in Fault if the photodiodes do not answer.
  } else if (!active && mode == Mode::Cycle) {
    allOff();
    mode = Mode::Idle;
    noteln("Sensors stopped");
    publishState();
  }

  if ((mode != Mode::Cycle && mode != Mode::Hold) || !pdsPresent()) return;
  if (static_cast<long>(micros() - nextTick) < 0) return;
  nextTick += static_cast<unsigned long>(1e6 / FS);

  unsigned long t = millis() - phStart;
  float dc[2], ac[2], pf[2];
  for (int p = 0; p < 2; p++) {
    dc[p] = rd(PD_BOARD[p], 0);
    ac[p] = rd(PD_BOARD[p], 1);
    pf[p] = stepBQ(LPc, rtS[p][1], stepBQ(HPc, rtS[p][0], ac[p] - 1.65f));  // live 0.5-4 Hz pulse
    lastDc[p] = dc[p];
    lastAc[p] = ac[p];
  }

  if (mode == Mode::Hold) {
    const int led = holdBoard == 0 ? 0 : holdBoard == cfg.irLed ? 1 : holdBoard == cfg.redLed ? 2 : 3;
    addSample(dc, ac, pf, led);
    return;
  }
  addSample(dc, ac, pf, ph == P_IR ? 1 : ph == P_RED ? 2 : 0);

  if (ph == P_DARK) {  // dark reading right before EVERY LED block
    if (t > 200) {
      for (int p = 0; p < 2; p++) drkSum[p] += dc[p];
      drkN++;
    }
    if (t >= DARK_MS) {
      if (drkN)
        for (int p = 0; p < 2; p++) darkDC[p] = drkSum[p] / drkN;
      startPhase(nextLed);
    }
    return;
  }

  if (!measuring) {  // wait until the AC outputs have calmed down
    for (int p = 0; p < 2; p++) settleBuf[p][sbI] = ac[p];
    sbI = (sbI + 1) % 25;
    if (sbN < 25) sbN++;
    bool calm = (sbN == 25);
    for (int p = 0; p < 2 && calm; p++) {
      float lo = 9, hi = -9;
      for (int k = 0; k < 25; k++) {
        lo = fminf(lo, settleBuf[p][k]);
        hi = fmaxf(hi, settleBuf[p][k]);
      }
      if (lo < 0.35f || hi > 2.95f || hi - lo > 0.5f) calm = false;
    }
    if ((t >= SETTLE_MIN && calm) || t >= SETTLE_MAX) {
      measuring = true;
      publishState();
    }
    return;
  }

  for (int p = 0; p < 2; p++) {
    acBuf[p][n] = ac[p];
    dcSum[p] += dc[p];
    dcMax[p] = fmaxf(dcMax[p], dc[p]);
    if (ac[p] < 0.05f || ac[p] > 3.25f) railHits[p]++;
  }
  n++;
  if (n < (ph == P_RED ? N_RED : N_IR)) return;

  if (ph == P_IR) {
    for (int p = 0; p < 2; p++) {
      analyse(0, p);
      irNow[p] = cur[0][p];
    }
    adjustCurrent(0);
    const Report result = report();
    // Full queue (the loop is not draining it): the oldest result is more useful, drop this one.
    xQueueSend(reports, &result, 0);
    for (int p = 0; p < 2; p++) irPrev[p] = irNow[p];
    havePrevIR = true;
    haveRed = false;
    nextLed = P_RED;
  } else {
    for (int p = 0; p < 2; p++) {
      analyse(1, p);
      redRes[p] = cur[1][p];
      darkBeforeRed[p] = darkDC[p];
    }
    adjustCurrent(1);
    haveRed = true;
    nextLed = P_IR;
  }
  startPhase(P_DARK);
}

void measurementTask(void*) {
  // Nothing is measured, nor lit, until the operator starts the sensors.
  mode = Mode::Idle;
  publishConfig();
  publishState();
  for (;;) {
    step();
    vTaskDelay(1);  // Yields, and keeps the idle task (and its watchdog) running.
  }
}

// ======================================================================
// the sensor: starts the task, forwards its results and events to the uplink, and turns the
// website's commands into queue entries for the task
// ======================================================================
class OximeterSensor : public Sensor {
 public:
  OximeterSensor() : Sensor("oximeter") {}

  bool start() override {
    for (int b = 1; b <= 4; b++) {
      pinMode(LED_PIN[b], OUTPUT);
      digitalWrite(LED_PIN[b], LOW);
    }
    LEDC_INIT();
    Wire.begin(OXIMETER_PIN_SDA, OXIMETER_PIN_SCL);
    Wire.setClock(400000);
    probeConverters();
    // Not a reason to give up: the website's diagnosis is how one finds out what is wrong.
    if (!okA || !okB) {
      LOG("Oximeter: ADS1115 %s not found (SDA %d, SCL %d)",
          !okA && !okB ? "A (0x48) and B (0x4A)" : !okA ? "A (0x48)" : "B (0x4A)",
          OXIMETER_PIN_SDA, OXIMETER_PIN_SCL);
    }
    designBQ(HPc, 0.5, true);
    designBQ(LPc, 4.0, false);
    loadConfig();
    applyConfig();

    reports = xQueueCreate(8, sizeof(Report));
    events = xQueueCreate(64, sizeof(OutEvent));
    commands = xQueueCreate(8, sizeof(Cmd));
    const BaseType_t created = xTaskCreatePinnedToCore(
        measurementTask, "oximeter", OXIMETER_TASK_STACK, nullptr, OXIMETER_TASK_PRIORITY, nullptr,
        portNUM_PROCESSORS > 1 ? OXIMETER_TASK_CORE : tskNO_AFFINITY);
    if (created != pdPASS) {
      LOG("Oximeter: cannot create its task, disabled");
      return false;
    }
    LOG("Oximeter: started (controlled from the website)");
    return true;
  }

  void loop(Reporter& out) override {
    Report r;
    while (xQueueReceive(reports, &r, 0) == pdTRUE) {
      publishResult(out, r);
      if (Acquisition::recording()) send(out, r);  // Stored only while recording.
    }
    OutEvent e;
    while (xQueueReceive(events, &e, 0) == pdTRUE) {
      out.event(e.name, *e.data, e.retain);
      delete e.data;
    }
  }

  void connected(Reporter&) override {
    Cmd c{};
    c.type = CmdType::Refresh;
    xQueueSend(commands, &c, 0);
  }

  bool command(const char* name, JsonObjectConst args, String& error) override {
    if (strncmp(name, "oximeter.", 9) != 0) return false;
    const char* what = name + 9;
    Cmd c{};

    if (!strcmp(what, "calibrate")) {
      c.type = CmdType::Calibrate;
    } else if (!strcmp(what, "run")) {
      c.type = CmdType::Run;
    } else if (!strcmp(what, "stop")) {
      abortFlag = true;  // Interrupts a diagnosis or a calibration at its next step.
      c.type = CmdType::Hold;
      c.board = 0;
    } else if (!strcmp(what, "hold")) {
      c.type = CmdType::Hold;
      const int board = args["board"] | -1;
      c.ma = args["ma"] | 5.0f;
      if (board < 0 || board > 4) return fail(error, "board must be 0 (off) to 4");
      if (!(c.ma >= 1 && c.ma <= 37)) return fail(error, "ma must be between 1 and 37");
      c.board = board;
    } else if (!strcmp(what, "diagnose")) {
      c.type = CmdType::Diagnose;
      if (!parseTests(args["tests"], c.mask, error)) return true;
    } else if (!strcmp(what, "set_config")) {
      c.type = CmdType::SetConfig;
      c.cfg = sharedConfig();
      if (!parseConfig(args, c.cfg, error)) return true;
    } else if (!strcmp(what, "reset_config")) {
      c.type = CmdType::ResetConfig;
    } else if (!strcmp(what, "stream")) {
      c.type = CmdType::Stream;
      c.flag = args["enabled"] | true;
    } else if (!strcmp(what, "refresh")) {
      c.type = CmdType::Refresh;
    } else {
      return false;
    }

    if (xQueueSend(commands, &c, 0) != pdTRUE) {
      if (!strcmp(what, "stop")) abortFlag = false;
      error = "busy, try again";
    }
    return true;
  }

 private:
  static bool fail(String& error, const char* why) {
    error = why;
    return true;
  }

  static bool parseTests(JsonVariantConst tests, uint32_t& mask, String& error) {
    mask = 0;
    if (tests.isNull()) {
      mask = TEST_ALL;
      return true;
    }
    for (JsonVariantConst t : tests.as<JsonArrayConst>()) {
      const char* name = t | "";
      if (!strcmp(name, "all")) mask |= TEST_ALL;
      else if (!strcmp(name, "converters")) mask |= TEST_CONVERTERS;
      else if (!strcmp(name, "dark")) mask |= TEST_DARK;
      else if (!strcmp(name, "leds")) mask |= TEST_LEDS;
      else if (!strcmp(name, "ac")) mask |= TEST_AC;
      else if (!strcmp(name, "light")) mask |= TEST_LIGHT;
      else {
        error = String("unknown test: ") + name;
        return false;
      }
    }
    if (!mask) error = "no test selected";
    return mask != 0;
  }

  // Fields that are present replace the current ones.
  static bool parseConfig(JsonObjectConst args, Config& c, String& error) {
    auto board = [&](const char* key, uint8_t& field) {
      if (!args[key].isNull()) field = args[key] | 0;
    };
    board("red_led", c.redLed);
    board("ir_led", c.irLed);
    board("red_pd", c.redPd);
    board("ir_pd", c.irPd);
    if (!args["gain"].isNull()) {
      JsonArrayConst gain = args["gain"];
      if (gain.size() != 4) {
        error = "gain needs four values, one per board";
        return false;
      }
      for (int b = 1; b <= 4; b++) c.gain[b] = gain[b - 1] | 0.0f;
    }
    if (!args["spo2_a"].isNull()) c.spo2A = args["spo2_a"] | 0.0f;
    if (!args["spo2_b"].isNull()) c.spo2B = args["spo2_b"] | 0.0f;
    if (const char* why = invalid(c)) {
      error = why;
      return false;
    }
    return true;
  }

  // What the oximeter sees, live for the website, whether or not it is recording: this is how
  // the operator checks the finger before starting.
  static void publishResult(Reporter& out, const Report& r) {
    JsonDocument doc;
    doc["status"] = r.status;
    doc["reason"] = r.reason;
    doc["hr_valid"] = r.hrValid;
    doc["spo2_valid"] = r.spo2Valid;
    if (r.hrValid) doc["hr"] = r.hr;
    if (r.spo2Valid) {
      doc["spo2"] = r.spo2;
      doc["ratio"] = r.ratio;
    }
    doc["recording"] = Acquisition::recording();
    out.event("oximeter.result", doc, Retain::Latest);
  }

  static void send(Reporter& out, const Report& r) {
    if (r.hrValid) out.send(Measurement("heart_rate").set("value", r.hr).tag("sensor", "oximeter"));
    if (r.spo2Valid)
      out.send(Measurement("spo2")
                   .set("value", r.spo2)
                   .set("ratio", r.ratio)
                   .tag("sensor", "oximeter"));
    out.send(Measurement("oximeter_status")
                 .set("status", r.status)
                 .set("reason", r.reason)
                 .set("hr_valid", r.hrValid)
                 .set("spo2_valid", r.spo2Valid)
                 .tag("sensor", "oximeter"));
  }
};

REGISTER_SENSOR(OximeterSensor);

}  // namespace oxi

#endif
