import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from remote_env_server.app import create_app
from esp32.simulated_collector import send_payload


def test_device_token_can_authenticate_and_upload_data(tmp_path):
    with TestClient(create_app(database_path=tmp_path / "test.sqlite3")) as client:
        assert client.post("/admin/setup", json={"password": "test-password-123", "password_confirm": "test-password-123"}).status_code == 200
        assert client.post("/admin/login", json={"password": "test-password-123"}).status_code == 200
        created = client.post(
            "/api/tokens",
            json={"kind": "device", "device_id": "esp32-sim-001", "label": "simulator"},
        ).json()
        token = created["token"]

        with client.websocket_connect("/ws") as websocket:
            websocket.send_json(
                {
                    "type": "auth",
                    "role": "collector",
                    "token": token,
                    "device_id": "esp32-sim-001",
                    "device": {
                        "name": "ESP32 Simulator",
                        "device_type": "esp32-simulator",
                        "capabilities": ["bluetooth", "wifi", "cell"],
                    },
                }
            )
            assert websocket.receive_json()["type"] == "auth_result"
            assert websocket.receive_json()["type"] == "device_list"
            websocket.send_json(
                {
                    "type": "environment_data",
                    "version": 1,
                    "device_id": "esp32-sim-001",
                    "data_type": "wifi",
                    "timestamp": 1755745200123,
                    "sequence": 1,
                    "data": {"raw": "simulated", "networks": []},
                }
            )

        dashboard = client.get("/api/dashboard").json()
        assert dashboard["stats"]["data_messages"] == 1
        assert dashboard["devices"][0]["device_id"] == "esp32-sim-001"


def test_simulated_collector_reports_server_error_immediately():
    class FakeSocket:
        def __init__(self):
            self.sent = []

        async def send(self, payload):
            self.sent.append(json.loads(payload))

        async def recv(self):
            return json.dumps(
                {
                    "type": "error",
                    "code": "sequence_rejected",
                    "message": "sequence is not newer",
                    "retryable": True,
                }
            )

    payload = {"data_type": "wifi", "sequence": 1}
    with pytest.raises(RuntimeError, match="sequence_rejected sequence is not newer"):
        asyncio.run(send_payload(FakeSocket(), payload))


def test_simulated_bluetooth_contains_classic_metadata_and_raw_contract():
    from esp32.simulated_collector import random_bluetooth

    devices = [device for _ in range(40) for device in random_bluetooth()["devices"]]
    assert devices
    assert {device["mode"] for device in devices} <= {"ble", "classic", "dual"}
    assert all("classOfDevice" in device and "classicRssi" in device for device in devices)
    assert any(device["mode"] == "classic" for device in devices)
    assert any(device["mode"] in {"ble", "dual"} and device["raw"] and device["rawLength"] > 0 for device in devices)
