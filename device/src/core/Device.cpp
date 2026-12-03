// The board itself, as a sensor that every device has: reports its vitals to the website and
// accepts the commands that concern the whole board.
//
//   event device.info         firmware, chip, uptime, free memory, WiFi signal, sensors that started
//   event device.acquisition  idle, preview or recording (see core/Acquisition.h)
//   command acquisition.set   {"state": "idle" | "preview" | "recording"}
//   command firmware.update   {"id", "md5"}: downloads that image from the server and installs it
//   event firmware.update     what the update is doing: starting, downloading (percent), installed
//                             or failed (detail). The board restarts into the new firmware.
//   command reboot            restarts the board
//   command info              publishes device.info right away

#include "core/Acquisition.h"
#include "core/Sensor.h"

#if defined(ESP32)
#include <HTTPUpdate.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <memory>
#endif

namespace {

class DeviceSensor : public Sensor {
 public:
  DeviceSensor() : Sensor("device") {}

  bool start() override { return true; }

  void loop(Reporter& out) override {
    if (updateRequested_) {
      updateRequested_ = false;
      install(out);
    }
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
    if (!strcmp(name, "firmware.update")) {
#if defined(ESP32)
      const String id = args["id"] | "";
      const String md5 = args["md5"] | "";
      if (id.length() != 64 || md5.length() != 32) {
        error = "firmware.update needs the id (sha256) and the md5 of the image";
      } else if (updateRequested_) {
        error = "an update is already starting";
      } else {
        updateId_ = id;
        updateMd5_ = md5;
        updateRequested_ = true;  // Done from loop(): it takes a while.
      }
#else
      error = "over-the-air updates are not supported on this board";
#endif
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

#if defined(ESP32)
  // Downloads the image from the server (over the same address and token as the websocket),
  // checks it against the MD5 the server announced through the websocket, writes it to the
  // other application slot and restarts into it. If anything goes wrong the running firmware
  // is left as it was: the new image only becomes the one to boot once it is complete.
  void install(Reporter& out) {
    auto say = [&](const char* state, const String& detail = "", int percent = -1) {
      JsonDocument doc;
      doc["state"] = state;
      doc["id"] = updateId_;
      if (detail.length()) doc["detail"] = detail;
      if (percent >= 0) doc["percent"] = percent;
      out.event("firmware.update", doc, Retain::History);
      out.flush();  // This blocks for a while: what it says must leave now.
    };

    say("starting");
    Acquisition::set(Acquisition::State::Idle);  // Sensors off: nothing may light or run now.
    delay(400);

    const String url = String(SERVER_TLS ? "https://" : "http://") + SERVER_HOST + ":" +
                       SERVER_PORT + SERVER_BASE_PATH + "/firmware/" + updateId_ +
                       "/download?token=" + DEVICE_TOKEN;
    std::unique_ptr<WiFiClient> client;
    if (SERVER_TLS) {
      auto secure = std::make_unique<WiFiClientSecure>();
      secure->setInsecure();  // Like the websocket: encrypted, certificate not checked.
      client = std::move(secure);
    } else {
      client = std::make_unique<WiFiClient>();
    }

    httpUpdate.rebootOnUpdate(false);
    httpUpdate.setMD5sum(updateMd5_);
    int shown = -10;
    httpUpdate.onProgress([&](int done, int total) {
      const int percent = total > 0 ? static_cast<int>(100LL * done / total) : 0;
      if (percent >= shown + 10) {
        shown = percent;
        say("downloading", "", percent);
      }
    });

    switch (httpUpdate.update(*client, url)) {
      case HTTP_UPDATE_OK:
        say("installed");
        delay(600);
        ESP.restart();
        break;
      case HTTP_UPDATE_NO_UPDATES:
        say("failed", "the server had nothing to send");
        break;
      default:
        say("failed", httpUpdate.getLastErrorString());
        break;
    }
  }
#else
  void install(Reporter&) {}
#endif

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
  bool updateRequested_ = false;
  String updateId_, updateMd5_;
};

REGISTER_SENSOR(DeviceSensor);

}  // namespace
