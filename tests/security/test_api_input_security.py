from fastapi.testclient import TestClient

from remote_env_server.app import create_app


def admin_client(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "security.sqlite3"))
    password = "security-test-password"
    assert client.post("/admin/setup", json={"password": password, "password_confirm": password}).status_code == 200
    assert client.post("/admin/login", json={"password": password}).status_code == 200
    return client


def test_missing_token_note_returns_not_found_for_valid_json(tmp_path):
    client = admin_client(tmp_path)

    response = client.post("/api/tokens/999999/note", json={"note": "probe"})

    assert response.status_code == 404


def test_malformed_token_note_payload_returns_client_error(tmp_path):
    client = admin_client(tmp_path)

    response = client.post(
        "/api/tokens/999999/note",
        content="not-json",
        headers={"content-type": "application/json"},
    )

    assert 400 <= response.status_code < 500


def test_batch_device_rejects_null_and_duplicate_ids(tmp_path):
    client = admin_client(tmp_path)

    null_id = client.post(
        "/api/devices/batch",
        json={"items": [{"role": "collector", "device_id": None, "name": "x", "device_type": "sim"}]},
    )
    duplicate_ids = client.post(
        "/api/devices/batch",
        json={
            "items": [
                {"role": "collector", "device_id": "duplicate", "name": "a", "device_type": "sim"},
                {"role": "collector", "device_id": "duplicate", "name": "b", "device_type": "sim"},
            ]
        },
    )

    assert null_id.status_code == 422
    assert duplicate_ids.status_code == 409


def test_batch_token_rejects_non_integer_ids_without_server_error(tmp_path):
    client = admin_client(tmp_path)

    response = client.post("/api/tokens/batch", json={"ids": ["not-an-id"], "action": "disable"})

    assert response.status_code == 422


def test_deleting_device_invalidates_active_collector_session(tmp_path):
    client = admin_client(tmp_path)
    token = client.post(
        "/api/tokens",
        json={"kind": "device", "device_id": "loadtest-delete-collector", "label": "delete"},
    ).json()["token"]

    with client.websocket_connect("/ws") as websocket:
        websocket.send_json(
            {
                "type": "auth",
                "role": "collector",
                "token": token,
                "device_id": "loadtest-delete-collector",
                "device": {"name": "delete", "device_type": "test", "capabilities": []},
            }
        )
        assert websocket.receive_json()["type"] == "auth_result"
        websocket.receive_json()
        assert client.delete("/api/devices/loadtest-delete-collector").status_code == 200
        websocket.send_json(
            {
                "type": "environment_data",
                "version": 1,
                "device_id": "loadtest-delete-collector",
                "data_type": "wifi",
                "timestamp": 1760000000000,
                "sequence": 1,
                "data": {},
            }
        )
        from starlette.websockets import WebSocketDisconnect

        try:
            websocket.receive_json()
        except WebSocketDisconnect as disconnect:
            assert disconnect.code == 4001
        else:
            raise AssertionError("deleted device session remained connected")
