# PolyGraphe — processing server

Receives measurements from the device over a websocket, stores them **raw** in InfluxDB right
away, then runs processors that derive new data from them (also stored in InfluxDB). It also
manages *trials* (stored in SQLite) and serves everything to the interface, live included.

## Running

```bash
cp .env.example .env
docker compose up -d                  # InfluxDB on :8086 (UI: admin / polygraphe-admin)
uv run uvicorn app.main:app --reload  # server on :8000
```

With no database at all (data lost on restart): `POLYGRAPHE_STORAGE_BACKEND=memory uv run uvicorn app.main:app`.

Checks: `uv run pytest`, `uv run ruff check .`, `uv run ruff format .`

## Architecture

```
 DataSource ──stream()──▶ IngestionService ──write(RAW)──▶ PublishingRepository ──▶ Influx / InMemory
 (WebSocket, Dummy)                                          │ ▲
                                                   publish() │ │ write(PROCESSED)
                                                             ▼ │
                                   MeasurementBus ──▶ ProcessingEngine ── Processor: fetch → process → store
                                                 └──▶ TrialService.live() ──▶ /trials/{id}/live (interface)
```

| Package | Role |
| --- | --- |
| `app/domain` | `Measurement` (kind, device, fields, timestamp, tags), `Stage` (raw/processed), `Trial` and its life cycle. No dependencies. |
| `app/storage/measurements` | `MeasurementRepository` interface: `InfluxRepository`, `InMemoryRepository`, and `PublishingRepository`, a decorator that announces every write on the bus. |
| `app/storage/trials` | `TrialRepository` interface: `SqlTrialRepository` (SQLAlchemy, SQLite by default) and `InMemoryTrialRepository`. |
| `app/bus.py` | `MeasurementBus`: in-process publish/subscribe of stored measurements. |
| `app/ingestion` | `DataSource` interface (`WebSocketSource`, `DummySource`), `IngestionService` (stores raw data) and `DeviceRegistry` (connected devices). |
| `app/processing` | `Processor` interface, `ProcessingEngine` (scheduling) and the concrete processors. |
| `app/trials` | `TrialService`: trial use cases, the measurements of a trial, its live feed. |
| `app/api` | FastAPI routes and their schemas, kept apart from the domain. |
| `app/services.py` | Composition root, the only place that picks concrete classes. |

Dependencies only point inwards: `domain` imports nothing, `storage` only knows `domain`, and so on.
Changing a database means writing a new repository, with nothing else to touch.

## Trials

A trial goes `created → recording ⇄ paused → completed`. Each recording period is a *segment*
(device + start/stop), so a trial's data is simply "what its device sent during its segments":
the device never needs to know about trials. A device can only be recorded by one trial at a time.

| Endpoint | |
| --- | --- |
| `GET /trials?q=` | List, newest first. `q` searches titles and subject names. |
| `POST /trials` | Create: `{"title", "description"?, "subject"?: {"name", "age", "sex", "culture"}}`. |
| `GET /trials/{id}` | One trial, with its segments. |
| `PUT /trials/{id}` | Replace its details (title, description, subject). Allowed in any status, even saved. |
| `POST /trials/{id}/start` | Start or resume data intake: `{"device_id"}`. |
| `POST /trials/{id}/stop` | Stop intake, can be resumed. |
| `POST /trials/{id}/complete` | Stop intake for good (save). |
| `GET /trials/{id}/measurements?since=` | Raw and processed measurements of the trial. |
| `WS /trials/{id}/live?since=` | Measurements since `since`, then live ones while recording. |
| `WS /trials/events` | Every trial, each time it changes (creation, edit, status). |
| `GET /devices` | Devices currently connected. |

Watching is open to everyone. Everything that changes a trial (`POST`/`PUT` above) needs an
operator session: `POST /auth/operator {"password"}` returns a token, sent as
`Authorization: Bearer <token>`. Tokens are stateless and signed (`app/auth.py`), and they expire after
`POLYGRAPHE_OPERATOR_SESSION_HOURS`. The password is `POLYGRAPHE_OPERATOR_PASSWORD` (`dummy` by default).

Invalid transitions and busy devices answer `409`, unknown trials `404`. Interactive docs are at
`/docs`; the interface generates its TypeScript types from `/openapi.json`.

## Device protocol

Connect to `ws://<server>:8000/ws/devices/<device_id>?token=<POLYGRAPHE_DEVICE_TOKEN>` (or send
the token as an `Authorization: Bearer <token>` header). A wrong token closes the connection with code 1008.

Each text frame is one JSON message or a JSON array of messages:

```json
{"type": "heart_rate", "value": 72.5}
{"type": "gsr", "fields": {"conductance": 3.1, "raw": 512}, "timestamp": 1727600000123}
[{"type": "spo2", "value": 98}, {"type": "breathing_rate", "value": 14}]
```

- `type`: any name (`[A-Za-z0-9_.-]`). Unknown types are stored too, so the firmware can
  send new data before the server knows what to do with it.
- `value` **or** `fields`: a single value, or several named values. A value is a number, a boolean or
  a string (e.g. `{"type": "oximeter_status", "fields": {"status": "no_finger", "hr_valid": false}}`);
  only numbers are charted by the interface.
- `timestamp` (optional): ISO 8601 or Unix epoch in s/ms. Defaults to the time the frame arrives.
- `tags` (optional): string metadata, e.g. `{"sensor": "max30102"}`.

Invalid frames are skipped. The server answers with `{"status": "error", "detail": ...}` and keeps the connection open.

## Devices: events and commands

Besides measurements, a device and the website talk to each other through the server, over the
same device websocket.

**Events** (device → server) are what a device says about itself, as opposed to what it
measures: its state, a log line, the results of a test, a live signal. A frame may mix them with
measurements:

```json
{"event": "oximeter.state", "data": {"mode": "cycle", "phase": "ir"}, "retain": "latest"}
```

They are not stored in the database. The server (`app/control/hub.py`) keeps what `retain` asks
for (`history`, the default: every occurrence, up to 400; `latest`: only the last one; `none`:
nothing, for live streams) and relays each event to the watchers of the device.

**Commands** (website → device) are forwarded to the device's websocket as
`{"command": "oximeter.diagnose", "id": "ab12cd34", "args": {...}}`. The device answers with an
`ack` event (`id`, `command`, `ok`, `error`) and then reports what it does through its events.

**Who decides when a device measures.** A device boots idle and measures only when told to
(`acquisition.set`). A trial starting its recording tells its device to *record*; stopping,
pausing or completing the trial tells it to go *idle* (`app/control/acquisition.py`). Because a
device can reboot or reconnect, what it reports (`device.acquisition`) is also checked against
the trials whenever it connects or changes: a trial records it but it is not recording, it is told
to record; it records for no trial, it is told to go idle. A device only *previewing* (the operator
checking the sensors) is left alone.

| Endpoint | |
| --- | --- |
| `WS /devices/{id}/live` | A `snapshot` first (latest state and recent history), then every `event` and `connection` change. Open to everyone. |
| `POST /devices/{id}/commands` | `{"command": name, "args": {...}}`, operator only. `202` with the command id; `404` if the device is not connected or takes no commands (the simulator). |
| `GET /devices` | Connected devices, with `controllable`. |

## The oximeter is processed here

The ESP32 processes nothing: it sends every sample the photodiodes give, and the server computes
everything (`app/processing/oximetry/`):

1. The device sends `oximeter.raw` events, ten samples at a time: for each sample the block id,
   which LED was on (0 dark, 1 IR, 2 red, 3 held by hand), whether the signal had settled, and the
   DC and AC volts of both photodiodes; per batch the gain of each AC amplifier and the LED
   currents.
2. Samples are assembled into blocks. A *sliding window* over the settled part of the current
   block is analysed every 2 seconds, once 5 seconds are available, instead of one analysis per
   block: results come every few seconds (the old on-board design gave at most one per 28 s cycle).
3. `dsp.py` (the algorithm tuned on real data, ported from the firmware): zero-phase 0.5-4 Hz
   band-pass, edge trimming, spike clipping, harmonic-sum spectrum cross-checked with a beat count,
   pulse amplitude, and a **quality** (0 to 1) that requires both a dominant periodic peak and a
   signal-to-noise ratio above what noise alone produces. Both photodiodes and both LEDs feed the
   heart rate; the SpO2 is the ratio of ratios on the broadband photodiode, current window against
   the latest block of the other LED, at the same heart rate, then `A - B * R` (A and B are the
   oximeter's settings).
4. `tracking.py`: one Kalman filter per quantity. Each estimate is weighted by its quality, an
   estimate far from what the recent ones predict is set aside unless several in a row agree, and
   the value drifts only slowly. It leans very slowly toward what is physiologically usual (the
   prior; for the SpO2, 97 ± 2.5 %), so with little evidence the value stays near the usual range,
   while enough clean evidence overrides it; the output is clipped to the range the quantity can
   have (SpO2 80-100 %, heart rate 40-180 bpm). An estimate with too little quality is ignored,
   and a value not confirmed for 20 s is withdrawn: nothing is reported without a signal. Every
   value carries its unadjusted estimate (`raw`) and a `quality`.
5. Outputs: the live waveform and the latest result go to the website (`oximeter.samples`,
   `oximeter.result` events). **Only while a trial records the device** the raw samples are stored
   (`oximeter_raw`, 50 per second, left out of the trial endpoint unless `?include_bulk=true`) and
   the results are stored as processed `heart_rate`, `spo2` and `oximeter_status` measurements.
   Checking the sensors stores nothing.

The skin conductance works the same way: the device sends the voltage, the server computes the
conductance and resistance (`app/processing/gsr.py`) from the module's no-contact voltage, which it
measures as the highest voltage seen over the last five minutes (`POLYGRAPHE_GSR_OPEN_CIRCUIT_MV`
pins it).

## Firmware updates

The operator uploads an ESP32 application image (`POST /firmware`, the raw bytes as the body); the
server keeps it under `POLYGRAPHE_FIRMWARE_DIR` (a volume in the compose file), named by its
SHA-256. `GET /firmware` lists them, `GET /firmware/{id}/download` serves one (to the device with
its token, or to the operator), `DELETE /firmware/{id}` removes one, and `POST
/devices/{id}/firmware` tells a connected device to install one: the command carries the MD5 the
device checks its download against.

## Extending

**New processed data**: subclass `WindowedProcessor` (reads the last `window` of raw data, writes
the result to `PROCESSED`) and implement `process()`:

```python
class BreathingRateStatsProcessor(WindowedProcessor):
    name = "breathing_rate_stats"
    input_kinds = frozenset({kinds.BREATHING_RATE})
    window = timedelta(seconds=60)

    def process(self, data: list[Measurement]) -> Sequence[Measurement]: ...
```

Then add it to `default_processors()` in `app/processing/processors/__init__.py`. To fetch
data from somewhere else (e.g. combine several kinds, or read earlier processed output), or to
store results elsewhere, subclass `Processor` directly and override `fetch` / `store`.

To give the new data a nice label and unit in the interface, add it to
`frontend/src/features/measurements/kinds.ts` (it is displayed even if you don't).

**New simulated sensor**: subclass `SignalGenerator` in `app/ingestion/dummy/generators.py` and
add it to `default_generators()`.

**New kind of source** (serial port, file replay...): subclass `DataSource` and implement
`stream()`. Hand it to `IngestionService.consume()`, or list it in `Services.background_sources()`.
