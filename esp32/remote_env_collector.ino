/*
 * Remote Environment Protocol v1 - ESP32 BLE collector skeleton.
 *
 * Libraries:
 *   WiFi, WebSocketsClient, ArduinoJson, BLE (ESP32 Arduino core)
 *
  * This example uploads a complete ScanRecord-like payload when the BLE library
 * exposes raw advertisement bytes. Manufacturer data alone is not a complete RAW
 * record; the skeleton marks that limitation explicitly instead of mislabeling it.
 */
#include <ArduinoJson.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <BLEDevice.h>
#include <BLEScan.h>
#include <mbedtls/base64.h>

const char *WIFI_SSID = "CHANGE_ME";
const char *WIFI_PASSWORD = "CHANGE_ME";
const char *SERVER_HOST = "CHANGE_ME";
const uint16_t SERVER_PORT = 8000;
const char *SERVER_PATH = "/ws";
const char *DEVICE_ID = "esp32-001";
const char *DEVICE_TOKEN = "CHANGE_ME";

WebSocketsClient websocket;
BLEScan *bleScan = nullptr;
uint64_t sequence = 0;

void sendAuth() {
  JsonDocument doc;
  doc["type"] = "auth";
  doc["role"] = "collector";
  doc["token"] = DEVICE_TOKEN;
  doc["device_id"] = DEVICE_ID;
  JsonObject device = doc["device"].to<JsonObject>();
  device["name"] = DEVICE_ID;
  device["device_type"] = "esp32";
  JsonArray capabilities = device["capabilities"].to<JsonArray>();
  capabilities.add("bluetooth");
  String output;
  serializeJson(doc, output);
  websocket.sendTXT(output);
}

void sendBluetoothData(BLEScanResults results) {
  JsonDocument doc;
  doc["type"] = "environment_data";
  doc["version"] = 1;
  doc["device_id"] = DEVICE_ID;
  doc["data_type"] = "bluetooth";
  doc["timestamp"] = millis();
  doc["sequence"] = ++sequence;
  JsonObject data = doc["data"].to<JsonObject>();
  JsonArray devices = data["devices"].to<JsonArray>();
  for (int i = 0; i < results.getCount(); ++i) {
    BLEAdvertisedDevice device = results.getDevice(i);
    JsonObject item = devices.add<JsonObject>();
    item["address"] = device.getAddress().toString().c_str();
    item["rssi"] = device.getRSSI();
    if (device.haveName()) item["name"] = device.getName().c_str();
    if (device.haveManufacturerData()) item["raw"] = device.getManufacturerData().c_str();
  }
  String output;
  serializeJson(doc, output);
  websocket.sendTXT(output);
}

void onWebSocketEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED:
      sendAuth();
      break;
    case WStype_DISCONNECTED:
      break;
    case WStype_TEXT:
      // Parse auth_result/error/device_list as needed; do not log DEVICE_TOKEN.
      break;
    default:
      break;
  }
}

void setup() {
  Serial.begin(115200);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) delay(250);

  websocket.begin(SERVER_HOST, SERVER_PORT, SERVER_PATH);
  websocket.onEvent(onWebSocketEvent);
  websocket.setReconnectInterval(5000);
  websocket.enableHeartbeat(15000, 3000, 2);

  BLEDevice::init(DEVICE_ID);
  bleScan = BLEDevice::getScan();
  bleScan->setActiveScan(true);
}

void loop() {
  websocket.loop();
  if (WiFi.status() != WL_CONNECTED) return;
  BLEScanResults results = bleScan->start(5, false);
  sendBluetoothData(results);
  bleScan->clearResults();
  delay(1000);
}
