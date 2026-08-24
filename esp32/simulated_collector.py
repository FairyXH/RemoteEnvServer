"""Interactive simulated ESP32 Collector.

This script uses the same WebSocket protocol as the Arduino simulator, but runs on
Windows/Linux and prompts for the server, Device ID, and Device Token at startup.
It is useful for validating the complete server -> Android consumer path before
flashing a physical ESP32.
"""
from __future__ import annotations

import asyncio
import argparse
import base64
import json
import random
import time
from urllib.parse import urlparse

import websockets



def normalize_ws_url(value: str) -> str:
    value = value.strip().rstrip("/")
    if value.startswith(("ws://", "wss://")):
        return value
    if value.startswith("https://"):
        value = "wss://" + value.removeprefix("https://")
    elif value.startswith("http://"):
        value = "ws://" + value.removeprefix("http://")
    else:
        value = "ws://" + value
    return value if value.endswith("/ws") else value + "/ws"


def auth_message(device_id: str, token: str) -> dict:
    return {
        "type": "auth",
        "role": "collector",
        "token": token,
        "device_id": device_id,
        "device": {
            "name": device_id,
            "device_type": "esp32-simulator",
            "capabilities": ["bluetooth", "wifi", "cell"],
        },
    }


def envelope(device_id: str, data_type: str, sequence: int, data: dict) -> dict:
    return {
        "type": "environment_data",
        "version": 1,
        "device_id": device_id,
        "data_type": data_type,
        "timestamp": int(time.time() * 1000),
        "sequence": sequence,
        "data": data,
    }


def random_bluetooth() -> dict:
    devices = []
    count = max(2, random.randint(1, 4))
    for index in range(count):
        # Simulate a complete ScanRecord-like AD payload, not only manufacturer data.
        raw_hex = "020106" + "0AFF4C000215" + "%024X" % random.randrange(1 << 96) + "0001C5"
        raw_bytes = bytes.fromhex(raw_hex)
        raw_base64 = base64.b64encode(raw_bytes).decode("ascii")
        mode = ("classic", "dual", "ble")[index % 3]
        device = {
            "name": f"Sim-BT-{index + 1}",
            "address": "02:00:00:%02X:%02X:%02X" % tuple(random.randrange(256) for _ in range(3)),
            "rssi": random.randint(-92, -38),
            "mode": mode,
            "classicRssi": random.randint(-88, -36),
            "classOfDevice": random.choice((2360324, 7936, 524)),
        }
        if mode != "classic":
            device.update(
                {
                    "txPower": random.randint(-8, 4),
                    "uuid": "0000180d-0000-1000-8000-00805f9b34fb",
                    "serviceUuids": ["0000180d-0000-1000-8000-00805f9b34fb"],
                    "manufacturerData": {"76": "0215" + raw_hex[14:-6]},
                    "serviceData": {"0000180d-0000-1000-8000-00805f9b34fb": "01020304"},
                    "rawHex": raw_hex,
                    "rawLength": len(raw_bytes),
                    "raw": raw_base64,
                }
            )
        devices.append(device)
    return {"devices": devices}


def random_wifi() -> dict:
    networks = []
    for index in range(random.randint(2, 6)):
        networks.append(
            {
                "ssid": f"SimWiFi-{index + 1}",
                "bssid": "12:34:56:%02X:%02X:%02X" % tuple(random.randrange(256) for _ in range(3)),
                "rssi": random.randint(-88, -35),
                "frequency": 2412 if index % 2 == 0 else 5180,
                "capabilities": "[WPA2-PSK-CCMP]",
            }
        )
    return {"raw": "simulated-wifi-scan", "networks": networks}


def random_cell() -> dict:
    entries = []
    for index in range(random.randint(1, 3)):
        entries.append(
            {
                "type": "LTE" if index == 0 else "NR",
                "mcc": 460,
                "mnc": 11,
                "tac": random.randint(1000, 65000),
                "ci": random.randint(100000, 268000000),
                "pci": random.randint(0, 503),
                "rsrp": random.randint(-115, -75),
            }
        )
    return {"raw": "simulated-cell-scan", "entries": entries}


async def send_payload(socket, payload):
    await socket.send(json.dumps(payload, separators=(",", ":")))
    while True:
        response = json.loads(await asyncio.wait_for(socket.recv(), timeout=5))
        if response.get("type") == "data_result" and response.get("sequence") == payload["sequence"]:
            if not response.get("success"):
                raise RuntimeError(response.get("message", response))
            return response
        if response.get("type") == "error":
            raise RuntimeError(
                f"server rejected {payload['data_type']} sequence={payload['sequence']}: "
                f"{response.get('code', 'unknown_error')} {response.get('message', '')}".strip()
            )


async def run(server: str, device_id: str, token: str, interval: float) -> None:
    url = normalize_ws_url(server)
    # The server requires a strictly increasing sequence per (device_id, data_type)
    # and keeps the latest value across reconnects. Start above any sequence from
    # an earlier process invocation instead of resetting to 1 on every launch.
    sequence_seed = int(time.time() * 1000)
    sequences = {"bluetooth": sequence_seed, "wifi": sequence_seed, "cell": sequence_seed}
    print(f"Connecting to {url} as {device_id} ...")
    while True:
        try:
            async with websockets.connect(
                url,
                ping_interval=15,
                ping_timeout=10,
                close_timeout=5,
                max_size=1 << 20,
            ) as socket:
                await socket.send(json.dumps(auth_message(device_id, token), separators=(",", ":")))
                auth = json.loads(await socket.recv())
                if auth.get("type") != "auth_result" or not auth.get("success"):
                    raise RuntimeError(f"collector authentication failed: {auth.get('message', auth)}")
                print("Authenticated. Press Ctrl+C to stop.")
                while True:
                    for data_type, generator in (
                        ("bluetooth", random_bluetooth),
                        ("wifi", random_wifi),
                        ("cell", random_cell),
                    ):
                        sequences[data_type] += 1
                        payload = envelope(device_id, data_type, sequences[data_type], generator())
                        await send_payload(socket, payload)
                    print(
                        f"uploaded bluetooth={sequences['bluetooth']} "
                        f"wifi={sequences['wifi']} cell={sequences['cell']}"
                    )
                    await asyncio.sleep(interval)
        except KeyboardInterrupt:
            raise
        except websockets.exceptions.ConnectionClosed as error:
            print(f"Connection closed ({error}); reconnecting in 3 seconds...")
            await asyncio.sleep(3)
        except (TimeoutError, OSError, RuntimeError) as error:
            print(f"Upload failed ({error}); reconnecting in 3 seconds...")
            await asyncio.sleep(3)


def main() -> None:
    print("RemoteEnvServer simulated Collector")
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", default=None)
    parser.add_argument("--device-id", default=None)
    parser.add_argument("--token", default=None)
    parser.add_argument("--interval", type=float, default=None)
    args = parser.parse_args()
    server = args.server or input("Server WebSocket/HTTP URL [ws://127.0.0.1:8000/ws]: ").strip() or "ws://127.0.0.1:8000/ws"
    device_id = args.device_id or input("Device ID [collector-sim-001]: ").strip() or "collector-sim-001"
    token = args.token or input("Device Token: ").strip()
    if not token:
        raise SystemExit("Device Token is required")
    interval = max(0.5, args.interval if args.interval is not None else float(input("Upload interval seconds [3]: ").strip() or "3"))
    try:
        asyncio.run(run(server, device_id, token, interval))
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
