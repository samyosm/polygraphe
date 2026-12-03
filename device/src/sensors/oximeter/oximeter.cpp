// Pulse oximeter, with two photodiode boards read through two ADS1115.
//
// This file does NOT process anything: it runs the hardware and sends what it reads. The server
// computes the heart rate and the SpO2 (and everything else) from the raw samples, so that the
// algorithms can be improved, and old recordings re-analysed, without touching the board.
//
// Idle until the operator starts the sensors (core/Acquisition.h); then it calibrates (finds
// the LED currents: this is control, not analysis) and cycles: an IR and a red LED are lit one
// at a time in long blocks (the AC stage needs 1-3 s to settle after every switch), separated
// by short dark periods. Every sample read is sent, labelled with its block:
//   oximeter.raw      10 samples every 200 ms: block id, which LED was on (0 dark, 1 IR, 2 red,
//                     3 held by hand), whether the signal had settled, DC and AC volts of both
//                     photodiodes, their gains and the LED currents. Not stored by the board.
// and, for the website, which also controls the oximeter (commands below):
//   oximeter.state    what it is doing right now (idle, calibrating, measuring IR, ...), every s
//   oximeter.config   which board does what, gains, SpO2 line (editable, saved in flash)
//   oximeter.check, .matrix, .diag   results of the diagnosis (diag.cpp)
//   log               the lines it used to print on the serial port
// Commands (prefixed "oximeter."): calibrate, run, stop, hold {board, ma}, diagnose {tests},
// set_config {red_led, ir_led, red_pd, ir_pd, gain, spo2_a, spo2_b}, reset_config, refresh.
// Settings and wiring: OXIMETER_* in config.h. Hardware, circuit and findings: device/README.md.
//
// Threading: the measurement is a state machine sampled at 50 Hz with blocking I2C reads, so it
// runs in its own FreeRTOS task (started by start()). The task never touches the uplink: it
// posts events to a queue, which loop() empties on the Arduino loop's core, and the commands
// come the other way through a queue. Nothing else may use the I2C bus, GPIO 4, 16-19 or the
// ADS1115 without going through this file.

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
float darkDC[2] = {0.2, 0.2};
double drkSum[2];
float dcMax[2];
int n = 0, drkN = 0;
float settleBuf[2][25];
int sbI = 0, sbN = 0;
// Highest DC of each photodiode in the last IR / red block: what the LED current is adjusted by.
float blockMax[2][2];
uint32_t blk = 0;  // Identifies the block being measured: the server groups samples by it.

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
volatile bool abortFlag = false;
float lastDc[2], lastAc[2];
unsigned long lastState = 0;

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
    drkSum[i] = 0;
    dcMax[i] = 0;
  }
  blk++;
  if (p == P_IR) ledOn(cfg.irLed, LEVELS[lvl[0]]);
  else if (p == P_RED) ledOn(cfg.redLed, LEVELS[lvl[1]]);
  else allOff();
  nextTick = micros();
  publishState();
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
  float mx = fmaxf(blockMax[l][0], blockMax[l][1]);
  float net = fmaxf(blockMax[l][0] - darkDC[0], blockMax[l][1] - darkDC[1]);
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
// calibration and the measuring cycle
// ======================================================================
void beginCycle() {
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
      blk++;  // Not part of the cycle: its samples are a block of their own.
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
    case CmdType::Refresh:
      publishConfig();
      publishState();
      break;
  }
}

// ======================================================================
// raw samples: everything that is read is sent, nothing is analysed here
// ======================================================================
// Collects samples and sends them ten at a time (200 ms), as an event the server consumes.
void addRaw(const float dc[2], const float ac[2], int led, bool settled) {
  constexpr int BATCH = 10;
  static int count = 0;
  static float bdc[2][BATCH], bac[2][BATCH];
  static int16_t bph[BATCH], bst[BATCH];
  static uint32_t bblk[BATCH];
  static uint64_t t0 = 0;
  if (count == 0) t0 = platform::epochMillis();  // 0 until the clock is set: the server then
                                                 // dates the batch by its arrival
  for (int p = 0; p < 2; p++) {
    bdc[p][count] = dc[p];
    bac[p][count] = ac[p];
  }
  bph[count] = led;
  bst[count] = settled ? 1 : 0;
  bblk[count] = blk;
  if (++count < BATCH) return;
  count = 0;

  auto* d = new JsonDocument;
  JsonDocument& doc = *d;
  doc["t0"] = t0;
  doc["dt_ms"] = static_cast<int>(1000 / FS);
  JsonArray jb = doc["blk"].to<JsonArray>();
  JsonArray jp = doc["ph"].to<JsonArray>();
  JsonArray js = doc["st"].to<JsonArray>();
  for (int i = 0; i < BATCH; i++) {
    jb.add(bblk[i]);
    jp.add(bph[i]);
    js.add(bst[i]);
  }
  JsonArray jdc = doc["dc"].to<JsonArray>();
  JsonArray jac = doc["ac"].to<JsonArray>();
  for (int p = 0; p < 2; p++) {
    JsonArray a = jdc.add<JsonArray>();
    JsonArray b = jac.add<JsonArray>();
    for (int i = 0; i < BATCH; i++) {
      a.add(bdc[p][i]);
      b.add(bac[p][i]);
    }
  }
  // What the server needs to interpret them: the gain of each photodiode's AC amplifier, and
  // the current of each LED (the current at its lowest tells there is nothing in front of it).
  JsonArray gain = doc["gain"].to<JsonArray>();
  gain.add(cfg.gain[PD_BOARD[0]]);
  gain.add(cfg.gain[PD_BOARD[1]]);
  JsonArray ma = doc["ma"].to<JsonArray>();
  ma.add(LEVELS[lvl[0]]);
  ma.add(LEVELS[lvl[1]]);
  emit("oximeter.raw", d, Retain::None);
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
  float dc[2], ac[2];
  for (int p = 0; p < 2; p++) {
    dc[p] = rd(PD_BOARD[p], 0);
    ac[p] = rd(PD_BOARD[p], 1);
    lastDc[p] = dc[p];
    lastAc[p] = ac[p];
  }

  if (mode == Mode::Hold) {  // Held by hand: not part of the cycle, but the website may watch it.
    addRaw(dc, ac, 3, true);
    return;
  }
  addRaw(dc, ac, ph == P_IR ? 1 : ph == P_RED ? 2 : 0, measuring);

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

  for (int p = 0; p < 2; p++) dcMax[p] = fmaxf(dcMax[p], dc[p]);
  n++;
  if (n < (ph == P_RED ? N_RED : N_IR)) return;

  // The block is over. All that is decided here is the LED current of the next time: if the
  // photodiode saturated, lower it; if there was hardly any light, raise it. (Control, not
  // analysis: the server works out what the signal means.)
  const int led = ph == P_IR ? 0 : 1;
  for (int p = 0; p < 2; p++) blockMax[led][p] = dcMax[p];
  adjustCurrent(led);
  nextLed = ph == P_IR ? P_RED : P_IR;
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
    loadConfig();
    applyConfig();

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
};

REGISTER_SENSOR(OximeterSensor);

}  // namespace oxi

#endif
