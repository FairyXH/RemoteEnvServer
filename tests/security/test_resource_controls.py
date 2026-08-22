from remote_env_server.bus import RateLimiter
from fastapi.testclient import TestClient
from remote_env_server.app import create_app


def test_rate_limiter_reclaims_expired_device_keys(monkeypatch):
    clock = iter([0.0, 61.0])
    monkeypatch.setattr("remote_env_server.bus.time.monotonic", lambda: next(clock))
    limiter = RateLimiter(max_events=1, window_seconds=60)

    assert limiter.allow("loadtest-device") is True
    assert limiter.allow("loadtest-new-device") is True
    assert "loadtest-device" not in limiter._events
    assert "loadtest-new-device" in limiter._events


def test_subscription_limit_is_enforced(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "subscriptions.sqlite3"))
    password = "security-test-password"
    client.post("/admin/setup", json={"password": password, "password_confirm": password})
    client.post("/admin/login", json={"password": password})
    token_response = client.post("/api/tokens", json={"kind": "consumer", "label": "subscription-limit"}).json()
    items = [{"device_id": f"loadtest-sub-{index}", "name": "sub", "device_type": "test", "role": "collector"} for index in range(501)]
    client.post("/api/devices/batch", json={"items": items[:500]})
    client.post("/api/devices/batch", json={"items": items[500:]})
    token_id = token_response["id"]
    assert client.post(f"/api/tokens/{token_id}/access", json={"allow_all": True, "device_ids": []}).status_code == 200
    with client.websocket_connect("/ws") as websocket:
        websocket.send_json({"type": "auth", "role": "consumer", "token": token_response["token"], "device_id": "loadtest-sub-client"})
        assert websocket.receive_json()["type"] == "auth_result"
        websocket.receive_json()
        for index in range(501):
            websocket.send_json({"type": "subscribe", "device_id": f"loadtest-sub-{index}", "data_types": []})
            result = websocket.receive_json()
            if index < 500:
                assert result["type"] == "subscription_result"
            else:
                assert result["code"] == "subscription_limit"


def test_connection_limit_defaults_are_bounded(tmp_path):
    from remote_env_server.bus import RemoteBus
    from remote_env_server.database import Database

    bus = RemoteBus(Database(tmp_path / "connections.sqlite3"))
    assert bus.max_connections == 500
    assert bus.max_pending_sends == 100
