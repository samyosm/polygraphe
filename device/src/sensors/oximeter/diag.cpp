// The oximeter's diagnosis, started from the website. Each test reports checks, one event each
// (status ok / warn / fail / info), so the website shows progress and every verdict.
//
// The idea is to find out what works by making the hardware answer itself:
//   - an LED works if turning it on changes the reading of some photodiode,
//   - a photodiode works if some light (an LED, or yours) makes it react,
// and since both are unknown at once, every LED is tried against every photodiode (a 4 x 4
// matrix): a LED nobody sees while others are seen is the faulty one, a photodiode that sees
// nothing while others see LEDs is the faulty one.
//
// Boards the configuration does not use are tested too, but their problems are only
// informational: a spare board may well be unpopulated.

#include "internal.h"

#if OXIMETER_ENABLED

#include <stdarg.h>

namespace oxi {
namespace {

constexpr int BOARDS = 4;
const float TEST_MA[3] = {2, 8, 30};

struct Totals {
  int ok, warn, fail, info;
} totals;
uint32_t run = 0;
int doneSteps = 0, allSteps = 0;

String format(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
String format(const char* fmt, ...) {
  char buf[200];
  va_list args;
  va_start(args, fmt);
  vsnprintf(buf, sizeof buf, fmt, args);
  va_end(args);
  return String(buf);
}

bool ledUsed(int b) { return b == cfg.redLed || b == cfg.irLed; }
bool pdUsed(int b) { return b == cfg.redPd || b == cfg.irPd; }

// One verdict. `status` is "ok", "warn", "fail" or "info".
void check(const char* test, const char* status, const String& title, const String& detail) {
  if (!strcmp(status, "ok")) totals.ok++;
  else if (!strcmp(status, "warn")) totals.warn++;
  else if (!strcmp(status, "fail")) totals.fail++;
  else totals.info++;
  auto* d = new JsonDocument;
  (*d)["run"] = run;
  (*d)["test"] = test;
  (*d)["status"] = status;
  (*d)["title"] = title;
  (*d)["detail"] = detail;
  emit("oximeter.check", d);

  char label[8];
  snprintf(label, sizeof label, "%s", status);
  for (char* c = label; *c; c++) *c = toupper(*c);
  note("  [%-4s] %s: %s", label, title.c_str(), detail.c_str());
}

// Progress shown while a test runs. `fraction` of the whole diagnosis is done after each step.
void advance(const char* test) { setDiagStep(run, test, ++doneSteps, allSteps); }

// ---------------------------------------------------------------------------------------------
// converters
// ---------------------------------------------------------------------------------------------
void testConverters() {
  advance("converters");
  probeConverters();
  const char* hint = "check SDA (GPIO 21), SCL (GPIO 22), 3.3 V, GND, and the ADDR pin";
  if (okA) check("converters", "ok", "ADS1115 A (0x48)", "answers: reads boards 1 and 2");
  else check("converters", "fail", "ADS1115 A (0x48)", String("not found: ") + hint);
  if (okB) check("converters", "ok", "ADS1115 B (0x4A)", "answers: reads boards 3 and 4");
  else check("converters", "fail", "ADS1115 B (0x4A)", String("not found: ") + hint);
}

// ---------------------------------------------------------------------------------------------
// dark: every photodiode board with all the LEDs off
// ---------------------------------------------------------------------------------------------
bool testDark() {
  advance("dark");
  allOff();
  if (!pause(3500)) return false;  // The AC stages need this long to settle after a light.

  float sum[BOARDS + 1][2] = {}, sq[BOARDS + 1][2] = {};
  int count = 0;
  const uint32_t end = millis() + 2000;
  while (static_cast<int32_t>(millis() - end) < 0) {
    for (int b = 1; b <= BOARDS; b++) {
      if (!boardPresent(b)) continue;
      for (int a = 0; a < 2; a++) {
        const float v = rd(b, a);
        sum[b][a] += v;
        sq[b][a] += v * v;
      }
    }
    count++;
    if (!pause(1)) return false;
  }

  for (int b = 1; b <= BOARDS; b++) {
    const bool used = pdUsed(b);
    const char* bad = used ? "fail" : "info";
    const char* soft = used ? "warn" : "info";
    const String title = format("Board %d receiver, in the dark%s", b, used ? "" : " (not used)");
    if (!boardPresent(b)) {
      check("dark", bad, title, "its ADS1115 does not answer");
      continue;
    }
    const float dc = sum[b][0] / count;
    const float ac = sum[b][1] / count;
    const float acSd = sqrtf(fmaxf(0, sq[b][1] / count - ac * ac));
    if (dc < 0.05f)
      check("dark", bad, title,
            format("DC stuck at %.3f V: photodiode backwards (light pushes it to 0), or "
                   "amplifier fault",
                   dc));
    else if (dc < 0.17f)
      check("dark", soft, title,
            format("DC %.3f V is below the 0.20 V dark level: photodiode probably backwards", dc));
    else if (dc <= 0.25f) check("dark", "ok", title, format("DC %.3f V: dark, no light leaking in", dc));
    else if (dc <= 0.40f)
      check("dark", soft, title, format("DC %.3f V: some light leaking in (+%.2f V)", dc, dc - 0.206f));
    else if (dc < 3.0f)
      check("dark", soft, title,
            format("DC %.3f V: room light getting in (+%.2f V): cover the sensor", dc, dc - 0.206f));
    else
      check("dark", bad, title,
            format("DC saturated (%.3f V) with the LEDs off: very strong light, or an amplifier "
                   "fault (leak at its input)",
                   dc));

    if (ac < 1.2f || ac > 2.1f)
      check("dark", soft, format("Board %d AC stage, at rest", b),
            format("output at %.3f V instead of its ~1.65 V rest: check the Vmid rail and the "
                   "op-amp",
                   ac));
    else if (acSd > 0.015f)
      check("dark", soft, format("Board %d AC stage, at rest", b),
            format("noisy in the dark (%.1f mV rms): light flicker or mains hum: cover the "
                   "sensor, shorten and twist the photodiode wires",
                   acSd * 1000));
    else check("dark", "ok", format("Board %d AC stage, at rest", b), format("%.3f V, quiet", ac));
  }
  return true;
}

// ---------------------------------------------------------------------------------------------
// the LED x photodiode matrix
// ---------------------------------------------------------------------------------------------
// What a photodiode board did when a LED came on.
enum Response : uint8_t {
  NONE = 0,       // nothing
  SEES = 1,       // reacts, more with more current
  SATURATED = 2,  // saturated even at the lowest current: very bright
  STEP = 3,       // a constant step whatever the current: electrical coupling, not light
  BACKWARDS = 4,  // goes down with light: photodiode wired the wrong way
  UNCLEAR = 5,    // changes, but not in proportion to the current
};

struct Matrix {
  bool measured = false;
  float dc[BOARDS + 1][3][BOARDS + 1];  // [led][current][photodiode], volts
  float dark[BOARDS + 1][BOARDS + 1];   // [led][photodiode]: just before that LED came on
  uint8_t response[BOARDS + 1][BOARDS + 1];
  int bestStep[BOARDS + 1][BOARDS + 1];  // current index giving a clean step, or -1
} mx;

bool saturated(float v) { return v > 3.0f; }

uint8_t classify(int led, int pd) {
  const float d0 = mx.dc[led][0][pd] - mx.dark[led][pd];
  const float d2 = mx.dc[led][2][pd] - mx.dark[led][pd];
  const bool s0 = saturated(mx.dc[led][0][pd]);
  const bool s1 = saturated(mx.dc[led][1][pd]);
  const bool s2 = saturated(mx.dc[led][2][pd]);
  if (s0) return SATURATED;
  if (mx.dc[led][2][pd] < 0.05f && mx.dark[led][pd] > 0.08f) return BACKWARDS;
  if ((s1 || s2) && d0 > 0.02f) return SEES;
  if (d2 > 0.03f && d2 > 1.8f * fmaxf(d0, 0.005f)) return SEES;
  if (d2 < -0.03f && d2 < 1.8f * fminf(d0, -0.005f)) return BACKWARDS;
  if (fabsf(d2) > 0.015f && fabsf(d2 - d0) < 0.4f * fabsf(d2)) return STEP;
  if (fabsf(d2) > 0.015f) return UNCLEAR;
  return NONE;
}

bool seen(int led, int pd) {
  return mx.response[led][pd] == SEES || mx.response[led][pd] == SATURATED;
}

// Tries every LED at three currents and reads every photodiode. DC settles in well under
// 100 ms, so this is quick.
bool measureMatrix(const char* test, bool announce) {
  if (mx.measured) return true;
  for (int led = 1; led <= BOARDS; led++) {
    allOff();
    if (!pause(450)) return false;
    for (int pd = 1; pd <= BOARDS; pd++) mx.dark[led][pd] = rdAvg(pd, 0, 4);
    for (int k = 0; k < 3; k++) {
      if (announce) advance(test);
      ledOn(led, TEST_MA[k]);
      if (!pause(450)) {
        allOff();
        return false;
      }
      for (int pd = 1; pd <= BOARDS; pd++) mx.dc[led][k][pd] = rdAvg(pd, 0, 6);
    }
    allOff();
    for (int pd = 1; pd <= BOARDS; pd++) {
      mx.response[led][pd] = boardPresent(pd) ? classify(led, pd) : static_cast<uint8_t>(NONE);
      mx.bestStep[led][pd] = -1;
      float best = 0;
      for (int k = 0; k < 3; k++) {
        const float d = mx.dc[led][k][pd] - mx.dark[led][pd];
        if (fabsf(d) > 0.08f && fabsf(d) < 2.5f && !saturated(mx.dc[led][k][pd]) && fabsf(d) > best) {
          best = fabsf(d);
          mx.bestStep[led][pd] = k;
        }
      }
    }
  }
  mx.measured = true;

  auto* d = new JsonDocument;
  (*d)["run"] = run;
  JsonArray currents = (*d)["currents_ma"].to<JsonArray>();
  for (float ma : TEST_MA) currents.add(ma);
  JsonArray delta = (*d)["delta"].to<JsonArray>();  // rows: LED board, columns: photodiode board
  JsonArray response = (*d)["response"].to<JsonArray>();
  JsonArray present = (*d)["present"].to<JsonArray>();
  for (int pd = 1; pd <= BOARDS; pd++) present.add(boardPresent(pd));
  for (int led = 1; led <= BOARDS; led++) {
    JsonArray drow = delta.add<JsonArray>();
    JsonArray rrow = response.add<JsonArray>();
    for (int pd = 1; pd <= BOARDS; pd++) {
      drow.add(mx.dc[led][2][pd] - mx.dark[led][pd]);
      rrow.add(mx.response[led][pd]);
    }
  }
  emit("oximeter.matrix", d);
  return true;
}

String boardList(const bool in[BOARDS + 1]) {
  String s;
  for (int b = 1; b <= BOARDS; b++)
    if (in[b]) s += String(s.isEmpty() ? "" : ", ") + b;
  return s;
}

void judgeMatrix() {
  bool anything = false;
  for (int l = 1; l <= BOARDS; l++)
    for (int p = 1; p <= BOARDS; p++) anything |= seen(l, p);

  if (!anything) {
    check("leds", "warn", "No reaction at all",
          "no LED changes any photodiode: check the 5 V supply of the boards, the current "
          "setpoint (GPIO 4), the LED enable lines (GPIO 16-19) and that the sensor is not "
          "blocked. If all of that is fine, every photodiode is faulty at once, which is unlikely");
  }

  for (int l = 1; l <= BOARDS; l++) {
    bool by[BOARDS + 1] = {};
    bool any = false;
    for (int p = 1; p <= BOARDS; p++) {
      by[p] = seen(l, p);
      any |= by[p];
    }
    const String title = format("LED of board %d%s", l, ledUsed(l) ? "" : " (not used)");
    if (any) {
      // The size of the change, for the photodiode that saw it best.
      int bestPd = 1;
      for (int p = 1; p <= BOARDS; p++)
        if (by[p] && mx.dc[l][2][p] - mx.dark[l][p] > mx.dc[l][2][bestPd] - mx.dark[l][bestPd]) bestPd = p;
      const String detail = format("turning it on changes the reading of board %s (up to %+.2f V on board %d at "
                      "%g mA)",
                      boardList(by).c_str(), mx.dc[l][2][bestPd] - mx.dark[l][bestPd], bestPd,
                      TEST_MA[2]);
      check("leds", "ok", title, detail);
    } else if (anything) {
      check("leds", ledUsed(l) ? "fail" : "info", title,
            ledUsed(l)
                ? format("turning it on changes nothing on any photodiode, while other LEDs do. "
                         "Check that it glows (phone camera), its polarity (long leg to 5 V), "
                         "its enable wire (GPIO %d) and that it faces a photodiode",
                         15 + l)
                : String("no reaction: not fitted, which is fine for a spare board"));
    }
    for (int p = 1; p <= BOARDS; p++) {
      const float d2 = mx.dc[l][2][p] - mx.dark[l][p];
      if (mx.response[l][p] == BACKWARDS)
        check("leds", pdUsed(p) ? "fail" : "info", format("LED %d on board %d receiver", l, p),
              "the reading goes DOWN when this light comes on: photodiode backwards, swap its two "
              "wires");
      else if (mx.response[l][p] == STEP)
        check("leds", "warn", format("LED %d on board %d receiver", l, p),
              format("a constant step of %+.0f mV whatever the current: electrical coupling "
                     "(ground or supply wiring), not light",
                     d2 * 1000));
      else if (mx.response[l][p] == UNCLEAR && pdUsed(p))
        check("leds", "warn", format("LED %d on board %d receiver", l, p),
              format("changes by %+.3f V but not in proportion to the current: check the wiring "
                     "and the aim",
                     d2));
    }
  }

  for (int p = 1; p <= BOARDS; p++) {
    bool by[BOARDS + 1] = {};
    bool any = false;
    for (int l = 1; l <= BOARDS; l++) {
      by[l] = seen(l, p);
      any |= by[l];
    }
    const String title = format("Board %d receiver%s", p, pdUsed(p) ? "" : " (not used)");
    if (!boardPresent(p)) continue;  // already reported by the converters test
    if (any) {
      check("leds", "ok", title, format("detects light: reacts to the LED of board %s", boardList(by).c_str()));
    } else if (anything) {
      check("leds", pdUsed(p) ? "fail" : "info", title,
            pdUsed(p)
                ? "sees none of the LEDs, while other photodiodes do: photodiode missing, open "
                  "or backwards, or it does not face any LED"
                : "sees nothing: not fitted, which is fine for a spare board");
    }
  }

  if (!anything) return;

  // What the oximeter needs, in its own terms.
  if (seen(cfg.irLed, cfg.irPd))
    check("leds", "ok", "Heart-rate channel",
          format("the IR photodiode (board %d) sees the IR LED (board %d)", cfg.irPd, cfg.irLed));
  else
    check("leds", "fail", "Heart-rate channel",
          format("the IR photodiode (board %d) does not see the IR LED (board %d): no heart rate "
                 "is possible",
                 cfg.irPd, cfg.irLed));

  const bool redSeesRed = seen(cfg.redLed, cfg.redPd);
  const bool redSeesIr = seen(cfg.irLed, cfg.redPd);
  if (redSeesRed && redSeesIr)
    check("leds", "ok", "SpO2 channel",
          format("the red photodiode (board %d) sees both LEDs, as the SpO2 needs", cfg.redPd));
  else
    check("leds", "fail", "SpO2 channel",
          format("the red photodiode (board %d) does not see the %s LED: the SpO2 needs both LEDs "
                 "on the same photodiode",
                 cfg.redPd, !redSeesRed && !redSeesIr ? "red or IR" : !redSeesRed ? "red" : "IR"));

  if (cfg.redPd != cfg.irPd && seen(cfg.redLed, cfg.irPd))
    check("leds", "warn", "LEDs swapped?",
          "the IR photodiode, which is blind to red, sees the LED configured as red: the red and "
          "IR LEDs may be swapped");
}

// ---------------------------------------------------------------------------------------------
// the AC stage of each photodiode board
// ---------------------------------------------------------------------------------------------
bool testAc() {
  for (int p = 1; p <= BOARDS; p++) {
    if (!pdUsed(p) || !boardPresent(p)) continue;
    advance("ac");
    int bestLed = -1, bestK = -1;
    float best = 0;
    for (int l = 1; l <= BOARDS; l++) {
      const int k = mx.bestStep[l][p];
      if (k < 0) continue;
      const float d = fabsf(mx.dc[l][k][p] - mx.dark[l][p]);
      if (d > best) {
        best = d;
        bestLed = l;
        bestK = k;
      }
    }
    const String title = format("Board %d AC stage", p);
    if (bestLed < 0) {
      check("ac", "info", title, "no clean light step available to test it (see the LED test)");
      continue;
    }
    // Rest, then a light step, and watch the AC output: it must react, then come back.
    allOff();
    if (!pause(3500)) return false;
    float rest = 0;
    for (int i = 0; i < 20; i++) rest += rd(p, 1) / 20;
    ledOn(bestLed, TEST_MA[bestK]);
    float kick = 0;
    const uint32_t t0 = millis();
    while (millis() - t0 < 600) {
      const float d = rd(p, 1) - rest;
      if (fabsf(d) > fabsf(kick)) kick = d;
      if (aborted()) {
        allOff();
        return false;
      }
    }
    if (!pause(2900)) {
      allOff();
      return false;
    }
    float end = 0;
    for (int i = 0; i < 20; i++) end += rd(p, 1) / 20;
    allOff();
    const float dev = end - rest;
    const float step = mx.dc[bestLed][bestK][p] - mx.dark[bestLed][p];

    if (fabsf(kick) < 0.1f)
      check("ac", "fail", title,
            format("the DC output stepped by %+.2f V but the AC output did not react (%+.2f V): "
                   "check the 1 uF coupling capacitor, the 330k resistor to Vmid and the "
                   "amplifier",
                   step, kick));
    else if (fabsf(dev) > 0.4f)
      check("ac", "warn", title,
            format("reacts (kick %+.2f V) but is still %+.2f V from rest 3.5 s later: slow "
                   "recovery or stuck output",
                   kick, dev));
    else
      check("ac", "ok", title,
            format("reacts to a %+.2f V light step (kick %+.2f V) and is back at rest within "
                   "3.5 s",
                   step, kick));
  }
  return true;
}

// ---------------------------------------------------------------------------------------------
// light: you shine a light, the photodiodes must notice
// ---------------------------------------------------------------------------------------------
bool testLight() {
  advance("light");
  allOff();
  note(">>> Shine a light (a phone flashlight) on the sensor now, for a few seconds.");
  if (!pause(1000)) return false;
  float base[BOARDS + 1] = {}, peak[BOARDS + 1] = {};
  for (int b = 1; b <= BOARDS; b++) base[b] = rdAvg(b, 0, 4);

  const uint32_t start = millis();
  uint32_t allDetectedAt = 0;
  while (millis() - start < 15000) {
    bool all = true;
    for (int b = 1; b <= BOARDS; b++) {
      if (!boardPresent(b)) continue;
      peak[b] = fmaxf(peak[b], rd(b, 0) - base[b]);
      if (pdUsed(b) && peak[b] < 0.15f) all = false;
    }
    if (all) {
      if (!allDetectedAt) allDetectedAt = millis();
      if (millis() - allDetectedAt > 700) break;  // They all noticed: no need to wait longer.
    }
    if (!pause(30)) return false;
  }

  for (int b = 1; b <= BOARDS; b++) {
    const bool used = pdUsed(b);
    const String title = format("Board %d receiver%s", b, used ? "" : " (not used)");
    if (!boardPresent(b)) continue;
    if (peak[b] > 0.1f)
      check("light", "ok", title, format("detected your light: +%.2f V", peak[b]));
    else
      check("light", used ? "fail" : "info", title,
            format("did not react to the light (%+.3f V): photodiode missing, open or backwards, "
                   "or the light did not reach it",
                   peak[b]));
  }
  return true;
}

}  // namespace

void runDiagnosis(uint32_t mask, uint32_t runId) {
  run = runId;
  totals = {};
  doneSteps = 0;
  mx.measured = false;

  const bool leds = mask & (TEST_LEDS | TEST_AC);
  int pdsToTest = (pdUsed(cfg.redPd) ? 1 : 0) + (cfg.redPd != cfg.irPd ? 1 : 0);
  allSteps = ((mask & TEST_CONVERTERS) ? 1 : 0) + ((mask & TEST_DARK) ? 1 : 0) + (leds ? 12 : 0) +
             ((mask & TEST_AC) ? pdsToTest : 0) + ((mask & TEST_LIGHT) ? 1 : 0);

  auto* d = new JsonDocument;
  (*d)["run"] = run;
  (*d)["state"] = "started";
  JsonArray tests = (*d)["tests"].to<JsonArray>();
  if (mask & TEST_CONVERTERS) tests.add("converters");
  if (mask & TEST_DARK) tests.add("dark");
  if (mask & TEST_LEDS) tests.add("leds");
  if (mask & TEST_AC) tests.add("ac");
  if (mask & TEST_LIGHT) tests.add("light");
  emit("oximeter.diag", d);
  noteln("=== DIAGNOSIS ===");

  bool completed = true;
  if (completed && (mask & TEST_CONVERTERS)) testConverters();
  if (completed && (mask & TEST_DARK)) completed = testDark();
  if (completed && leds) {
    // The converters must answer for any of the following to mean something.
    if (!okA && !okB) {
      check("leds", "warn", "Skipped", "no ADS1115 answers: nothing can be read");
    } else {
      completed = measureMatrix("leds", true);
      if (completed && (mask & TEST_LEDS)) judgeMatrix();
    }
  }
  if (completed && (mask & TEST_AC)) completed = testAc();
  if (completed && (mask & TEST_LIGHT)) completed = testLight();
  allOff();

  d = new JsonDocument;
  (*d)["run"] = run;
  (*d)["state"] = completed ? "done" : "aborted";
  (*d)["ok"] = totals.ok;
  (*d)["warn"] = totals.warn;
  (*d)["fail"] = totals.fail;
  (*d)["info"] = totals.info;
  emit("oximeter.diag", d);
  note("=== %s: %d problem(s), %d warning(s) ===", completed ? "DONE" : "STOPPED", totals.fail,
       totals.warn);
}

}  // namespace oxi

#endif
