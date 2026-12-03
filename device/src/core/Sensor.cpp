#include "core/Sensor.h"

namespace {
// Constant-initialised, so it is set before any sensor's constructor runs.
Sensor* registered = nullptr;
}  // namespace

Sensor::Sensor(const char* name) : name_(name), next_(registered) { registered = this; }

void Sensor::startAll() {
  if (!registered) LOG("No sensor enabled");
  for (Sensor* s = registered; s; s = s->next_) {
    s->active_ = s->start();
    LOG("Sensor %s: %s", s->name_, s->active_ ? "started" : "FAILED, disabled");
  }
}

void Sensor::loopAll(Reporter& out) {
  for (Sensor* s = registered; s; s = s->next_) {
    if (s->active_) s->loop(out);
  }
}

void Sensor::connectedAll(Reporter& out) {
  for (Sensor* s = registered; s; s = s->next_) {
    if (s->active_) s->connected(out);
  }
}

bool Sensor::dispatchCommand(const char* name, JsonObjectConst args, String& error) {
  for (Sensor* s = registered; s; s = s->next_) {
    if (s->active_ && s->command(name, args, error)) return true;
  }
  error = String("unknown command: ") + name;
  return false;
}

void Sensor::listActive(JsonArray names) {
  for (Sensor* s = registered; s; s = s->next_) {
    if (s->active_) names.add(String(s->name_));
  }
}
