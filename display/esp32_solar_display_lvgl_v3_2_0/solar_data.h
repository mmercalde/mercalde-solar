// solar_data.h - what the display knows, and how it reads it out of the Pi5's JSON.
//
// Kept apart from the sketch so the parsing can be compiled and tested on a PC
// against a real /data payload. Works with ArduinoJson 6 and 7.
#pragma once
#include <stdint.h>
#include <ArduinoJson.h>

// AGS "Auto Generator Action" (AGS Modbus spec 2.3), as the dashboard reads it.
#define GEN_ACT_RUNNING 9
#define GEN_ACT_UNKNOWN 255

struct SolarData {
  int32_t  acPower1 = 0;
  int32_t  acPower2 = 0;
  uint32_t chargePower1 = 0;
  uint32_t chargePower2 = 0;
  uint32_t chargePower3 = 0;
  float    batteryVoltage = 0.0f;
  uint32_t batterySOC = 0;          // the Battery Monitor's own figure
  bool     voltageOk = true;
  bool     socOk = true;
  int32_t  battPower = 0;           // + charging, - discharging
  bool     battPowerValid = false;
  uint32_t mppt80Power = 0;
  uint32_t southPower = 0;
  uint32_t westPower = 0;
  uint16_t mep803aMode = 0;         // 0 off, 1 on, 2 auto
  uint16_t kubotaMode = 0;
  uint16_t mepAction = GEN_ACT_UNKNOWN;
  uint16_t kubotaAction = GEN_ACT_UNKNOWN;
  uint16_t mepRate = 0;             // charge rate %, live
  uint16_t kubotaRate = 0;
  bool     mepFault = false;
  bool     kubotaFault = false;
  bool     mepAgsOnline = true;
  bool     kubotaAgsOnline = true;
  bool     autoGenEnabled = true;
  bool     dataValid = false;
  // The agent's usable % (0% = 52.0 V), which is what the dashboard's battery
  // ring shows. Not valid until /history/api/usable has answered with one.
  float    usablePct = 0.0f;
  bool     usableValid = false;
};

// A generator counts as running when the AGS says it is turning, or when it
// has been switched ON and the AGS has not reported yet.
static inline bool genIsRunning(uint16_t mode, uint16_t action) {
  if (action == GEN_ACT_RUNNING) return true;
  return mode == 1 && action == GEN_ACT_UNKNOWN;
}
static inline bool genIsStarting(uint16_t a) {
  return a == 0 || a == 1 || a == 2 || a == 3 || a == 4 || a == 11;
}
static inline bool genIsStopping(uint16_t a) {
  return a == 5 || a == 6 || a == 7 || a == 8;
}

// The Pi5's /data is several kilobytes and grows. Only these keys are kept, so
// the document stays small whatever else the dashboard adds.
static inline bool parseSolarJson(const char* json, SolarData& d) {
  static StaticJsonDocument<768> filter;
  static StaticJsonDocument<2048> doc;
  if (filter.isNull()) {
    static const char* const KEYS[] = {
      "acPower1", "acPower2", "chargePower1", "chargePower2", "chargePower3",
      "batteryVoltage", "batterySOC", "batteryVoltageOk", "batterySocOk",
      "battPower", "mppt80PVPower", "southArrayPVPower", "westArrayPVPower",
      "mep803aMode", "kubotaMode", "mep803aAction", "kubotaAction",
      "mepChargeRateLive", "kubotaChargeRateLive", "mepFault", "kubotaFault",
      "mepAgsOnline", "kubotaAgsOnline", "autoGenEnabled"};
    for (unsigned i = 0; i < sizeof(KEYS) / sizeof(KEYS[0]); i++) filter[KEYS[i]] = true;
  }
  doc.clear();
  DeserializationError err = deserializeJson(doc, json, DeserializationOption::Filter(filter));
  if (err) return false;

  d.acPower1 = doc["acPower1"] | 0;
  d.acPower2 = doc["acPower2"] | 0;
  d.chargePower1 = doc["chargePower1"] | 0;
  d.chargePower2 = doc["chargePower2"] | 0;
  d.chargePower3 = doc["chargePower3"] | 0;
  d.batteryVoltage = doc["batteryVoltage"] | 0.0f;
  d.batterySOC = doc["batterySOC"] | 0;
  d.voltageOk = doc["batteryVoltageOk"] | true;
  d.socOk = doc["batterySocOk"] | true;
  d.battPowerValid = !doc["battPower"].isNull();
  d.battPower = d.battPowerValid ? (int32_t)doc["battPower"].as<float>() : 0;
  d.mppt80Power = doc["mppt80PVPower"] | 0;
  d.southPower = doc["southArrayPVPower"] | 0;
  d.westPower = doc["westArrayPVPower"] | 0;
  d.mep803aMode = doc["mep803aMode"] | 0;
  d.kubotaMode = doc["kubotaMode"] | 0;
  d.mepAction = doc["mep803aAction"] | GEN_ACT_UNKNOWN;
  d.kubotaAction = doc["kubotaAction"] | GEN_ACT_UNKNOWN;
  d.mepRate = doc["mepChargeRateLive"] | 0;
  d.kubotaRate = doc["kubotaChargeRateLive"] | 0;
  d.mepFault = doc["mepFault"] | false;
  d.kubotaFault = doc["kubotaFault"] | false;
  d.mepAgsOnline = doc["mepAgsOnline"] | true;
  d.kubotaAgsOnline = doc["kubotaAgsOnline"] | true;
  d.autoGenEnabled = doc["autoGenEnabled"] | true;
  d.dataValid = true;
  return true;
}

// /history/api/usable: {"usable_pct": 41, ...}, or usable_pct null before the
// agent has an anchor. Anything else leaves the display on the monitor's SOC.
static inline bool parseUsableJson(const char* json, SolarData& d) {
  static StaticJsonDocument<64> filter;
  static StaticJsonDocument<256> doc;
  if (filter.isNull()) filter["usable_pct"] = true;
  doc.clear();
  d.usableValid = false;
  if (deserializeJson(doc, json, DeserializationOption::Filter(filter))) return false;
  if (doc["usable_pct"].isNull()) return false;
  d.usablePct = doc["usable_pct"].as<float>();
  d.usableValid = true;
  return true;
}
