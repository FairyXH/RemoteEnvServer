from fastapi.testclient import TestClient

from remote_env_server.app import create_app
from esp32.simulated_collector import normalize_ws_url


def test_normalize_ws_url_accepts_http_https_and_existing_ws_paths():
    assert normalize_ws_url("http://example.test/remote-env") == "ws://example.test/remote-env/ws"
    assert normalize_ws_url("https://example.test/remote-env") == "wss://example.test/remote-env/ws"
    assert normalize_ws_url("ws://example.test/remote-env/ws") == "ws://example.test/remote-env/ws"


def test_dashboard_rewrites_absolute_routes_for_forwarded_prefix(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "proxy.sqlite3"))
    headers = {"X-Forwarded-Prefix": "/remote-env/"}
    setup = client.post(
        "/admin/setup",
        headers=headers,
        json={"password": "secure-password-123", "password_confirm": "secure-password-123"},
    )
    assert setup.status_code == 200
    login = client.post("/admin/login", headers=headers, json={"password": "secure-password-123"})
    assert login.status_code == 200
    login_cookie = client.cookies.get("remote_admin_session")
    assert login_cookie
    client.cookies.set("remote_admin_session", login_cookie, path="/")
    html = client.get("/", headers=headers).text
    assert "fetch('/remote-env/api/" in html
    assert "fetch('/api/" not in html
    assert "fetch('/remote-env/admin/" in html
    assert "fetch('/admin/" not in html