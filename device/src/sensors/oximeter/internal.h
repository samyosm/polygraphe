#pragma once

// What the files of the oximeter share. Nothing outside src/sensors/oximeter/ includes this.

#include "config.h"

#if OXIMETER_ENABLED

#include <Arduino.h>
#include <ArduinoJson.h>

#include "core/Reporter.h"

namespace oxi {

// Which board does what, and the constants that depend on the wiring. Editable from the
// website, saved in flash; config.h only gives the defaults. Owned by the measurement task.
struct Config {
  uint8_t redLed, irLed;  // boards whose LED driver powers the red / IR LED (1-4)
  uint8_t redPd, irPd;    // boards of the red (broadband) / IR (filtered) photodiode
  float gain[5];          // AC amplifier gain of each board, index = board number (0 unused)
  float spo2A, spo2B;     // SpO2 = A - B * R
};
extern Config cfg;

// Diagnosis tests, as a bit mask.
constexpr uint32_t TEST_CONVERTERS = 1;  // do the two ADS1115 answer
constexpr uint32_t TEST_DARK = 2;        // every photodiode board with the LEDs off
constexpr uint32_t TEST_LEDS = 4;        // every LED, seen by every photodiode
constexpr uint32_t TEST_AC = 8;          // the AC amplifier of each photodiode board
constexpr uint32_t TEST_LIGHT = 16;      // shine a light yourself on the photodiodes
constexpr uint32_t TEST_ALL = TEST_CONVERTERS | TEST_DARK | TEST_LEDS | TEST_AC;

// ---- hardware, in oximeter.cpp ----
extern bool okA, okB;          // the ADS1115 for boards 1-2 / 3-4 answers
bool boardPresent(int board);  // the ADS1115 reading that board answers
bool probeConverters();        // looks for the two ADS1115 again; true if both answer
float rd(int board, int ac);   // volts; ac = 0: DC output, 1: AC output (two conversions averaged)
float rdAvg(int board, int ac, int k);
void allOff();
void ledOn(int board, float ma);  // only this board's LED, at that current

// Waits, returning early (false) if the user asked to stop. Keeps publishing the state.
bool pause(uint32_t ms);
bool aborted();

// ---- reporting, in oximeter.cpp ----
// Hands an event to the uplink (takes ownership of `data`).
void emit(const char* name, JsonDocument* data, Retain retain = Retain::History);
// A line for the website's console (and the serial port, for whoever has it plugged in).
void note(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
void noteln(const char* line);
// What the diagnosis is doing, shown on the website while it runs.
void setDiagStep(uint32_t run, const char* test, int step, int steps);

// ---- diagnosis, in diag.cpp ----
// Runs the tests of `mask`, reporting each check as an event. Blocks until done or aborted.
void runDiagnosis(uint32_t mask, uint32_t run);

}  // namespace oxi

#endif
