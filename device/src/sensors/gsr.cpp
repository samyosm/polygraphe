// Galvanic skin response (sweat), with a Grove GSR v1.2 module.
//
// The module outputs a voltage that drops as the skin between the two electrodes conducts more.
// Sends "gsr" measurements with:
//   conductance  skin conductance, in µS (missing when the reading is out of range)
//   resistance   skin resistance, in Ω (idem)
//   voltage      module output, in mV
// Settings: GSR_* in config.h.
//
// Measures only while the operator has started the sensors (see core/Acquisition.h). While
// previewing, the reading is only shown live on the website (event gsr.state); the measurements
// above are sent, and so stored, only while recording.

#include "config.h"

#if GSR_ENABLED

#include "core/Acquisition.h"
#include "core/Sensor.h"

namespace {

class GsrSensor : public Sensor {
 public:
  GsrSensor() : Sensor("gsr") {}

  bool start() override {
    LOG("GSR on pin %d: %lu mV (no contact should read about %d mV)", GSR_PIN,
        static_cast<unsigned long>(readMillivolts()), GSR_CALIBRATION_MV);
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
    // Seeed's formula R = (1024 + 2x) * 10000 / (512 - x), with x the 10-bit reading at
    // supply voltage and 512 the reading without contact, rewritten with voltages.
    if (mv < GSR_CALIBRATION_MV) {
      const float ohms = 10000.0f * (GSR_SUPPLY_MV + 2 * mv) / (GSR_CALIBRATION_MV - mv);
      m.set("conductance", 1e6f / ohms).set("resistance", ohms);
    }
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
