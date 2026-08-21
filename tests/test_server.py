from __future__ import annotations

import json

from fastapi.testclient import TestClient

from remote_env_server.app import create_app


def make_client(tmp_path):
    return TestClient(create_app(database_path=tmp_path / "test.sqlite3"))


def create_token(client: TestClient, **payload) -> str:
    response = client.post("/api/tokens", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def auth_collector(ws, token: str, device_id: str = "esp32-001"):
    ws.send_json(
        {
            "type": "auth",
            "role": "collector",
            "token": token,
            "device_id": device_id,
            "device": {
                "name": "ESP32-001",
                "device_type": "esp32",
                "capabilities": ["bluetooth", "wifi"],
            },
        }
    )
    assert ws.receive_json()["type"] == "auth_result"


def test_dashboard_exposes_device_token_creation_form(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert "Create device token" in html
        assert "deviceId" in html

        response = client.post(
            "/api/tokens",
            json={"kind": "device", "device_id": "esp32-sim-001", "label": "simulator"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["kind"] == "device"
        assert body["device_id"] == "esp32-sim-001"
        assert body["token"].startswith("rev1_")


def test_token_is_hashed_and_authentication_is_required(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="android")
        listed = client.get("/api/tokens").json()["tokens"]
        assert listed[0]["enabled"] is True
        assert "token" not in listed[0]
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": "wrong"})
            assert ws.receive_json()["code"] == "invalid_token"
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": token})
            assert ws.receive_json()["type"] == "auth_result"
            assert ws.receive_json()["type"] == "device_list"


def test_device_data_is_cached_and_forwarded_to_subscriber(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="esp32-001", label="collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token)
            collector.receive_json()  # device_list broadcast
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            assert consumer.receive_json()["type"] == "auth_result"
            assert consumer.receive_json()["type"] == "device_list"
            consumer.send_json(
                {"type": "subscribe", "device_id": "esp32-001", "data_types": ["bluetooth"]}
            )
            assert consumer.receive_json()["type"] == "subscription_result"
            collector.send_json(
                {
                    "type": "environment_data",
                    "version": 1,
                    "device_id": "esp32-001",
                    "data_type": "bluetooth",
                    "timestamp": 1755745200123,
                    "sequence": 1,
                    "data": {"raw": "abc", "devices": [{"address": "AA:BB"}]},
                }
            )
            pushed = consumer.receive_json()
            assert pushed["type"] == "environment_data"
            assert pushed["cached"] is False
            assert pushed["data"]["devices"]

        with client.websocket_connect("/ws") as consumer:
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            consumer.receive_json()
            consumer.receive_json()
            consumer.send_json(
                {"type": "subscribe", "device_id": "esp32-001", "data_types": ["bluetooth"]}
            )
            cached = consumer.receive_json()
            assert cached["cached"] is True
            assert cached["sequence"] == 1


def test_device_token_cannot_impersonate_another_device(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="device", device_id="esp32-001", label="collector")
        with client.websocket_connect("/ws") as ws:
            ws.send_json(
                {
                    "type": "auth",
                    "role": "collector",
                    "token": token,
                    "device_id": "esp32-002",
                    "device": {"name": "spoof", "device_type": "esp32", "capabilities": []},
                }
            )
            assert ws.receive_json()["code"] == "invalid_token"


def test_old_sequence_is_rejected(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="device", device_id="esp32-001", label="collector")
        with client.websocket_connect("/ws") as ws:
            auth_collector(ws, token)
            ws.receive_json()
            payload = {
                "type": "environment_data",
                "version": 1,
                "device_id": "esp32-001",
                "data_type": "wifi",
                "timestamp": 1755745200123,
                "sequence": 2,
                "data": {},
            }
            ws.send_json(payload)
            payload["sequence"] = 1
            ws.send_json(payload)
            assert ws.receive_json()["code"] == "sequence_rejected"
