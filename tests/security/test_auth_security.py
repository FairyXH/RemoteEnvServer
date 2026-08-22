from fastapi.testclient import TestClient

from remote_env_server.app import create_app


def test_login_attempt_limit_is_not_bypassed_by_forwarded_headers(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "auth-security.sqlite3"))
    password = "security-test-password"
    assert client.post("/admin/setup", json={"password": password, "password_confirm": password}).status_code == 200

    for index in range(5):
        response = client.post(
            "/admin/login",
            json={"password": "wrong-security-password"},
            headers={"X-Forwarded-For": f"198.51.100.{index}"},
        )
        assert response.status_code == 401
    assert client.post("/admin/login", json={"password": "wrong-security-password"}).status_code == 429


def test_protected_api_does_not_accept_bearer_or_query_session(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "auth-security.sqlite3"))
    password = "security-test-password"
    assert client.post("/admin/setup", json={"password": password, "password_confirm": password}).status_code == 200

    assert client.get("/api/dashboard", headers={"Authorization": "Bearer fake"}).status_code == 401
    assert client.get("/api/dashboard?remote_admin_session=fake").status_code == 401