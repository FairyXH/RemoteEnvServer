/*
 * Remote Environment Protocol v1 - ESP32 simulated collector.
 *
 * This sketch does not require BLE/WiFi scan hardware data. After connecting and
 * authenticating, it periodically generates random Bluetooth, WiFi, and Cell
 * envelopes and uploads them to the Python server.
 *
 * Libraries:
 *   WiFi, WebSocketsClient, ArduinoJson
 *
 * ESP32 configuration:
 *   1. Set WIFI_SSID / WIFI_PASSWORD.
 *   2. Set SERVER_HOST to the computer's LAN IP, not 127.0.0.1.
 *   3. Create a device Token in the server Dashboard or POST /api/tokens.
 *   4. Set DEVICE_ID and DEVICE_TOKEN to the matching pair.
 *
 * For HTTPS/WSS deployment, replace websocket.begin(...) with the secure
 * WebSocketsClient setup required by the installed library version.
 */
#include <ArduinoJson.h>
#include <WebSocketsClient.h>
#include <WiFi.h>

const char *WIFI_SSID = "CHANGE_ME";
const char *WIFI_PASSWORD = "CHANGE_ME";
const char *SERVER_HOST = "192.168.1.100";
const uint16_t SERVER_PORT = 8000;
const char *SERVER_PATH = "/ws";
const char *DEVICE_ID = "esp32-sim-001";
const char *DEVICE_TOKEN = "rev1_CHANGE_ME";
const uint32_t UPLOAD_INTERVAL_MS = 3000;

WebSocketsClient websocket;
uint64_t sequenceBluetooth = 0;
uint64_t sequenceWifi = 0;
uint64_t sequenceCell = 0;
uint32_t lastUploadMs = 0;
bool authenticated = false;

void sendJson(JsonDocument &doc) {
  String output;
  serializeJson(doc, output);
  websocket.sendTXT(output);
}

void sendAuth() {
  JsonDocument doc;
  doc["type"] = "auth";
  doc["role"] = "collector";
  doc["token"] = DEVICE_TOKEN;
  doc["device_id"] = DEVICE_ID;
  JsonObject device = doc["device"].to<JsonObject>();
  device["name"] = DEVICE_ID;
  device["device_type"] = "esp32-simulator";
  JsonArray capabilities = device["capabilities"].to<JsonArray>();
  capabilities.add("bluetooth");
  capabilities.add("wifi");
  capabilities.add("cell");
  sendJson(doc);
}

void addEnvelopeHeader(JsonDocument &doc, const char *dataType, uint64_t sequence) {
  doc["type"] = "environment_data";
  doc["version"] = 1;
  doc["device_id"] = DEVICE_ID;
  doc["data_type"] = dataType;
  // millis() is monotonic but not Unix time. Replace with SNTP epoch time for production.
  doc["timestamp"] = millis();
  doc["sequence"] = sequence;
}

void sendBluetoothData() {
  JsonDocument doc;
  addEnvelopeHeader(doc, "bluetooth", ++sequenceBluetooth);
  JsonObject data = doc["data"].to<JsonObject>();
  data["raw"] = "simulated-bluetooth-scan";
  JsonArray devices = data["devices"].to<JsonArray>();
  int count = random(1, 5);
  for (int i = 0; i < count; ++i) {
    JsonObject item = devices.add<JsonObject>();
    char address[18];
    snprintf(address, sizeof(address), "02:00:00:%02X:%02X:%02X", random(256), random(256), random(256));
    char name[32];
    snprintf(name, sizeof(name), "Sim-BLE-%02d", i + 1);
    item["name"] = name;
    item["address"] = address;
    item["rssi"] = random(-92, -38);
    item["uuid"] = "0000180d-0000-1000-8000-00805f9b34fb";
    JsonArray serviceUuids = item["serviceUuids"].to<JsonArray>();
    serviceUuids.add("0000180d-0000-1000-8000-00805f9b34fb");
    JsonObject manufacturerData = item["manufacturerData"].to<JsonObject>();
    manufacturerData["76"] = "0215";
    JsonObject serviceData = item["serviceData"].to<JsonObject>();
    serviceData["0000180d-0000-1000-8000-00805f9b34fb"] = "01020304";
    item["rawHex"] = "0201060AFF4C000215111213141516171819";
    item["rawLength"] = 18;
    item["raw"] = "AgEGCv9MAAIVERITFBUWFxgZ";
  }
  sendJson(doc);
}

void sendWifiData() {
  JsonDocument doc;
  addEnvelopeHeader(doc, "wifi", ++sequenceWifi);
  JsonObject data = doc["data"].to<JsonObject>();
  data["raw"] = "simulated-wifi-scan";
  JsonArray networks = data["networks"].to<JsonArray>();
  int count = random(2, 7);
  for (int i = 0; i < count; ++i) {
    JsonObject item = networks.add<JsonObject>();
    char ssid[32];
    snprintf(ssid, sizeof(ssid), "SimWiFi-%02d", i + 1);
    char bssid[18];
    snprintf(bssid, sizeof(bssid), "12:34:56:%02X:%02X:%02X", random(256), random(256), random(256));
    item["ssid"] = ssid;
    item["bssid"] = bssid;
    item["rssi"] = random(-88, -35);
    item["frequency"] = (i % 2 == 0) ? 2412 : 5180;
    item["capabilities"] = "[WPA2-PSK-CCMP]";
  }
  sendJson(doc);
}

void sendCellData() {
  JsonDocument doc;
  addEnvelopeHeader(doc, "cell", ++sequenceCell);
  JsonObject data = doc["data"].to<JsonObject>();
  data["raw"] = "simulated-cell-scan";
  JsonArray entries = data["entries"].to<JsonArray>();
  int count = random(1, 4);
  for (int i = 0; i < count; ++i) {
    JsonObject item = entries.add<JsonObject>();
    item["type"] = (i == 0) ? "LTE" : "NR";
    item["mcc"] = 460;
    item["mnc"] = 11;
    item["tac"] = random(1000, 65000);
    item["ci"] = random(100000, 268000000);
    item["pci"] = random(0, 503);
    item["rsrp"] = random(-115, -75);
  }
  sendJson(doc);
}

void uploadSimulatedData() {
  sendBluetoothData();
  sendWifiData();
  sendCellData();
}

void onWebSocketEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED:
      authenticated = false;
      sendAuth();
      break;
    case WStype_DISCONNECTED:
      authenticated = false;
      break;
    case WStype_TEXT: {
      JsonDocument doc;
      DeserializationError error = deserializeJson(doc, payload, length);
      if (error) return;
      const char *messageType = doc["type"] | "";
      if (strcmp(messageType, "auth_result") == 0) {
        authenticated = doc["success"] | false;
      } else if (strcmp(messageType, "error") == 0) {
        authenticated = false;
      }
      break;
    }
    default:
      break;
  }
}

void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t started = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - started < 20000) {
    delay(250);
  }
}

void setup() {
  Serial.begin(115200);
  randomSeed((uint32_t)esp_random());
  connectWifi();

  websocket.begin(SERVER_HOST, SERVER_PORT, SERVER_PATH);
  websocket.onEvent(onWebSocketEvent);
  websocket.setReconnectInterval(5000);
  websocket.enableHeartbeat(15000, 3000, 2);
}

void loop() {
  connectWifi();
  websocket.loop();
  if (!authenticated) return;

  uint32_t now = millis();
  if (now - lastUploadMs >= UPLOAD_INTERVAL_MS) {
    lastUploadMs = now;
    uploadSimulatedData();
  }
}
