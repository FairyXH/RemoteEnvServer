from fastapi.testclient import TestClient

from remote_env_server.app import create_app


def test_public_prefix_is_stripped_before_http_route_matching(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "mounted.sqlite3", proxy_prefix="/envser"))
    root = client.get("/envser", follow_redirects=False)
    assert root.status_code == 307
    assert root.headers["location"] == "/envser/"
    assert client.get("/envser/healthz").status_code == 200
    setup = client.post(
        "/envser/admin/setup",
        json={"password": "secure-password-123", "password_confirm": "secure-password-123"},
    )
    assert setup.status_code == 200
    login = client.post("/envser/admin/login", json={"password": "secure-password-123"})
    assert login.status_code == 200
    assert "Path=/;" in login.headers["set-cookie"]
    assert client.get("/envser/").status_code == 200


def test_public_prefix_is_stripped_before_websocket_route_matching(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "mounted-ws.sqlite3", proxy_prefix="/envser"))
    password = "secure-password-123"
    client.post("/envser/admin/setup", json={"password": password, "password_confirm": password})
    client.post("/envser/admin/login", json={"password": password})
    token = client.post("/envser/api/tokens", json={"kind": "consumer", "label": "proxy"}).json()["token"]
    with client.websocket_connect("/envser/ws") as websocket:
        websocket.send_json({"type": "auth", "role": "consumer", "token": token})
        assert websocket.receive_json()["type"] == "auth_result"