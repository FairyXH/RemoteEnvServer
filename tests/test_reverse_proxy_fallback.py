from fastapi.testclient import TestClient

from remote_env_server.app import create_app


def test_document_contains_client_fallback_for_proxy_without_forwarded_prefix(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "proxy-fallback.sqlite3"))
    response = client.get("/")
    assert response.status_code == 200
    assert "__pageProxyPrefix" in response.text
    assert "window.fetch=(input,init)=>" in response.text
    assert "location.pathname.replace" in response.text


def test_forwarded_prefix_is_not_double_added_to_fetch_urls(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "proxy-prefix.sqlite3"))
    headers = {"X-Forwarded-Prefix": "/envser"}
    client.post(
        "/admin/setup",
        headers=headers,
        json={"password": "secure-password-123", "password_confirm": "secure-password-123"},
    )
    login = client.post("/admin/login", headers=headers, json={"password": "secure-password-123"})
    assert login.status_code == 200
    session = client.cookies.get("remote_admin_session")
    assert session
    client.cookies.set("remote_admin_session", session, path="/")
    html = client.get("/", headers=headers).text
    assert "fetch('/envser/api/" in html
    assert "__serverProxyPrefix=\"/envser\"" in html