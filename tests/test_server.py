from __future__ import annotations

import json
import re
import subprocess
import time

from fastapi.testclient import TestClient

from remote_env_server.app import _totp_code, create_app


def make_client(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "test.sqlite3"))
    setup = client.post("/admin/setup", json={"password": "test-password-123", "password_confirm": "test-password-123"})
    assert setup.status_code == 200
    login = client.post("/admin/login", json={"password": "test-password-123"})
    assert login.status_code == 200
    return client


def create_token(client: TestClient, **payload) -> str:
    response = client.post("/api/tokens", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def authorize_consumer(client: TestClient, token: str, *, allow_all: bool = True, device_ids: list[str] | None = None) -> None:
    listed = client.get("/api/tokens").json()["tokens"]
    record = next(item for item in listed if item["token_value"] == token)
    response = client.post(
        f"/api/tokens/{record['id']}/access",
        json={"allow_all": allow_all, "device_ids": device_ids or []},
    )
    assert response.status_code == 200, response.text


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


def test_admin_setup_login_and_protected_api(tmp_path):
    client = TestClient(create_app(database_path=tmp_path / "auth.sqlite3"))
    assert client.get("/").status_code == 200
    assert "首次设置管理员密码" in client.get("/").text
    assert client.get("/api/tokens").status_code == 401
    assert client.post("/admin/setup", json={"password": "short", "password_confirm": "short"}).status_code == 422
    assert client.post("/admin/setup", json={"password": "secure-password-123", "password_confirm": "secure-password-123"}).status_code == 200
    assert client.post("/admin/setup", json={"password": "another-secure-password", "password_confirm": "another-secure-password"}).status_code == 409
    assert client.post("/admin/login", json={"password": "wrong-password"}).status_code == 401
    assert client.post("/admin/login", json={"password": "secure-password-123"}).status_code == 200
    assert client.get("/api/tokens").status_code == 200
    assert client.post("/admin/logout").status_code == 200
    assert client.get("/api/tokens").status_code == 401


def test_totp_setup_and_login_enforcement(tmp_path):
    with make_client(tmp_path) as client:
        assert client.get("/admin/settings").json() == {"totp_enabled": False, "totp_tolerance": 0}
        setup = client.post("/admin/settings/totp/setup")
        assert setup.status_code == 200
        body = setup.json()
        assert body["qr"].startswith("data:image/png;base64,")
        code = _totp_code(body["secret"], int(time.time() // 30))
        assert client.post("/admin/settings/totp/enable", json={"secret": body["secret"], "code": code}).status_code == 200
        assert client.post("/admin/settings", json={"totp_enabled": True, "totp_tolerance": 1}).status_code == 200
        assert client.post("/admin/settings/totp/setup").status_code == 409
        client.post("/admin/logout")
        login = client.post("/admin/login", json={"password": "test-password-123"})
        assert login.status_code == 428
        login = client.post("/admin/login", json={"password": "test-password-123", "totp_code": "000000"})
        assert login.status_code == 401
        time.sleep(5.1)
        code = _totp_code(body["secret"], int(time.time() // 30))
        assert client.post("/admin/login", json={"password": "test-password-123", "totp_code": code}).status_code == 200


def test_change_admin_password_and_totp_cooldown(tmp_path):
    with make_client(tmp_path) as client:
        assert client.post("/admin/password", json={"current_password": "wrong-password-123", "new_password": "new-password-123", "confirm_password": "new-password-123"}).status_code == 401
        assert client.post("/admin/password", json={"current_password": "test-password-123", "new_password": "new-password-123", "confirm_password": "different-password-123"}).status_code == 422
        assert client.post("/admin/password", json={"current_password": "test-password-123", "new_password": "new-password-123", "confirm_password": "new-password-123"}).status_code == 200
        client.post("/admin/logout")
        assert client.post("/admin/login", json={"password": "test-password-123"}).status_code == 401
        assert client.post("/admin/login", json={"password": "new-password-123"}).status_code == 200

    with make_client(tmp_path / "cooldown") as client:
        setup = client.post("/admin/settings/totp/setup").json()
        code = _totp_code(setup["secret"], int(time.time() // 30))
        assert client.post("/admin/settings/totp/enable", json={"secret": setup["secret"], "code": code}).status_code == 200
        assert client.post("/admin/settings", json={"totp_enabled": True, "totp_tolerance": 0}).status_code == 200
        client.post("/admin/logout")
        assert client.post("/admin/login", json={"password": "test-password-123", "totp_code": "000000"}).status_code == 401
        assert client.post("/admin/login", json={"password": "test-password-123", "totp_code": "000000"}).status_code == 429


def test_totp_settings_require_configuration_when_enabled(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/admin/settings", json={"totp_enabled": True, "totp_tolerance": 2})
        assert response.status_code == 409


def test_dashboard_exposes_totp_settings_page(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert html.count('id="view-settings"') == 1
        assert html.count('id="view-data"') == 1
        assert "启用双重登录验证 (TOTP)" in html
        assert "双重登录验证 (TOTP) 时间漂移容忍度" in html
        assert "openTotpSetup" in html
        assert "totpTolerance" in html
        assert "changePassword" in html
        assert "currentPassword" in html
        assert "toggleTotp" in html
        assert "requestDisableTotp" in html
        assert "确认关闭 (5s)" in html
        client.post("/admin/logout")
        login_html = client.get("/").text
        assert "errorText" in login_html
        assert "function json(url,opt)" in html
        assert "renderDevices" in html
        assert "Number(b.online)-Number(a.online)" in html
        assert "<button onclick='editDevice" not in html
        assert "renderManagementTokens" in html
        assert "chartDeviceChecks" in html
        assert "function summaryFor(id)" in html
        assert "window.dashboardSummary" in html
        assert "loadData();" in html
        assert "refreshManagementDeviceLists()" in html
        assert "mgmtLoad('collectors')" in html
        assert "mgmtLoad('clients')" in html
        assert "mgmt-search-clear" in html
        assert "mgmtClearSearch" in html
        assert "mgmt-${key}-q" in html
        assert "chartPathSegments" in html
        assert "chart-point" not in html.split("function renderChart(){",1)[1].split("function hideChartTooltip",1)[0]
        assert "stepChartPath" not in html
        assert "previousIds=new Set(chartDeviceIds)" in html
        assert "chartPending=new Set([...chartPending]" in html
        assert "chartMaxSelected=8" in html
        assert "toggleChartDevice" in html
        assert "updateChartHover" in html
        assert "chartCrosshair" in html
        assert "最多同时选择" in html
        assert "completeChartSeries" in html
        assert "rangeStartBucket=Math.floor" in html
        assert "chartDomainStart=domainStart" in html
        assert "findNearestBucket" in html
        assert "findNearestExistingDataPoint" not in html
        assert "clientXToSvgX" in html
        assert "screenXToPlotX" in html
        assert "plotXToTimestamp" in html
        assert "chartPlotLeft" in html
        assert "chartPlotRight" in html
        assert "niceChartScale" in html
        assert "chartYScale" in html
        assert "chart-y-grid" in html
        assert "chart-y-tick" in html
        assert "<button id=\"tokenCreateSubmit\"" in html
        assert "let tokenCreateInFlight=false" in html
        assert "statisticsRequestId=0" in html
        assert "requestId!==mgmt[key].requestId" in html
        assert "chartPlotTop" in html
        assert "chartPlotBottom" in html
        assert "Math.min(...points.map" not in html
        assert "Math.max(...points.map" not in html
        assert "return setRange(1)" not in html.split("function loadStatistics",1)[1].split("function renderChartDevicePicker",1)[0]
        assert "/static/js/echarts.min.js" in html
        assert "cdn.jsdelivr.net" not in html
        assert "script-src 'self' 'unsafe-inline'" in html
        assert "window.statsPresetDays=days" in html
        assert "liveEnd=new Date()" in html
        assert "type:'time'" in html
        assert "step:'end'" in html
        assert "min:0" in html
        static = client.get("/static/js/echarts.min.js")
        assert static.status_code == 200
        assert static.headers["content-type"].startswith("text/javascript")
        assert len(static.content) > 900_000


def test_chart_view_model_fills_each_device_and_tooltip_reads_zero_bucket(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
    complete = re.search(r"function completeChartSeries\(.*?(?=function chartPathSegments)", html, re.S).group(0)
    nearest = re.search(r"function findNearestBucket\(.*?(?=function updateChartHover)", html, re.S).group(0)
    monotone = re.search(r"function monotoneChartPath\(.*?(?=function completeChartSeries)", html, re.S).group(0)
    coordinates = re.search(r"function clientXToSvgX\(.*?(?=function renderChart)", html, re.S).group(0)
    script = f"""
{complete}
{nearest}
{monotone}
{coordinates}
let chartSvgWidth=1000,chartPlotLeft=80,chartPlotRight=960,chartPlotTop=42,chartPlotBottom=318,chartDomainStart=0,chartDomainEnd=1000;
const fakeSvg={{getBoundingClientRect:()=>({{left:100,width:500}})}};
const $=()=>fakeSvg;
for (const [clientX,expected] of [[100,80],[125,80],[200,200],[350,500],[575,950],[600,960]]) {{
  const plotX=screenXToPlotX(clientX);
  if (Math.abs(plotX-expected)>1e-9) process.exit(6);
}}
const start=18*60*60000, end=start+10*60000;
const a=completeChartSeries([
  {{bucket:start,count:5}}, {{bucket:start+60000,count:6}},
  {{bucket:start+5*60000,count:8}}, {{bucket:end,count:3}}
], start, end);
if (a.length !== 11 || a[2].count !== 0 || a[3].count !== 0 || a[4].count !== 0 || a[6].count !== 0) process.exit(1);
const b=completeChartSeries([{{bucket:start+2*60000,count:3}},{{bucket:start+5*60000,count:6}}], start, end);
if (b[0].count !== 0 || b[1].count !== 0 || b[2].count !== 3 || b[3].count !== 0) process.exit(2);
const zero=completeChartSeries([], start, end);
if (zero.length !== 11 || zero.some(x => x.count !== 0)) process.exit(3);
if (findNearestBucket(a, start+3*60000+37000).count !== 0) process.exit(4);
const path=monotoneChartPath([[0,10],[10,0],[20,10]]);
if (!path || /-\\d/.test(path)) process.exit(5);
const largePoints=Array.from({{length:43201}},(_,i)=>[i, i%11]);
if (!monotoneChartPath(largePoints)) process.exit(8);
"""
    script = script.replace("$('statsChart')", "fakeSvg")
    nice_scale = re.search(r"function niceChartScale\(.*?(?=function chartYScale)", html, re.S).group(0)
    scale_script = f"""
{nice_scale}
const small=niceChartScale(6,6), large=niceChartScale(100,6);
if (small.min !== 0 || small.max < 6 || small.ticks[0] !== 0 || large.min !== 0 || large.max < 100 || large.ticks.length > 9) process.exit(7);
"""
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout
    result = subprocess.run(["node", "-e", scale_script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_device_crud_and_latest_data_api(tmp_path):
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/devices",
            json={"device_id": "manual-001", "name": "Manual", "device_type": "test", "capabilities": ["wifi"]},
        )
        assert created.status_code == 200
        updated = client.put(
            "/api/devices/manual-001",
            json={"name": "Updated", "device_type": "simulator", "capabilities": ["wifi", "cell"]},
        )
        assert updated.status_code == 200
        assert client.get("/api/devices").json()["devices"][0]["name"] == "Updated"
        assert client.get("/api/dashboard").json()["data_summary"] == {}
        assert client.delete("/api/devices/manual-001").status_code == 200


def test_dashboard_exposes_device_token_creation_form(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert "onclick=\"openTokenCreate('device')\">添加采集设备" in html
        assert "onclick=\"openTokenCreate('consumer')\">添加客户端设备" in html
        assert "onclick=\"openDeviceForm('collector')\">添加采集设备" not in html
        assert "onclick=\"openDeviceForm('client')\">添加客户端设备" not in html
        assert "设备记录由对应 Token 首次连接时自动创建" in html
        assert "openAccessDialog" in html
        assert "/api/tokens/" in html and "/access" in html

        response = client.post(
            "/api/tokens",
            json={"kind": "device", "device_id": "esp32-sim-001", "label": "simulator"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["kind"] == "device"
        assert body["device_id"] == "esp32-sim-001"
        assert body["token"].startswith("rev1_")


def test_dashboard_overview_devices_use_paginated_card_container(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert 'class="card overview-devices-card"' in html
        assert 'id="overviewDevices" class="grid"' in html
        assert 'id="overviewDevicesPagebar"' in html
        assert "overviewDevicesPage" in html
        assert "overviewDevicesPageSize" in html


def test_dashboard_token_cards_place_selection_and_copy_controls(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert "token-select" in html
        assert "复制Token" in html
        assert "token-copy" in html
        assert "mgmt-check-tokens" in html


def test_dashboard_token_toolbar_uses_dropdown_selection_and_confirmed_batch_action(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert "mgmt-tokens-selection" in html
        assert "全选" in html
        assert "反选" in html
        assert "全不选" in html
        assert "mgmt-tokens-action" in html
        assert "执行" not in html.split("id=\"mgmt-tokens-action\"")[1].split("</select>", 1)[0]
        assert "批量添加" not in html.split('id="view-tokens"', 1)[1].split('id="view-data"', 1)[0]
        assert "确认批量操作" in html


def test_token_is_hashed_and_authentication_is_required(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="android")
        listed = client.get("/api/tokens").json()["tokens"]
        assert listed[0]["enabled"] is True
        assert listed[0]["token_value"] == token
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": "wrong"})
            assert ws.receive_json()["code"] == "invalid_token"
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": token})
            assert ws.receive_json()["type"] == "auth_result"
            assert ws.receive_json()["type"] == "device_list"


def test_consumer_access_is_default_deny_and_backend_enforced(tmp_path):
    with make_client(tmp_path) as client:
        collector_a = create_token(client, kind="device", device_id="collector-a", label="A")
        create_token(client, kind="device", device_id="collector-b", label="B")
        for device_id in ("collector-a", "collector-b"):
            assert client.post("/api/devices", json={"device_id": device_id, "name": device_id, "device_type": "test", "capabilities": []}).status_code == 200
        consumer = create_token(client, kind="consumer", label="restricted")
        listed = client.get("/api/tokens").json()["tokens"]
        consumer_id = next(item["id"] for item in listed if item["token_value"] == consumer)
        assert client.get(f"/api/tokens/{consumer_id}/access").json()["access"] == {"allow_all": False, "device_ids": []}
        assert client.post(f"/api/tokens/{consumer_id}/access", json={"allow_all": False, "device_ids": ["missing"]}).status_code == 422
        assert client.post(f"/api/tokens/{consumer_id}/access", json={"allow_all": False, "device_ids": ["collector-a"]}).status_code == 200
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer_ws:
            auth_collector(collector, collector_a, "collector-a")
            collector.receive_json()
            consumer_ws.send_json({"type": "auth", "role": "consumer", "token": consumer})
            assert consumer_ws.receive_json()["type"] == "auth_result"
            visible = consumer_ws.receive_json()
            assert [item["device_id"] for item in visible["devices"]] == ["collector-a"]
            consumer_ws.send_json({"type": "subscribe", "device_id": "collector-b", "data_types": ["wifi"]})
            assert consumer_ws.receive_json()["code"] == "access_denied"


def test_consumer_access_all_is_mutually_exclusive(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="all")
        token_id = next(item["id"] for item in client.get("/api/tokens").json()["tokens"] if item["token_value"] == token)
        assert client.post(f"/api/tokens/{token_id}/access", json={"allow_all": True, "device_ids": ["x"]}).status_code == 422
        updated = client.post(f"/api/tokens/{token_id}/access", json={"allow_all": True, "device_ids": []})
        assert updated.status_code == 200
        assert updated.json()["access"] == {"allow_all": True, "device_ids": []}


def test_device_data_is_cached_and_forwarded_to_subscriber(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="esp32-001", label="collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        authorize_consumer(client, consumer_token)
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




def test_statistics_records_upload_and_consumer_access_events(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="stats-001", label="collector")
        consumer_token = create_token(client, kind="consumer", label="analytics")
        authorize_consumer(client, consumer_token)
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token, "stats-001")
            collector.receive_json()
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            assert consumer.receive_json()["type"] == "auth_result"
            consumer.receive_json()
            consumer.send_json({"type": "subscribe", "device_id": "stats-001", "data_types": ["wifi"]})
            assert consumer.receive_json()["type"] == "subscription_result"
            collector.send_json({
                "type": "environment_data", "version": 1, "device_id": "stats-001",
                "data_type": "wifi", "timestamp": 1755745200123, "sequence": 1,
                "data": {"networks": [{"ssid": "stats"}]},
            })
            assert consumer.receive_json()["cached"] is False
        import time
        end = int(time.time() * 1000) + 1000
        start = end - 86400000
        statistics = client.get(f"/api/statistics?start={start}&end={end}&bucket=3600000")
        assert statistics.status_code == 200
        body = statistics.json()
        assert body["uploads"]["stats-001"][0]["count"] == 1
        assert body["accesses"]["stats-001"][0]["count"] == 1
        assert body["bucket_ms"] == 60000
        assert client.get(f"/api/statistics?start={start}&end={end}&bucket=3600000").json()["bucket_ms"] == 60000
        listed = client.get("/api/tokens").json()["tokens"]
        consumer_record = next(item for item in listed if item["token_value"] == consumer_token)
        assert consumer_record["access_count"] == 1



def test_statistics_excludes_events_after_token_deletion(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="deleted-stats", label="collector")
        with client.websocket_connect("/ws") as collector:
            auth_collector(collector, device_token, "deleted-stats")
            collector.receive_json()
            collector.send_json({
                "type": "environment_data", "version": 1, "device_id": "deleted-stats",
                "data_type": "wifi", "timestamp": 1755745200123, "sequence": 1,
                "data": {"networks": [{"ssid": "deleted"}]},
            })
            collector.receive_json()
        listed = client.get("/api/tokens").json()["tokens"]
        token_id = next(item["id"] for item in listed if item["token_value"] == device_token)
        assert client.delete(f"/api/tokens/{token_id}").status_code == 200
        end = int(time.time() * 1000) + 1000
        body = client.get(f"/api/statistics?start={end - 86400000}&end={end}").json()
        assert "deleted-stats" not in body["uploads"]



def test_token_enabled_endpoint_round_trip(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="toggle")
        record = next(item for item in client.get("/api/tokens").json()["tokens"] if item["token_value"] == token)
        token_id = record["id"]
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": token})
            assert ws.receive_json()["type"] == "auth_result"
            assert client.post(f"/api/tokens/{token_id}/enabled", json={"enabled": False}).json()["closed_sessions"] == 1
            try:
                ws.receive_json()
            except Exception:
                pass
        disabled = next(item for item in client.get("/api/tokens").json()["tokens"] if item["id"] == token_id)
        assert disabled["enabled"] is False
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": token})
            assert ws.receive_json()["code"] == "invalid_token"
        assert client.post(f"/api/tokens/{token_id}/enabled", json={"enabled": True}).json()["enabled"] is True
        enabled = next(item for item in client.get("/api/tokens").json()["tokens"] if item["id"] == token_id)
        assert enabled["enabled"] is True




def test_delete_token_closes_active_session(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="delete")
        record = next(item for item in client.get("/api/tokens").json()["tokens"] if item["token_value"] == token)
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": token})
            assert ws.receive_json()["type"] == "auth_result"
            assert client.delete(f"/api/tokens/{record['id']}").status_code == 200
            try:
                ws.receive_json()
            except Exception:
                pass
        assert all(item["id"] != record["id"] for item in client.get("/api/tokens").json()["tokens"])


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
            assert ws.receive_json()["type"] == "data_result"
            payload["sequence"] = 1
            ws.send_json(payload)
            assert ws.receive_json()["code"] == "sequence_rejected"


def test_management_list_endpoints_support_pagination_and_search(tmp_path):
    with make_client(tmp_path) as client:
        for index in range(3):
            device_id = f"collector-{index}"
            create_token(client, kind="device", device_id=device_id, label=f"Room {index}")
            client.post("/api/devices", json={"device_id": device_id, "name": f"Room {index}", "device_type": "sim", "capabilities": []})
        response = client.get("/api/devices?q=collector-1&page=1&page_size=1")
        assert response.status_code == 200
        body = response.json()
        assert body["pagination"]["total"] == 1
        assert body["devices"][0]["device_id"] == "collector-1"


def test_token_search_is_case_insensitive_across_fields(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="device", device_id="MiXeD-Device", label="Living Room")
        listed = client.get("/api/tokens").json()["tokens"]
        token_id = next(item["id"] for item in listed if item["token_value"] == token)
        assert client.post(f"/api/tokens/{token_id}/note", json={"note": "Important MIXED Note"}).status_code == 200
        for query in ("mixed-device", "LIVING ROOM", "important mixed note", token.upper()):
            response = client.get("/api/tokens", params={"q": query, "page": 1, "page_size": 15})
            assert response.status_code == 200
            assert response.json()["pagination"]["total"] == 1


def test_management_dashboard_has_client_access_pagination(tmp_path):
    with make_client(tmp_path) as client:
        html = client.get("/").text
        assert "accessDevicesPageSize=15" in html
        assert "accessDevicesPagebar" in html
        assert "access-device-grid" in html
        assert "access-device-card" in html
        assert "page_size=15" in html


def test_batch_token_actions_change_state(tmp_path):
    with make_client(tmp_path) as client:
        create_token(client, kind="consumer", label="first")
        create_token(client, kind="consumer", label="second")
        ids = [item["id"] for item in client.get("/api/tokens").json()["tokens"]]
        response = client.post("/api/tokens/batch", json={"ids": ids, "action": "disable"})
        assert response.status_code == 200
        assert all(item["enabled"] is False for item in client.get("/api/tokens").json()["tokens"])
        assert client.post("/api/tokens/batch", json={"ids": [ids[0]], "action": "enable"}).status_code == 200


def test_batch_devices_create_tokens_and_records(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/api/devices/batch", json={"items": [
            {"device_id": "collector-batch-1", "name": "Batch 1", "device_type": "sim", "role": "collector"},
            {"device_id": "client-batch-1", "name": "Client 1", "device_type": "android", "role": "client"},
        ]})
        assert response.status_code == 200
        assert response.json()["count"] == 2
        device_ids = {item["device_id"] for item in client.get("/api/devices").json()["devices"]}
        assert {"collector-batch-1", "client-batch-1"} <= device_ids


def test_collector_heartbeat_broadcasts_online_state(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="esp32-001", label="collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        authorize_consumer(client, consumer_token)
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token)
            collector.receive_json()
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            consumer.receive_json()
            consumer.receive_json()
            collector.send_json({"type": "heartbeat", "timestamp": 1755745200123})
            device_list = consumer.receive_json()
            assert device_list["type"] == "device_list"
            assert device_list["devices"][0]["online"] is True


def test_consumer_ping_replays_latest_subscription(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="ping-device", label="collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        authorize_consumer(client, consumer_token)
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token, "ping-device")
            collector.receive_json()
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            consumer.receive_json()
            consumer.receive_json()
            consumer.send_json({"type": "subscribe", "device_id": "ping-device", "data_types": ["wifi"]})
            assert consumer.receive_json()["type"] == "subscription_result"
            collector.send_json({
                "type": "environment_data", "version": 1, "device_id": "ping-device",
                "data_type": "wifi", "timestamp": 1755745200123, "sequence": 7,
                "data": {"networks": [{"ssid": "stable", "bssid": "02:00:00:00:00:07"}]},
            })
            assert consumer.receive_json()["sequence"] == 7
            consumer.send_json({"type": "ping"})
            assert consumer.receive_json()["type"] == "pong"
            replay = consumer.receive_json()
            assert replay["type"] == "environment_data"
            assert replay["sequence"] == 7
            assert replay["cached"] is True


def test_refresh_subscription_replays_latest_without_replacing_subscription(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="refresh-device", label="collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        authorize_consumer(client, consumer_token)
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token, "refresh-device")
            collector.receive_json()
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            consumer.receive_json()
            consumer.receive_json()
            collector.send_json({
                "type": "environment_data", "version": 1, "device_id": "refresh-device",
                "data_type": "wifi", "timestamp": 1755745200123, "sequence": 3,
                "data": {"networks": [{"ssid": "refresh-me"}]},
            })
            consumer.send_json({
                "type": "refresh", "device_id": "refresh-device", "data_types": ["wifi"]
            })
            replay = consumer.receive_json()
            assert replay["type"] == "environment_data"
            assert replay["sequence"] == 3
            assert replay["refresh"] is True
            result = consumer.receive_json()
            assert result["type"] == "subscription_result"


def test_broadcast_does_not_wait_for_slow_consumer(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="fast-device", label="collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        authorize_consumer(client, consumer_token)
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token, "fast-device")
            collector.receive_json()
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            consumer.receive_json()
            consumer.receive_json()
            consumer.send_json({"type": "subscribe", "device_id": "fast-device", "data_types": ["wifi"]})
            assert consumer.receive_json()["type"] == "subscription_result"
            # Do not receive from consumer after subscription. Collector must still
            # be able to upload multiple messages without keepalive timeout.
            for sequence in range(1, 8):
                collector.send_json({
                    "type": "environment_data", "version": 1, "device_id": "fast-device",
                    "data_type": "wifi", "timestamp": 1755745200123 + sequence,
                    "sequence": sequence, "data": {"networks": []},
                })


def test_consumer_without_device_metadata_is_listed_as_client(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="legacy client")
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "role": "consumer", "token": token})
            assert ws.receive_json()["type"] == "auth_result"
        devices = client.get("/api/devices").json()["devices"]
        consumer_device = next(item for item in devices if item["device_id"] == "consumer-1")
        assert consumer_device["role"] == "client"
        assert consumer_device["client"] is True
        assert consumer_device["online"] is False


def test_consumer_token_shows_bound_client_online_then_offline(tmp_path):
    with make_client(tmp_path) as client:
        token = create_token(client, kind="consumer", label="android")
        with client.websocket_connect("/ws") as ws:
            ws.send_json({
                "type": "auth", "role": "consumer", "token": token,
                "device_id": "android-client-001",
                "device": {"name": "Android client", "device_type": "android", "capabilities": []},
            })
            assert ws.receive_json()["type"] == "auth_result"
            assert ws.receive_json()["type"] == "device_list"
            listed = client.get("/api/tokens").json()["tokens"][0]
            assert listed["device_id"] == "android-client-001"
            assert client.get("/api/devices").json()["devices"][0]["online"] is True
        listed = client.get("/api/tokens").json()["tokens"][0]
        assert listed["device_id"] == "android-client-001"
        assert client.get("/api/devices").json()["devices"][0]["online"] is False


def test_token_management_orders_online_device_first_before_pagination(tmp_path):
    with make_client(tmp_path) as client:
        online_token = create_token(client, kind="device", device_id="online-first", label="online")
        create_token(client, kind="device", device_id="offline-newer", label="offline")
        with client.websocket_connect("/ws") as ws:
            auth_collector(ws, online_token, "online-first")
            ws.receive_json()
            page = client.get("/api/tokens?page=1&page_size=1").json()
            assert page["tokens"][0]["device_id"] == "online-first"


def test_ble_raw_payload_is_stored_and_forwarded_unchanged(tmp_path):
    with make_client(tmp_path) as client:
        device_token = create_token(client, kind="device", device_id="esp32-raw", label="raw collector")
        consumer_token = create_token(client, kind="consumer", label="android")
        authorize_consumer(client, consumer_token)
        raw = "AgEGCv9MAhUCERITFBUWFxgZ"
        with client.websocket_connect("/ws") as collector, client.websocket_connect("/ws") as consumer:
            auth_collector(collector, device_token, "esp32-raw")
            collector.receive_json()
            consumer.send_json({"type": "auth", "role": "consumer", "token": consumer_token})
            consumer.receive_json()
            consumer.receive_json()
            consumer.send_json({"type": "subscribe", "device_id": "esp32-raw", "data_types": ["bluetooth"]})
            assert consumer.receive_json()["type"] == "subscription_result"
            collector.send_json({
                "type": "environment_data",
                "version": 1,
                "device_id": "esp32-raw",
                "data_type": "bluetooth",
                "timestamp": 1755745200123,
                "sequence": 1,
                "data": {"devices": [{"address": "02:00:00:00:00:01", "raw": raw, "rawLength": 18}]},
            })
            pushed = consumer.receive_json()
            assert pushed["data"]["devices"][0]["raw"] == raw
            cached = client.get("/api/latest-data?device_id=esp32-raw").json()["data"]
            assert cached[0]["data"]["devices"][0]["raw"] == raw

