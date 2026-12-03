#if defined(ESP32)

#include <WiFi.h>
#ifdef WIFI_SSID_2
#include <WiFiMulti.h>
#endif

#include "config.h"
#include "platform/Platform.h"

namespace platform {

const char* name() { return "ESP32"; }

void begin() {
  // Do not write the WiFi credentials to flash on every boot.
  WiFi.persistent(false);
}

String chipId() { return String(static_cast<uint32_t>(ESP.getEfuseMac() >> 16), HEX); }

#ifdef WIFI_SSID_2
// A second network (e.g. a phone hotspot), tried when the first is out of reach: define
// WIFI_SSID_2 and WIFI_PASSWORD_2 in secrets.h.
WiFiMulti wifiMulti;
uint32_t lastAttempt = 0;
#endif

void wifiBegin(const char* ssid, const char* password, const char* hostname) {
  WiFi.setHostname(hostname);  // Must come before the WiFi starts.
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
#ifdef WIFI_SSID_2
  wifiMulti.addAP(ssid, password);
  wifiMulti.addAP(WIFI_SSID_2, WIFI_PASSWORD_2);
  wifiMulti.run(10000);
#else
  WiFi.begin(ssid, password);
#endif
}

bool wifiConnected() {
#ifdef WIFI_SSID_2
  // Picks whichever known network is in range, retrying every 10 s while there is none.
  if (WiFi.status() != WL_CONNECTED && millis() - lastAttempt >= 10000) {
    lastAttempt = millis();
    wifiMulti.run(5000);
  }
#endif
  return WiFi.status() == WL_CONNECTED;
}

String localIp() { return WiFi.localIP().toString(); }

int wifiRssi() { return WiFi.RSSI(); }

uint32_t readMillivolts(uint8_t pin) {
  // Calibrated by the core, 0 to about 3.1 V with the default attenuation.
  return analogReadMilliVolts(pin);
}

}  // namespace platform

#endif
