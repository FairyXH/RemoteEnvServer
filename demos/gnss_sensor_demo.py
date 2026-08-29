"""Finite RemoteEnvServer Collector demo for GNSS/GPS and sensor payloads.

The server validates the Environment Envelope fields and sequence ordering, but
intentionally treats ``data`` as an opaque JSON object. This demo therefore
proves transport and envelope acceptance, not physical sensor correctness.

Usage (PowerShell):
    $env:REMOTE_ENV_TOKEN = '<collector-token>'
    python -m demos.gnss_sensor_demo

A WSS certificate is not verified by default because the existing VirEnvTester
uses the same controlled-test behavior. Use --verify-tls for normal validation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import time
from collections.abc import Callable
from typing import Any

import websockets
from websockets.client import ClientConnection


DEFAULT_URL = "wss://sign.zhangfairy.ccwu.cc:13140/envser/ws"
DEFAULT_DEVICE_ID = "gnsstest"


def unix_ms() -> int:
    return int(time.time() * 1000)


def next_sequence(last: int) -> int:
    """Return a Unix-ms-based sequence that is strictly greater than last."""
    return max(unix_ms(), last + 1)


def envelope(device_id: str, data_type: str, sequence: int, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "environment_data",
        "version": 1,
        "device_id": device_id,
        "data_type": data_type,
        "timestamp": unix_ms(),
        "sequence": sequence,
        "data": data,
    }


def gnss_data(round_no: int) -> dict[str, Any]:
    latitude = 39.9042 + round_no * 0.0001
    longitude = 116.4074 + round_no * 0.0001
    return {
        "fix_at": unix_ms(),
        "provider": "gps",
        "latitude": latitude,
        "longitude": longitude,
        "altitude_m": 43.2 + round_no * 0.1,
        "accuracy_m": 5.8,
        "speed_mps": 1.2,
        "bearing_deg": 90.0,
        "satellites": 18,
        "fix_quality": "3d",
        "mocked": True,
        "source": "gnss_sensor_demo",
    }


def accelerometer_data(round_no: int) -> dict[str, Any]:
    return {
        "sensor": "accelerometer",
        "unit": "m/s2",
        "sampling_hz": 50.0,
        "samples": [
            {
                "timestamp": unix_ms(),
                "x": 0.01 + round_no * 0.001,
                "y": 9.80,
                "z": 0.12,
            }
        ],
        "source": "gnss_sensor_demo",
    }


def temperature_data(round_no: int) -> dict[str, Any]:
    return {
        "readings": [
            {
                "timestamp": unix_ms(),
                "sensor": "temperature",
                "value": 23.5 + round_no * 0.1,
                "unit": "degC",
            },
            {
                "timestamp": unix_ms(),
                "sensor": "humidity",
                "value": 45.2,
                "unit": "percent",
            },
        ],
        "source": "gnss_sensor_demo",
    }


async def receive_until(
    socket: ClientConnection,
    predicate: Callable[[dict[str, Any]], bool],
    timeout: float = 8.0,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError("timed out waiting for server response")
        raw = await asyncio.wait_for(socket.recv(), timeout=remaining)
        message = json.loads(raw)
        print("<-", json.dumps(message, ensure_ascii=False, separators=(",", ":")))
        if message.get("type") == "error":
            raise RuntimeError(
                f"server rejected message: {message.get('code')} {message.get('message')}"
            )
        if predicate(message):
            return message


async def upload(
    socket: ClientConnection,
    payload: dict[str, Any],
) -> dict[str, Any]:
    await socket.send(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return await receive_until(
        socket,
        lambda message: message.get("type") == "data_result"
        and message.get("sequence") == payload["sequence"],
    )


def make_ssl_context(verify_tls: bool) -> ssl.SSLContext:
    if verify_tls:
        return ssl.create_default_context()
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def run(url: str, device_id: str, token: str, rounds: int, verify_tls: bool) -> None:
    ssl_context = make_ssl_context(verify_tls)
    print(f"Connecting to {url} as collector device {device_id} ...")
    async with websockets.connect(
        url,
        ssl=ssl_context,
        ping_interval=15,
        ping_timeout=10,
        close_timeout=5,
        max_size=1 << 20,
    ) as socket:
        auth = {
            "type": "auth",
            "role": "collector",
            "token": token,
            "device_id": device_id,
            "device": {
                "name": "GNSS Sensor Demo",
                "device_type": "Python-Tester",
                "capabilities": [
                    "gnss",
                    "gps",
                    "sensor.accelerometer",
                    "sensor.temperature",
                ],
            },
        }
        await socket.send(json.dumps(auth, separators=(",", ":")))
        await receive_until(socket, lambda message: message.get("type") == "auth_result")
        await receive_until(socket, lambda message: message.get("type") == "device_list")
        print("Authenticated: server accepted collector role and device identity.")

        sequences = {
            "gnss": unix_ms(),
            "sensor.accelerometer": unix_ms(),
            "sensor.temperature": unix_ms(),
        }
        generators: list[tuple[str, Callable[[int], dict[str, Any]]]] = [
            ("gnss", gnss_data),
            ("sensor.accelerometer", accelerometer_data),
            ("sensor.temperature", temperature_data),
        ]
        for round_no in range(1, rounds + 1):
            print(f"\nRound {round_no}/{rounds}")
            for data_type, generator in generators:
                sequences[data_type] = next_sequence(sequences[data_type])
                payload = envelope(device_id, data_type, sequences[data_type], generator(round_no))
                result = await upload(socket, payload)
                if result.get("success") is not True:
                    raise RuntimeError(f"upload was not successful: {result}")
                print(
                    f"PASS data_type={data_type} sequence={payload['sequence']} "
                    f"result_sequence={result.get('sequence')}"
                )
        print("\nDEMO PASS: GNSS/GPS and sensor Envelopes were accepted by RemoteEnvServer.")
        print("The two rounds also demonstrate strictly increasing per-data_type sequences.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--device-id", default=DEFAULT_DEVICE_ID)
    parser.add_argument("--token", default=None, help="collector Token; defaults to REMOTE_ENV_TOKEN")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--verify-tls", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    token = args.token
    if not token:
        import os

        token = os.environ.get("REMOTE_ENV_TOKEN")
    if not token:
        raise SystemExit("Missing --token or REMOTE_ENV_TOKEN")
    if args.rounds < 1:
        raise SystemExit("--rounds must be at least 1")
    try:
        asyncio.run(run(args.url, args.device_id, token, args.rounds, args.verify_tls))
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
