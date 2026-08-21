# ESP32 Collector Example

`remote_env_collector.ino` is a protocol-oriented Arduino example. Configure WiFi,
WebSocket URL, `device_id`, and device Token in the sketch before flashing. The BLE scan
payload is intentionally kept as an opaque `data` object and can be extended without
changing the server transport.

The example uses `millis()` as a monotonic device timestamp. For production collectors,
replace it with a synchronized Unix epoch millisecond clock after SNTP time sync.