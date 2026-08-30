import json

from fastapi.testclient import TestClient

from remote_env_server.app import create_app


def test_legacy_websocket_upload_is_acked_as_canonical_type(tmp_path):
    app = create_app(database_path=tmp_path / "remote.sqlite3")
    with TestClient(app) as client:
        _, token = app.state.database.create_token(kind="device", device_id="collector-1", label="C1")
        with client.websocket_connect("/ws") as socket:
            socket.send_json({
                "type": "auth", "role": "collector", "token": token,
                "device_id": "collector-1",
                "device": {"name": "C1", "device_type": "test", "capabilities": []},
            })
            assert socket.receive_json()["type"] == "auth_result"
            assert socket.receive_json()["type"] == "device_list"
            socket.send_json({
                "type": "environment_data", "version": 1, "device_id": "collector-1",
                "data_type": "ble", "timestamp": 1760000000000, "sequence": 8,
                "data": {"devices": [], "technology": "ble"},
            })
            result = socket.receive_json()
            assert result == {
                "type": "data_result", "success": True, "device_id": "collector-1",
                "data_type": "bluetooth", "sequence": 8,
            }
        latest = app.state.database.list_latest_data("collector-1")
        assert latest[0]["data_type"] == "bluetooth"
