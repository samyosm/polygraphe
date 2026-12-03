// The board itself, as a sensor that every device has: reports its vitals to the website and
// accepts the commands that concern the whole board.
//
//   event device.info         firmware, chip, uptime, free memory, WiFi signal, sensors that started
//   event device.acquisition  idle, preview or recording (see core/Acquisition.h)
//   command acquisition.set   {"state": "idle" | "preview" | "recording"}
//   command reboot            restarts the board
//   command info              publishes device.info right away

#include "core/Acquisition.h"
#include "core/Sensor.h"

namespace {

class DeviceSensor : public Sensor {
 public:
  DeviceSensor() : Sensor("device") {}

  bool start() override { return true; }

  void loop(Reporter& out) override {
    if (rebootAt_ && static_cast<int32_t>(millis() - rebootAt_) >= 0) {
      LOG("Rebooting");
      ESP.restart();
    }
    Acquisition::tick();
    if (Acquisition::state() != announced_) publishAcquisition(out);
    if (report_.due()) publish(out);
  }

  void connected(Reporter& out) override {
    publish(out);
    publishAcquisition(out);
  }

  bool command(const char* name, JsonObjectConst args, String& error) override {
    if (!strcmp(name, "info")) {
      report_ = Every{INFO_INTERVAL_MS};  // Due again at once: the next loop() publishes.
      return true;
    }
    if (!strcmp(name, "acquisition.set")) {
      Acquisition::State state;
      if (!Acquisition::parse(args["state"] | "", state)) {
        error = "state must be idle, preview or recording";
      } else {
        Acquisition::set(state);
      }
      return true;
    }
    if (!strcmp(name, "reboot")) {
      // Not at once: the acknowledgement must leave first.
      rebootAt_ = millis() + 600;
      if (rebootAt_ == 0) rebootAt_ = 1;
      return true;
    }
    (void)error;
    return false;
  }

 private:
  static constexpr uint32_t INFO_INTERVAL_MS = 10000;

  void publishAcquisition(Reporter& out) {
    announced_ = Acquisition::state();
    JsonDocument doc;
    doc["state"] = Acquisition::name(announced_);
    out.event("device.acquisition", doc, Retain::Latest);
  }

  void publish(Reporter& out) {
    JsonDocument info;
    info["firmware"] = FIRMWARE_VERSION;
    info["build"] = String(__DATE__) + " " + __TIME__;
    info["chip"] = platform::name();
    info["uptime_s"] = millis() / 1000;
    info["heap_free"] = ESP.getFreeHeap();
    info["rssi"] = platform::wifiRssi();
    info["ip"] = platform::localIp();
    Sensor::listActive(info["sensors"].to<JsonArray>());
    out.event("device.info", info, Retain::Latest);
  }

  Every report_{INFO_INTERVAL_MS};
  Acquisition::State announced_ = Acquisition::State::Idle;
  uint32_t rebootAt_ = 0;
};

REGISTER_SENSOR(DeviceSensor);

}  // namespace
