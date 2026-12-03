# PolyGraphe — device

Firmware of the measuring device: reads the sensors and streams what it reads over WiFi
to the processing server (see "Device protocol" in [`backend/README.md`](../backend/README.md)).
Built with [PlatformIO](https://platformio.org), for the ESP8266 (NodeMCU) and the ESP32. The
oximeter needs the ESP32; the ESP8266 build leaves it out.

## Getting started

1. In VS Code, install the **PlatformIO IDE** extension and open the `device/` folder (not the
   repository root) so PlatformIO finds `platformio.ini`.
2. `cp include/secrets.example.h include/secrets.h` and fill in the WiFi network and the
   server's `POLYGRAPHE_DEVICE_TOKEN`. `secrets.h` is not committed.
3. Plug the board in, then **Upload** and **Monitor** from the PlatformIO toolbar, or:

```bash
pio run -e esp8266 -t upload   # -e esp32 for an ESP32
pio device monitor
```

The board then shows up in the interface as `polygraphe-<chip id>` (or `DEVICE_ID`, if set).

**From WSL**, the USB port must first be handed over to Linux. In an administrator PowerShell
on Windows: `usbipd list`, then `usbipd bind --busid <id>` (once) and
`usbipd attach --wsl --busid <id>` (after each replug). The board appears as `/dev/ttyUSB0`;
your user must be in the group that owns it (`ls -l /dev/ttyUSB0`, usually `dialout` or `uucp`).

**Against a local backend**, override the server in `secrets.h` (see the example in
`secrets.example.h`) and start uvicorn with `--host 0.0.0.0`. A backend inside WSL is not
reachable from the network by default: enable WSL's mirrored networking, or run it on Windows.

## Layout

| Path | |
| --- | --- |
| `include/config.h` | **Every setting**: pins, sample rates, calibration, server, WiFi timings. |
| `include/secrets.h` | WiFi credentials and device token (from `secrets.example.h`). Can override the server for your own board. |
| `src/sensors/` | **One file per sensor**, each with its own `start()` and `loop()`. |
| `src/core/` | What sensors build on: `Sensor`, `Measurement`, `Every` (timer), and `Uplink`, which sends the data. |
| `src/platform/` | Everything specific to a microcontroller (WiFi, ADC, chip id, clock), one file per microcontroller. |
| `src/main.cpp` | Starts the uplink and the sensors, then runs their loops. Nothing sensor-specific. |

## Sensors

### GSR — Grove GSR v1.2 (`src/sensors/gsr.cpp`)

Sends `gsr` measurements at 10 Hz with the **voltage** (mV) and nothing else: the server computes
the conductance and the resistance from it (see the backend README).

| Module | ESP8266 (NodeMCU) | ESP32 |
| --- | --- | --- |
| VCC | 3V3 | 3V3 |
| GND | GND | GND |
| SIG | A0 | GPIO 34 |

Power it from **3.3 V**: its output follows its supply, and 5 V would exceed what the ADC accepts.

**No calibration on the board.** The conductance needs the module's voltage with nothing touching
the electrodes (which depends on its potentiometer); the server measures it by itself, as the
highest voltage seen recently, so start the sensors with the electrodes open for a few seconds
before attaching them. If that is not practical, pin it with `POLYGRAPHE_GSR_OPEN_CIRCUIT_MV`.

### Oximeter: heart rate and SpO2 (`src/sensors/oximeter/`)

ESP32 only. Four breadboard "boards" (an LED driver and a photodiode receiver each) read through
two ADS1115 converters.

**The board processes nothing.** It lights the LEDs in the cycle (dark, IR, dark, red, …), reads
the photodiodes at 50 Hz and sends **every sample** to the server in an `oximeter.raw` event,
ten at a time (200 ms), each sample labelled with its block, the LED that was on, whether the
signal had settled, and the gain and LED current in use. The heart rate, the SpO2, the quality and
the status are all computed by the server (see the backend README), which can therefore be
improved, and old recordings re-analysed, without touching the board. What stays on the board is
control: finding the LED currents (calibration) and adjusting them between blocks so the
photodiodes neither saturate nor see too little light.

Results appear on the website within seconds of the first settled block (a few seconds for the
heart rate, about twenty for the SpO2) and then every few seconds.

**The device measures only when the operator says so.** It boots *idle*: sensors off, LEDs off,
nothing sent. From the website, the operator can *check* the sensors (a preview: the oximeter
calibrates and cycles, the GSR reads, and what they see is shown live, but nothing is sent or
stored), which is how one verifies that the finger is well placed and the person still. A trial
starting its recording switches the sensors to *recording*: only then are measurements sent, and
so stored. Stopping the trial turns them off again. A check nobody stops ends after 15 minutes
(`ACQUISITION_PREVIEW_TIMEOUT_MS`). The server brings a device that rebooted or reconnected back
in line with the trials (see the backend README). Implemented in `src/core/Acquisition.h`; a new
sensor follows it with `Acquisition::active()` (measure?) and `Acquisition::recording()` (send
measurements?).

**Everything else is done from the website** (the *Devices* page, nothing is typed on the serial
port any more): watch what it is doing (calibrating, IR on and measuring, …) and its live signals,
calibrate, restart or stop it, hold one LED on, **run diagnosis tests**, **choose which board does
what**, read its log, send raw commands. Changing settings needs operator mode. The firmware only
has to be flashed by USB the first time (and for updates, for now).

**Pins taken by the oximeter**, which no other sensor may use:

| ESP32 pin | Use |
| --- | --- |
| GPIO 4 | LED current setpoint (PWM), shared by the four boards |
| GPIO 16, 17, 18, 19 | LED enable of board 1, 2, 3, 4 (one LED on at a time) |
| GPIO 21, 22 | I2C SDA, SCL (ADS1115 at 0x48 and 0x4A) |

The GSR uses GPIO 34. Another analog sensor (e.g. the breathing band) needs an ADC1 pin: 32, 33,
35, 36 or 39. ADC2 does not work while WiFi is on. The I2C bus belongs to the oximeter: another I2C
sensor needs a different address and must not be read from the Arduino loop while the oximeter
runs, or the readings would collide.

**How it runs.** The measurement is a state machine sampled at 50 Hz with blocking I2C reads, so
it lives in its own FreeRTOS task (core 0, `OXIMETER_TASK_*` in `config.h`). It never touches the
uplink: results and events go through queues to the sensor's `loop()` on the Arduino loop's core,
and commands from the website come the other way. The algorithms, timings and thresholds were
tuned on real data; change them with care. Files: `oximeter.cpp` (engine, commands),
`diag.cpp` (diagnosis), `internal.h` (what they share).

**Settings** are saved in the board's flash and edited from the website: which board does what
(red / IR LED and photodiode), the AC gain of each board, and the SpO2 line
`SpO2 = A − B × R`. `config.h` (`OXIMETER_*`) only gives the defaults. Tune A against a commercial
oximeter: A = its reading + B × R, averaged over 2-3 people.

**Diagnosis tests** (each can be run alone):

| Test | What it proves |
| --- | --- |
| Converters | both ADS1115 answer on the I2C bus |
| Photodiodes in the dark | each board sits at its dark level (0.2 V): finds backwards photodiodes, light leaks, amplifier faults, noise |
| LEDs and photodiodes | every LED is turned on at 2, 8 and 30 mA and every photodiode is read, giving a 4 × 4 matrix. A LED works if it changes some photodiode; a photodiode works if some LED changes it. The heart-rate and SpO2 channels are checked from it |
| AC stages | the pulse amplifier of each photodiode reacts to a light step and comes back to rest |
| Light test | you shine a flashlight on the sensor and each photodiode must notice |

Boards the configuration does not use are tested too, but their problems are only informational:
a spare board may well be unpopulated.

**Use**: dark enclosure, finger in place, keep still. Room light and movement are what make the
values drop out. Board 4's receiver is faulty and unused: never assign a photodiode to board 4.

**Events and commands** (see "Devices: events and commands" in the backend README) are named
`oximeter.state`, `oximeter.config`, `oximeter.check`, `oximeter.matrix`, `oximeter.diag`,
`oximeter.result` (the latest verdict, live), `gsr.state` (the live voltage),
`device.acquisition` and `log`; commands are `oximeter.calibrate`, `run`, `stop`, `hold`,
`diagnose`, `set_config`, `reset_config`, `refresh`. Every board also answers
`acquisition.set` (`{"state": "idle" | "preview" | "recording"}`), `info` and `reboot`, and reports
`device.info` (firmware, memory, WiFi signal, sensors).

## Updating the firmware over WiFi (OTA)

After one flash by cable, the firmware can be updated from the website (*Devices* → the board →
*Firmware*): upload the image PlatformIO built (`pio run -e esp32`, then
`.pio/build/esp32/firmware.bin`), then *Install on this board*. The board downloads it from the
server with its device token, checks it against the MD5 the server announced through the
(authenticated) websocket, writes it to the other of its two application slots, and restarts into
it. If anything fails before the end, the running firmware is untouched. Progress is shown on the
page. It needs the ESP32 partition table of this project (`min_spiffs.csv`, two 1.9 MB slots,
already selected in `platformio.ini`); a board flashed with another table must be flashed by cable
once more.

**The first flash by cable** can be done without PlatformIO and without the source: download the
image from the website's *Firmware* tab and write it where the first application slot starts:

```bash
pip install esptool
esptool.py --chip esp32 --port /dev/ttyUSB0 write_flash 0x10000 firmware.bin   # COM3 on Windows
```

The image has your WiFi credentials and device token compiled in (it is only downloadable by the
operator). A firmware that cannot reach the server cannot be fixed over the air: keep a cable at
hand for the first updates. Rollback is not enabled: a firmware that crashes at boot needs one.

**WiFi away from home.** `secrets.h` may also define a second network (`WIFI_SSID_2`,
`WIFI_PASSWORD_2`, see `secrets.example.h`), for example a phone's hotspot: the board joins
whichever of the two it finds.

## Adding a sensor

Create `src/sensors/<name>.cpp`; nothing else has to change, so several people can work on
different sensors without touching each other's files. Put its pins and settings in `config.h`:

```cpp
#include "config.h"

#if BREATHING_ENABLED

#include "core/Sensor.h"

namespace {

class BreathingSensor : public Sensor {
 public:
  BreathingSensor() : Sensor("breathing") {}

  // Once, at boot. Return false if the sensor is missing: it is then left out.
  bool start() override {
    pinMode(BREATHING_PIN, INPUT);
    return true;
  }

  // Called continuously: return quickly, never use delay().
  void loop(Reporter& out) override {
    if (!sampling_.due()) return;
    out.send(Measurement("breathing").set("value", platform::readMillivolts(BREATHING_PIN)));
  }

 private:
  Every sampling_{BREATHING_SAMPLE_INTERVAL_MS};
};

REGISTER_SENSOR(BreathingSensor);

}  // namespace

#endif
```

- The measurement type (`"breathing"`) is what the server stores and the interface charts; any
  name works, unknown ones are stored too. Reuse the server's names where they exist
  (`heart_rate`, `spo2`, `breathing_rate`, `sweat`, `gsr`; see `backend/app/domain/kinds.py`).
- Use `platform::` functions rather than chip-specific APIs, so the sensor works on every board.
  Libraries for I²C/SPI sensors go in `lib_deps` in `platformio.ini`.
- `LOG(...)` prints to the serial monitor; `LOG_MEASUREMENTS 1` prints everything sent.
- A sensor can also report **events** (`out.event(...)`: state, logs, results, relayed to the website
  but not stored) and accept **commands** from it (override `Sensor::command`, and `connected` to
  republish its state on reconnection): see `src/sensors/oximeter/` for a full example.

## Supporting another microcontroller

1. Add an environment to `platformio.ini` (`[env:<name>]` with its `platform` and `board`).
2. Implement the functions of `src/platform/Platform.h` in `src/platform/<name>.cpp`, wrapped in
   `#if defined(<its macro>)`, and allow that macro at the top of `Platform.h`.
3. Give every sensor a pin for it in `config.h`.

The websocket library (`links2004/WebSockets`) supports ESP8266, ESP32 and RP2040 (Pico W);
for anything else `core/Uplink.cpp` would need another one.

## Notes

- Measurements are timestamped on the board once its clock is set over NTP (a few seconds after
  connecting), and by the server on arrival before that. They are sent in batches every 250 ms;
  those made while disconnected are dropped.
- The TLS connection to the server is encrypted but the certificate is not checked.
- A wrong `DEVICE_TOKEN` shows up as `Server: disconnected` repeating every 5 seconds.
