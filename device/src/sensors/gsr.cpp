// Galvanic skin response (sweat), with a Grove GSR v1.2 module.
//
// The module outputs a voltage that drops as the skin between the two electrodes conducts more.
// This sends that voltage, and nothing else: the server computes the conductance and the
// resistance from it (it also works out the module's no-contact voltage by itself).
//   gsr (measurement)  voltage, in mV, 10 times a second, only while recording
//   gsr.state (event)  the latest voltage, twice a second while the sensors are on, to check
//                      the contact live before recording
// Settings: GSR_* in config.h.
//
// Measures only while the operator has started the sensors (see core/Acquisition.h).

#include "config.h"

#if GSR_ENABLED

#include "core/Acquisition.h"
#include "core/Sensor.h"

namespace {

class GsrSensor : public Sensor {
 public:
  GsrSensor() : Sensor("gsr") {}

  bool start() override {
    LOG("GSR on pin %d: %lu mV", GSR_PIN, static_cast<unsigned long>(readMillivolts()));
    return true;
  }

  void loop(Reporter& out) override {
    if (!Acquisition::active()) {
      if (wasActive_) {  // Tell the website the reading is no longer live.
        wasActive_ = false;
        JsonDocument off;
        off["active"] = false;
        out.event("gsr.state", off, Retain::Latest);
      }
      return;
    }
    wasActive_ = true;
    if (!sampling_.due()) return;

    const float mv = readMillivolts();
    Measurement m("gsr");
    m.set("voltage", mv).tag("sensor", "grove_gsr_v1.2");
    if (Acquisition::recording()) out.send(m);
    if (live_.due()) publishLive(out, m);
  }

 private:
  static float readMillivolts() {
    uint32_t sum = 0;
    for (int i = 0; i < GSR_OVERSAMPLING; ++i) sum += platform::readMillivolts(GSR_PIN);
    return static_cast<float>(sum) / GSR_OVERSAMPLING;
  }

  // The latest reading for the website, twice a second whatever the sampling rate.
  static void publishLive(Reporter& out, const Measurement& m) {
    JsonDocument doc;
    doc["active"] = true;
    for (uint8_t i = 0; i < m.fieldCount(); ++i) {
      const Measurement::Field& f = m.field(i);
      doc[f.name] = f.number;
    }
    out.event("gsr.state", doc, Retain::Latest);
  }

  Every sampling_{GSR_SAMPLE_INTERVAL_MS};
  Every live_{500};
  bool wasActive_ = false;
};

REGISTER_SENSOR(GsrSensor);

}  // namespace

#endif
