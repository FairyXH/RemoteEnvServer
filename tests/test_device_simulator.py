from fastapi.testclient import TestClient

from remote_env_server.app import create_app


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
