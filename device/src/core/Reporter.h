#pragma once

#include <ArduinoJson.h>

#include "core/Measurement.h"

// What the server remembers of an event.
enum class Retain : uint8_t {
  History,  // every occurrence, for a short while (logs, results)
  Latest,   // only the most recent one (the current state)
  None,     // nothing: a live stream, only for whoever is watching right now
};

// Where sensors send what they produce. Sensors only know this interface, not how (or whether)
// the data leaves the board.
class Reporter {
 public:
  virtual ~Reporter() = default;

  // A measurement: stored by the server and charted.
  virtual void send(const Measurement& measurement) = 0;

  // An event: what the device says about itself (its state, a log line, the result of a test).
  // The server relays it to the website but does not store it. Strings inside `data` that are
  // not literals must be String objects (or they would be gone before the data leaves).
  virtual void event(const char* name, const JsonDocument& data, Retain retain = Retain::History) = 0;

  // Sends what is waiting right now, instead of at the next pass of the loop: for code that is
  // about to block for a long time (a firmware update) and still has to say what it is doing.
  virtual void flush() {}
};
