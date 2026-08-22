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


def test_batch_actions_validate_all_ids_before_mutating(tmp_path):
    client = admin_client(tmp_path)
    first = client.post("/api/tokens", json={"kind": "consumer", "label": "first"}).json()
    second = client.post("/api/tokens", json={"kind": "consumer", "label": "second"}).json()
    first_id = first["id"]
    second_id = second["id"]

    response = client.post("/api/tokens/batch", json={"ids": [first_id, 999999], "action": "disable"})

    assert response.status_code == 404
    listed = {item["id"]: item for item in client.get("/api/tokens").json()["tokens"]}
    assert listed[first_id]["enabled"] is True
    assert listed[second_id]["enabled"] is True


def test_batch_devices_reject_existing_id_without_partial_creation(tmp_path):
    client = admin_client(tmp_path)
    existing = "loadtest-existing-device"
    assert client.post(
        "/api/tokens", json={"kind": "device", "device_id": existing, "label": "existing"}
    ).status_code == 200
    assert client.post(
        "/api/devices", json={"device_id": existing, "name": "existing", "device_type": "test"}
    ).status_code == 200

    response = client.post(
        "/api/devices/batch",
        json={
            "items": [
                {"role": "collector", "device_id": "loadtest-before-existing", "name": "before", "device_type": "test"},
                {"role": "collector", "device_id": existing, "name": "duplicate", "device_type": "test"},
            ]
        },
    )

    assert response.status_code == 409
    assert client.get("/api/devices?q=loadtest-before-existing").json()["pagination"]["total"] == 0


def test_token_plaintext_is_only_returned_to_authenticated_management_api(tmp_path):
    client = admin_client(tmp_path)
    created = client.post("/api/tokens", json={"kind": "consumer", "label": "secret-check"}).json()
    token = created["token"]

    assert client.get("/api/tokens").json()["tokens"][0]["token_value"] == token
    client.post("/admin/logout")
    assert client.get("/api/tokens").status_code == 401
    assert client.get("/api/tokens/999999/access").status_code == 401
    assert token not in client.get("/admin/me").text


def test_token_management_response_has_no_url_referrer_or_cache_leak(tmp_path):
    client = admin_client(tmp_path)
    response = client.get("/api/tokens", headers={"Referer": "http://127.0.0.1:8000/?token=should-not-leak"})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_consumer_token_cannot_rebind_to_a_different_client_id(tmp_path):
    client = admin_client(tmp_path)
    token = client.post("/api/tokens", json={"kind": "consumer", "label": "binding"}).json()["token"]

    with client.websocket_connect("/ws") as first:
        first.send_json({
            "type": "auth", "role": "consumer", "token": token,
            "device_id": "loadtest-client-a",
            "device": {"name": "A", "device_type": "test", "capabilities": []},
        })
        assert first.receive_json()["type"] == "auth_result"
        first.receive_json()
        with client.websocket_connect("/ws") as second:
            second.send_json({
                "type": "auth", "role": "consumer", "token": token,
                "device_id": "loadtest-client-b",
                "device": {"name": "B", "device_type": "test", "capabilities": []},
            })
            assert second.receive_json()["code"] == "device_identity_conflict"
