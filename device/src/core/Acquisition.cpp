#include "core/Acquisition.h"

#include "core/Log.h"

volatile Acquisition::State Acquisition::state_ = Acquisition::State::Idle;
volatile uint32_t Acquisition::since_ = 0;

void Acquisition::set(State state) {
  if (state == state_) return;
  LOG("Acquisition: %s -> %s", name(state_), name(state));
  state_ = state;
  since_ = millis();
}

const char* Acquisition::name(State state) {
  switch (state) {
    case State::Idle: return "idle";
    case State::Preview: return "preview";
    case State::Recording: return "recording";
  }
  return "";
}

bool Acquisition::parse(const char* text, State& state) {
  for (State candidate : {State::Idle, State::Preview, State::Recording}) {
    if (!strcmp(text, name(candidate))) {
      state = candidate;
      return true;
    }
  }
  return false;
}

void Acquisition::tick() {
  if (state_ == State::Preview && millis() - since_ >= ACQUISITION_PREVIEW_TIMEOUT_MS) {
    LOG("Acquisition: preview forgotten for a while, back to idle");
    set(State::Idle);
  }
}
