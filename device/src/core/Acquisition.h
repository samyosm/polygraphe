#pragma once

#include <Arduino.h>

// What the board does with its sensors, decided by the operator from the website. The board
// starts idle: nothing is measured, nothing is lit, nothing is sent.
//
//   Idle       sensors off
//   Preview    sensors on, to check them (is the finger well placed? is the person still?): what
//              they see is shown live on the website, but no measurement is sent or stored
//   Recording  sensors on, and every measurement is sent to the server, which stores it
//
// Sensors ask `Acquisition::active()` before measuring and `Acquisition::recording()` before
// sending a measurement (events, which only describe the present, may be sent while previewing).
class Acquisition {
 public:
  enum class State : uint8_t { Idle, Preview, Recording };

  static State state() { return state_; }
  static bool active() { return state_ != State::Idle; }
  static bool recording() { return state_ == State::Recording; }

  static void set(State state);

  // "idle", "preview" or "recording".
  static const char* name(State state);
  static bool parse(const char* name, State& state);

  // Ends a preview that was forgotten (nobody stopped it). Called from the main loop.
  static void tick();

 private:
  static volatile State state_;
  static volatile uint32_t since_;
};
