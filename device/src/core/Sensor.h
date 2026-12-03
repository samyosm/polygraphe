#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>

#include "config.h"
#include "core/Every.h"
#include "core/Log.h"
#include "core/Measurement.h"
#include "core/Reporter.h"
#include "platform/Platform.h"

// A sensor of the device. Each one lives in its own file of src/sensors/ and registers itself
// with REGISTER_SENSOR, so adding a sensor never means editing a shared file (besides its
// settings in config.h). See src/sensors/gsr.cpp.
class Sensor {
 public:
  explicit Sensor(const char* name);
  virtual ~Sensor() = default;

  const char* name() const { return name_; }

  // Called once from setup(). Return false if the sensor cannot work (e.g. not wired): it is
  // then left out and its loop() is never called.
  virtual bool start() = 0;

  // Called on every pass of the main loop, so it must return quickly: no delay(), use Every
  // to run at a given rate.
  virtual void loop(Reporter& out) = 0;

  // Called each time the connection to the server is (re)established: publish whatever the
  // website needs to know right away (current state, settings).
  virtual void connected(Reporter& out) { (void)out; }

  // A command sent from the website, run on the main loop like loop(): return quickly (queue the
  // work for a task if it is slow). Return false if the command is not one of this sensor's.
  // Otherwise return true, and set `error` if it was refused (bad arguments, busy...).
  virtual bool command(const char* name, JsonObjectConst args, String& error) {
    (void)name; (void)args; (void)error;
    return false;
  }

  // Used by main.cpp and the uplink.
  static void startAll();
  static void loopAll(Reporter& out);
  static void connectedAll(Reporter& out);
  // Hands a command to the sensors. Fills `error` if nobody knows it or it was refused.
  static bool dispatchCommand(const char* name, JsonObjectConst args, String& error);
  // Names of the sensors that started.
  static void listActive(JsonArray names);

 private:
  const char* name_;
  bool active_ = false;
  Sensor* next_;
};

// Creates the single instance of a sensor class, which registers it.
#define REGISTER_SENSOR(Type) static Type Type##Instance
