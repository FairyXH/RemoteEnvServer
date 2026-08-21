from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse

from .bus import RemoteBus
from .database import Database
from .models import TokenCreateRequest, TokenToggleRequest

LOGGER = logging.getLogger("remote_env.api")


DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Remote Environment Server</title>
<style>body{font-family:system-ui;background:#101114;color:#eee;margin:2rem;max-width:1000px}section{background:#1b1d22;border-radius:12px;padding:1rem;margin:1rem 0}pre{white-space:pre-wrap;color:#b9d7ff}button,input{padding:.5rem .8rem;margin:.2rem;border-radius:6px;border:1px solid #555;background:#252830;color:#eee}button{cursor:pointer}</style></head>
<body><h1>Remote Environment Server</h1><section><h2>Dashboard</h2><pre id="stats">loading...</pre></section>
<section><h2>Devices</h2><pre id="devices">loading...</pre></section>
<section><h2>Create token</h2>
<button onclick="createConsumerToken()">Create consumer token</button>
<div><input id="deviceId" placeholder="Device ID，例如 esp32-001"><input id="deviceLabel" placeholder="Device label"><button onclick="createDeviceToken()">Create device token</button></div>
<pre id="token"></pre></section>
<script>
async function load(){let s=await fetch('/api/dashboard');let d=await s.json();stats.textContent=JSON.stringify(d.stats,null,2);devices.textContent=JSON.stringify(d.devices,null,2)}
async function createToken(body){let r=await fetch('/api/tokens',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});token.textContent=JSON.stringify(await r.json(),null,2);load()}
function createConsumerToken(){createToken({kind:'consumer',label:'dashboard'})}
function createDeviceToken(){let id=deviceId.value.trim();if(!id){token.textContent='Device ID is required';return}createToken({kind:'device',device_id:id,label:deviceLabel.value.trim()||id})}
load();setInterval(load,3000);
</script></body></html>"""


def create_app(*, database_path: str | Path | None = None) -> FastAPI:
    data_path = Path(database_path or os.environ.get("REMOTE_ENV_DB", "./data/remote_env.sqlite3"))
    database = Database(data_path)
    bus = RemoteBus(database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.database = database
        app.state.bus = bus
        yield
        database.close()

    app = FastAPI(title="Remote Environment Server", version="0.1.0", lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    async def dashboard() -> str:
        return DASHBOARD_HTML

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "stats": database.stats()}

    @app.get("/api/dashboard")
    async def dashboard_data() -> dict[str, Any]:
        return {"stats": {**database.stats(), **bus.metrics}, "devices": database.list_devices()}

    @app.get("/api/devices")
    async def devices() -> dict[str, Any]:
        return {"devices": database.list_devices()}

    @app.get("/api/tokens")
    async def tokens() -> dict[str, Any]:
        return {
            "tokens": [
                {
                    "id": token.token_id,
                    "kind": token.token_kind,
                    "device_id": token.device_id,
                    "label": token.label,
                    "enabled": token.enabled,
                    "created_at": token.created_at,
                    "last_used_at": token.last_used_at,
                }
                for token in database.list_tokens()
            ]
        }

    @app.post("/api/tokens")
    async def create_token(request: TokenCreateRequest) -> dict[str, Any]:
        if request.kind == "device" and not request.device_id:
            raise HTTPException(status_code=422, detail="device_id is required for device tokens")
        record, raw = database.create_token(
            kind=request.kind,
            device_id=request.device_id,
            label=request.label,
        )
        # Raw token is returned exactly once to the explicit management action.
        return {
            "id": record.token_id,
            "kind": record.token_kind,
            "device_id": record.device_id,
            "token": raw,
            "fingerprint": raw[-12:],
        }

    @app.post("/api/tokens/{token_id}/enabled")
    async def toggle_token(token_id: int, request: TokenToggleRequest) -> dict[str, Any]:
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.set_token_enabled(token_id, request.enabled)
        return {"ok": True}

    @app.post("/api/tokens/{token_id}/revoke")
    async def revoke_token(token_id: int) -> dict[str, Any]:
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.revoke_token(token_id)
        return {"ok": True}

    @app.delete("/api/tokens/{token_id}")
    async def delete_token(token_id: int) -> dict[str, Any]:
        database.delete_token(token_id)
        return {"ok": True}

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await bus.handle(websocket)

    return app


app = create_app()
