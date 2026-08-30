from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import struct
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from .bus import RemoteBus
from .database import Database, now_ms
from .models import AdminLoginRequest, AdminPasswordChangeRequest, AdminSettingsRequest, AdminSetupRequest, AdminTotpEnableRequest, BatchActionRequest, DeviceCreateRequest, DeviceUpdateRequest, TokenAccessRequest, TokenCreateRequest, TokenToggleRequest

ADMIN_PASSWORD_KEY = "admin_password_hash"
ADMIN_TOTP_SECRET_KEY = "admin_totp_secret"
ADMIN_TOTP_ENABLED_KEY = "admin_totp_enabled"
ADMIN_TOTP_TOLERANCE_KEY = "admin_totp_tolerance"
LOGGER = logging.getLogger("remote_env.api")


class PrefixPathMiddleware:
    """Accept requests where the reverse proxy keeps the public path prefix."""

    def __init__(self, app: ASGIApp, prefix: str = "") -> None:
        self.app = app
        normalized = "/" + prefix.strip("/") if prefix.strip("/") else ""
        self.prefix = normalized

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.prefix and scope["type"] in {"http", "websocket"}:
            path = scope.get("path", "")
            if scope["type"] == "http" and path == self.prefix:
                headers = [(b"location", (self.prefix + "/").encode("utf-8"))]
                await send({"type": "http.response.start", "status": 307, "headers": headers})
                await send({"type": "http.response.body", "body": b""})
                return
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope = dict(scope)
                scope["path"] = path[len(self.prefix):] or "/"
                raw_path = scope.get("raw_path")
                if raw_path:
                    scope["raw_path"] = raw_path[len(self.prefix.encode("utf-8")):] or b"/"
                scope["root_path"] = self.prefix
        await self.app(scope, receive, send)


def _proxy_prefix(request: Request) -> str:
    """Return the externally visible path prefix supplied by the proxy."""
    forwarded = request.headers.get("x-forwarded-prefix", "")
    prefix = forwarded.split(",", 1)[0].strip() or request.scope.get("root_path", "")
    return "/" + prefix.strip("/") if prefix.strip("/") else ""


def _render_document(document: str, request: Request) -> str:
    """Use document-relative routes so the reverse-proxy directory is preserved."""
    for route in ("/api", "/admin", "/healthz", "/ws"):
        document = document.replace(f"'{route}", f"'./{route[1:]}")
        document = document.replace(chr(34) + route, chr(34) + "./" + route[1:])
        document = document.replace(f"`{route}", f"`./{route[1:]}")
    runtime = (
        "<script>"
        "const __serverProxyPrefix=" + json.dumps(_proxy_prefix(request)) + ";"
        "const __nativeFetch=window.fetch.bind(window);"
        "window.fetch=(input,init)=>{"
        "if(typeof input==='string'&&input.startsWith('/'))input='.'+input;"
        "return __nativeFetch(input,init)};"
        "</script>"
    )
    document = document.replace("<script>", runtime + "<script>", 1)
    return document


def _totp_code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{value:06d}"


def _verify_totp(secret: str, code: str, tolerance: int) -> bool:
    if not (code.isdigit() and len(code) == 6):
        return False
    counter = int(time.time() // 30)
    return any(hmac.compare_digest(_totp_code(secret, counter + offset), code) for offset in range(-tolerance, tolerance + 1))


def _totp_uri(secret: str) -> str:
    return "otpauth://totp/RemoteEnvServer:admin?secret=" + secret + "&issuer=RemoteEnvServer"


def _totp_qr_data_uri(uri: str) -> str:
    import qrcode
    image = qrcode.make(uri)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


ADMIN_SETUP_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>设置管理员密码</title><style>body{font-family:system-ui;background:#0b0d11;color:#eef1f7;display:grid;place-items:center;height:100vh}.card{background:#1c2330;padding:28px;border-radius:18px;width:min(90vw,420px)}input,button{display:block;width:100%;box-sizing:border-box;margin:10px 0;padding:12px;border-radius:8px;border:1px solid #46536a;background:#10151f;color:#fff}button{background:#3478e5;cursor:pointer}</style><div class="card"><h1>首次设置管理员密码</h1><p>密码至少 12 个字符。</p><input id="p" type="password" placeholder="管理员密码"><input id="q" type="password" placeholder="确认密码"><button onclick="setup()">设置并进入</button><pre id="e"></pre></div><script>async function setup(){let r=await fetch('/admin/setup',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:p.value,password_confirm:q.value})});if(r.ok)location.reload();else e.textContent=(await r.json()).detail}</script>"""
ADMIN_LOGIN_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>管理员登录</title><style>body{font-family:system-ui;background:#0b0d11;color:#eef1f7;display:grid;place-items:center;height:100vh}.card{background:#1c2330;padding:28px;border-radius:18px;width:min(90vw,420px)}input,button{display:block;width:100%;box-sizing:border-box;margin:10px 0;padding:12px;border-radius:8px;border:1px solid #46536a;background:#10151f;color:#fff}button{background:#3478e5;cursor:pointer}</style><div class="card"><h1>管理员登录</h1><input id="p" type="password" placeholder="管理员密码"><input id="code" inputmode="numeric" maxlength="6" placeholder="TOTP 验证码" style="display:none"><button onclick="login()">登录</button><pre id="e"></pre></div><script>function errorText(detail){if(typeof detail==='string')return detail;if(Array.isArray(detail))return detail.map(x=>x.msg||x.message||String(x)).join('; ');try{return JSON.stringify(detail)}catch(_){return '请求失败'}}async function login(){let r=await fetch('./admin/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:p.value,totp_code:code.value||null})});let d=await r.json();if(r.ok)location.href='./';else if(r.status===428){code.style.display='block';code.focus();e.textContent='请输入 Authenticator 的 6 位验证码后再次点击登录'}else e.textContent=errorText(d.detail)||'登录失败'}</script>"""
DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta http-equiv="Content-Security-Policy" content="default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:; frame-ancestors 'none'"><script src="/static/js/echarts.min.js"></script><title>Remote Environment Console</title>
<style>
:root{color-scheme:light;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Display","Segoe UI",sans-serif;--bg:#f5f5f7;--panel:rgba(255,255,255,.82);--surface:rgba(255,255,255,.88);--surface2:#ffffff;--text:#1d1d1f;--muted:#6e6e73;--subtle:#86868b;--line:rgba(0,0,0,.09);--accent:#0071e3;--green:#16803c;--red:#d70015} :root[data-theme="dark"]{color-scheme:dark;--bg:#000;--panel:rgba(29,29,31,.88);--surface:#1d1d1f;--surface2:#2c2c2e;--text:#f5f5f7;--muted:#a1a1a6;--subtle:#86868b;--line:rgba(255,255,255,.14);--accent:#2997ff;--green:#30d158;--red:#ff453a}@media(prefers-color-scheme:dark){:root:not([data-theme="light"]){color-scheme:dark;--bg:#000;--panel:rgba(29,29,31,.88);--surface:#1d1d1f;--surface2:#2c2c2e;--text:#f5f5f7;--muted:#a1a1a6;--subtle:#86868b;--line:rgba(255,255,255,.14);--accent:#2997ff;--green:#30d158;--red:#ff453a}}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-size:14px;transition:background .3s ease,color .3s ease}button,input,select{font:inherit;color:var(--text);background:rgba(127,127,127,.08);border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-height:44px}button{cursor:pointer;transition:transform .2s ease,background .2s ease,filter .2s ease}button:hover{background:rgba(127,127,127,.16);transform:translateY(-1px)}button.primary{background:var(--accent);border-color:var(--accent);color:#fff}button.primary:hover{filter:brightness(1.08)}.shell{min-height:100vh;display:grid;grid-template-columns:248px 1fr}.sidebar{background:var(--panel);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);border-right:1px solid var(--line);padding:28px 16px;position:sticky;top:0;height:100vh}.brand{padding:4px 12px 32px}.brand strong{display:block;font-size:17px;letter-spacing:-.3px}.brand span{display:block;color:var(--muted);font-size:12px;margin-top:6px}.nav-label{color:var(--subtle);font-size:11px;text-transform:uppercase;letter-spacing:.08em;padding:12px 12px 8px}.nav-button{display:flex;align-items:center;gap:10px;width:100%;border:0;background:transparent;text-align:left;color:var(--muted);margin:3px 0;padding:10px 12px;border-radius:10px}.nav-button.active,.nav-button:hover{color:var(--text);background:rgba(127,127,127,.12)}.nav-icon{width:18px;text-align:center;color:var(--accent)}.main{min-width:0}.topbar{height:82px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;padding:0 40px;background:var(--panel);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);position:sticky;top:0;z-index:4}.topbar h1{font-size:21px;font-weight:600;letter-spacing:-.4px;margin:0}.topbar .muted{margin-top:5px}.top-actions{display:flex;align-items:center;gap:8px}.theme-button{min-width:44px;padding:8px 12px}.content{max-width:1440px;padding:40px 40px 64px}.view{display:none}.view.active{display:block;animation:fadeUp .3s ease both}.view-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:28px}.view-head h2{font-size:28px;font-weight:600;letter-spacing:-.7px;margin:0 0 8px}.muted{color:var(--muted);font-size:13px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px}.card{background:var(--surface);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);border:1px solid var(--line);border-radius:16px;padding:20px;box-shadow:0 8px 30px rgba(0,0,0,.06);transition:transform .25s ease,box-shadow .25s ease,border-color .25s ease}.card:hover{transform:translateY(-2px);box-shadow:0 12px 36px rgba(0,0,0,.1)}.metric{font-size:30px;font-weight:600;letter-spacing:-1px;margin-top:10px}.metric-card{min-height:122px}.section{margin-top:40px}.section-title{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px}.section-title h3{font-size:16px;font-weight:600;margin:0}.online{color:var(--green)}.offline{color:var(--red)}.pill{display:inline-block;border:1px solid var(--line);border-radius:980px;padding:4px 9px;color:var(--muted);font-size:12px;margin:2px}.device-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:16px}.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.token{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;word-break:break-all;color:#b35b00;background:rgba(255,149,0,.1);padding:12px;border-radius:10px}.empty{color:var(--muted);padding:28px 0}.token-tabs{display:flex;gap:8px;margin:-8px 0 20px}.tab{border-radius:980px;padding:8px 16px}.tab.active{background:var(--accent);color:#fff;border-color:var(--accent)}.token-summary{display:flex;flex-wrap:wrap;gap:10px;color:var(--muted);font-size:12px;margin-top:12px}.token-summary span{padding-right:10px;border-right:1px solid var(--line)}.token-summary span:last-child{border-right:0}.overview-devices-card{margin-top:24px}.guide{margin-top:16px}.data-device:hover{border-color:var(--accent);background:rgba(0,113,227,.06)}.data-device h3{margin:0;font-size:16px;font-weight:600}.data-device .device-meta{margin-top:8px}.data-modal{position:fixed;inset:0;z-index:20;background:rgba(0,0,0,.45);display:grid;place-items:center;padding:20px;animation:fadeIn .2s ease}.data-dialog{width:min(720px,94vw);max-height:82vh;overflow:auto;background:var(--surface2);border:1px solid var(--line);border-radius:18px;padding:24px;box-shadow:0 18px 60px rgba(0,0,0,.28);animation:fadeUp .25s ease}.data-dialog-head{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;margin-bottom:8px}.data-items{margin-top:14px}.data-item{border:1px solid color-mix(in srgb,var(--accent) 22%,var(--line));border-left:4px solid var(--accent);border-radius:14px;padding:0 16px 16px;margin:16px 0;background:color-mix(in srgb,var(--surface2) 96%,var(--accent) 4%);box-shadow:0 4px 18px rgba(0,0,0,.06)}.data-type-summary{display:flex;align-items:center;gap:8px;flex-wrap:wrap;cursor:pointer;list-style:none;padding:16px 0;border-bottom:1px solid color-mix(in srgb,var(--accent) 28%,var(--line));font-size:15px}.data-type-summary::-webkit-details-marker{display:none}.data-type-summary::before{content:'▸';color:var(--accent);font-size:14px;transition:transform .18s ease}.data-type-card[open]>.data-type-summary::before{transform:rotate(90deg)}.data-type-summary small{margin-left:auto;color:var(--muted);font-size:11px;overflow-wrap:anywhere}.data-type-content{padding-top:2px}.data-raw{margin-top:12px;border:1px dashed color-mix(in srgb,var(--accent) 38%,var(--line));border-radius:10px;background:rgba(127,127,127,.05)}.data-raw summary{cursor:pointer;padding:10px 12px;color:var(--accent);font-size:12px;font-weight:600}.data-raw pre{margin:0;padding:12px;max-height:320px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:11px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--muted)}.data-row{border-top:1px solid var(--line);padding:10px 0}.data-table-scroll{width:100%;overflow-x:auto;overflow-y:hidden;-webkit-overflow-scrolling:touch;border:1px solid var(--line);border-radius:10px}.data-table{width:max-content;min-width:100%;border-collapse:collapse;table-layout:fixed}.data-table th,.data-table td{padding:10px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;white-space:normal;overflow-wrap:anywhere;word-break:break-word;line-height:1.45}.data-table th{position:sticky;top:0;background:var(--surface2);color:var(--muted);font-size:12px;font-weight:600;z-index:1}.data-table td{min-width:110px;max-width:280px;font-size:12px}.data-table th:first-child,.data-table td:first-child{width:52px;min-width:52px;max-width:52px;text-align:center;color:var(--muted)}.data-table td small{color:var(--muted);white-space:nowrap}.data-section{margin-top:18px;padding-top:14px;border-top:1px solid var(--line)}.data-section h4{margin:0 0 10px;font-size:14px}.data-fields{display:grid;gap:7px}.data-field{display:grid;grid-template-columns:minmax(120px,30%) 1fr;gap:12px;padding:7px 9px;border-radius:8px;background:rgba(127,127,127,.06);min-width:0}.data-field-label{color:var(--muted);font-size:12px}.data-field-value{min-width:0;overflow-wrap:anywhere}.data-field-value small{color:var(--muted);font-size:11px}.data-record{display:grid;grid-template-columns:34px repeat(auto-fit,minmax(180px,1fr));gap:7px 10px;padding:12px 0;border-top:1px solid var(--line)}.data-record>strong{color:var(--accent);padding-top:7px}.data-record .data-field{background:transparent;padding:6px 0}.data-record .data-field-label{font-size:11px}.data-record .data-field-value{font-size:12px}@media(max-width:760px){.data-field{grid-template-columns:1fr;gap:3px}.data-record{grid-template-columns:26px 1fr}.data-record .data-field{grid-column:2}}.modal{margin-top:16px}.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}.form-grid input{width:100%}.toast{position:fixed;right:24px;bottom:24px;background:var(--surface2);border:1px solid var(--line);padding:13px 16px;border-radius:12px;display:none;box-shadow:0 8px 30px rgba(0,0,0,.16)}.toast.show{display:block;animation:fadeUp .2s ease}.app-dialog-backdrop{position:fixed;inset:0;z-index:40;background:rgba(0,0,0,.45);display:grid;place-items:center;padding:20px;animation:fadeIn .18s ease}.app-dialog{width:min(460px,94vw);background:var(--surface2);border:1px solid var(--line);border-radius:18px;padding:24px;box-shadow:0 18px 60px rgba(0,0,0,.28);animation:fadeUp .22s ease}.app-dialog h2{margin:0 0 8px;font-size:20px}.app-dialog-message{color:var(--muted);line-height:1.55;white-space:pre-wrap}.app-dialog-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:22px}.app-dialog input{width:100%;margin-top:14px}@keyframes fadeUp{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}@keyframes fadeIn{from{opacity:0}to{opacity:1}}@media(max-width:760px){.shell{display:block}.sidebar{position:fixed;z-index:5;left:-256px;transition:left .25s ease;width:248px}.sidebar.open{left:0}.topbar{padding:0 18px}.content{padding:28px 18px}.menu{display:block!important}.topbar h1{font-size:18px}.top-actions button:last-child{display:none}}.menu{display:none;border:0;background:transparent;font-size:20px;padding:8px}.mgmt-search-field{position:relative;display:inline-flex;align-items:center}.mgmt-search-field input{padding-right:38px}.mgmt-search-clear{position:absolute;right:4px;top:4px;width:34px;min-height:34px;height:34px;padding:0;border:0;background:transparent;color:var(--muted);font-size:18px;line-height:1}.mgmt-search-clear:hover{transform:none;background:rgba(127,127,127,.14);color:var(--text)}.mgmt-pagebar{display:flex;justify-content:center;align-items:center;gap:14px;margin:20px 0 4px}.view-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.batch-dialog{width:min(860px,94vw)}.batch-steps{display:flex;align-items:center;justify-content:center;gap:12px;margin:22px 0 26px;color:var(--muted);font-size:13px}.batch-steps span.active{color:var(--accent);font-weight:600}.batch-steps i{font-style:normal;color:var(--subtle)}.batch-form{display:grid;gap:18px}.batch-field{display:grid;gap:8px}.batch-field>label{font-weight:600}.batch-mode{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.batch-mode-card{display:flex;align-items:center;gap:8px;padding:16px;border:1px solid var(--line);border-radius:12px;background:rgba(127,127,127,.06);cursor:pointer}.batch-mode-card.active{border-color:var(--accent);background:rgba(0,113,227,.08)}.batch-mode-card small{display:block;color:var(--muted);margin-left:auto}.batch-mode-card.disabled{opacity:.5;cursor:not-allowed}.batch-actions{justify-content:flex-end}.batch-summary{display:flex;gap:18px;flex-wrap:wrap;padding:12px;border:1px solid var(--line);border-radius:10px;color:var(--muted)}.batch-preview{overflow:auto;border:1px solid var(--line);border-radius:12px}.batch-preview table{width:100%;border-collapse:collapse;min-width:600px}.batch-preview th,.batch-preview td{text-align:left;padding:11px 13px;border-bottom:1px solid var(--line);white-space:nowrap}.batch-preview th{color:var(--muted);font-weight:600;background:rgba(127,127,127,.06)}.batch-preview tr:last-child td{border-bottom:0}.batch-more,.batch-result-note{padding:12px}.batch-result-note{margin:12px 0;border-radius:10px;color:var(--muted);background:rgba(255,149,0,.1)}
.access-device-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;max-height:360px;overflow:auto;padding:4px}.access-device-card{display:flex;align-items:flex-start;gap:10px;min-height:74px;padding:13px;border:1px solid var(--line);border-radius:14px;background:rgba(127,127,127,.06);cursor:pointer;transition:background .2s ease,border-color .2s ease,transform .2s ease}.access-device-card:hover{background:rgba(127,127,127,.13);border-color:var(--accent);transform:translateY(-1px)}.access-device-card:has(input:checked){border-color:var(--accent);background:rgba(0,113,227,.1);box-shadow:0 0 0 1px rgba(0,113,227,.16)}.access-device-card input{width:18px;height:18px;min-height:18px;margin:2px 0 0;accent-color:var(--accent);flex:none}.access-device-card-content{display:flex;min-width:0;flex-direction:column;gap:4px}.access-device-card-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}.access-device-card-id{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted);font:11px ui-monospace,SFMono-Regular,Consolas,monospace}.access-device-card-status{font-size:11px;color:var(--muted)}#chartDeviceChecks{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;max-height:300px;overflow:auto;padding:8px;border:1px solid var(--line);border-radius:12px;background:rgba(127,127,127,.06)}.chart-legend{display:flex;flex-wrap:wrap;gap:7px 14px;margin:14px 0 6px;padding:0 2px}.chart-legend-item{display:inline-flex;align-items:center;gap:7px;color:var(--muted);font-size:12px}.chart-legend-item i{width:8px;height:8px;border-radius:50%;display:inline-block;box-shadow:0 0 0 3px color-mix(in srgb,currentColor 10%,transparent)}.chart-tooltip{position:fixed;z-index:50;display:none;pointer-events:none;min-width:148px;padding:11px 13px;border:1px solid color-mix(in srgb,var(--line) 72%,transparent);border-radius:12px;background:color-mix(in srgb,var(--surface2) 94%,white 6%);box-shadow:0 10px 30px rgba(15,23,42,.14);backdrop-filter:blur(14px);color:var(--text);font-size:12px;line-height:1.65;white-space:nowrap}.chart-tooltip.show{display:block}.chart-tooltip b{display:block;margin-bottom:4px;font-size:12px;font-weight:650}.chart-tooltip i{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;box-shadow:0 0 0 3px color-mix(in srgb,currentColor 12%,transparent)}.chart-picker-head,.chart-picker-footer{display:flex;justify-content:space-between;align-items:center;gap:12px}#chartDeviceChecks label:hover{background:rgba(127,127,127,.13);border-color:var(--accent);transform:translateY(-1px)}#chartDeviceChecks label:has(input:checked){border-color:var(--accent);background:rgba(0,113,227,.1);box-shadow:0 0 0 1px rgba(0,113,227,.16)}#chartDeviceChecks input{width:18px;height:18px;margin:2px 0 0;accent-color:var(--accent);flex:none}#chartDeviceChecks label span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}#chartDeviceChecks label small{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted);font:11px ui-monospace,SFMono-Regular,Consolas,monospace;margin-top:4px}.chart-picker-head,.chart-picker-footer{display:flex;justify-content:space-between;align-items:center;gap:12px}.chart-picker-footer{margin-top:10px}.chart-card{margin-top:32px;overflow:hidden}.data-details-card{margin-top:32px}.copy-id{min-height:30px;padding:5px 9px;border-radius:8px;font-size:12px}.note-line{margin-top:8px}#statsChart{width:100%;height:360px;min-height:280px;border-radius:14px;background:linear-gradient(180deg,rgba(127,127,127,.035),rgba(127,127,127,.012));overflow:visible}.token-card{position:relative}.token-select{position:absolute;top:16px;left:16px;width:18px;height:18px;min-height:18px;padding:0;margin:0;accent-color:var(--accent);z-index:1}.token-card h3{padding-left:28px}.token-copy{display:flex;align-items:center;gap:10px}.token-copy .token{flex:1;margin:0}.token-copy button{white-space:nowrap;min-height:36px;padding:7px 10px}@media(max-width:760px){
:root{font-size:15px}
body{overflow-x:hidden}
.shell{display:block;min-height:100dvh}
.sidebar{position:fixed;inset:0 auto 0 0;width:min(84vw,288px);height:100dvh;min-height:100dvh;padding:calc(20px + env(safe-area-inset-top)) 14px calc(20px + env(safe-area-inset-bottom));transform:translateX(-105%);transition:transform .25s ease;box-shadow:16px 0 40px rgba(0,0,0,.18);overflow-y:auto}
.sidebar.open{left:0;transform:translateX(0)}
.main{width:100%;min-width:0}
.topbar{height:auto;min-height:72px;padding:calc(10px + env(safe-area-inset-top)) 14px 12px;gap:10px;align-items:flex-start}
.topbar>div:first-child{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:8px;min-width:0}
.topbar>div:first-child>.muted{grid-column:2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.menu{display:block!important;grid-row:1 / span 2;margin:-2px 0 0 -6px}
.topbar h1{font-size:18px;line-height:1.25;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.top-actions{flex:none;gap:6px}
.top-actions button:last-child{display:block;padding:8px 10px;white-space:nowrap}
.content{width:100%;max-width:none;padding:24px 14px calc(40px + env(safe-area-inset-bottom))}
.view-head{flex-direction:column;gap:14px;margin-bottom:20px}
.view-head h2{font-size:24px}
.view-actions,.toolbar,.mgmt-toolbar{width:100%;align-items:stretch}
.view-actions>*:not(#mgmt-collectors-slot):not(#mgmt-clients-slot):not(#mgmt-tokens-slot),.toolbar>button,.toolbar>input,.toolbar>select{flex:1 1 150px}
.grid{grid-template-columns:minmax(0,1fr);gap:12px}
.card{min-width:0;padding:16px;border-radius:14px}
.metric-card{min-height:96px}
.metric{font-size:26px}
.section-title{align-items:flex-start;gap:10px;flex-wrap:wrap}
.section-title>div{min-width:0;flex:1 1 180px}
.section-title select{width:100%;max-width:180px}
.device-actions{gap:8px}
.device-actions button{flex:1 1 120px}
.token-tabs{overflow-x:auto;padding-bottom:4px;margin:0 0 16px}
.tab{flex:0 0 auto;white-space:nowrap}
.token-summary{gap:8px}
.token-summary span{border-right:0;padding-right:0;flex:1 1 45%}
.token-copy{align-items:stretch;flex-direction:column}
.token-copy button{width:100%}
.mgmt-toolbar{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px}
.mgmt-toolbar .mgmt-search-field{grid-column:1 / -1;width:100%}
.mgmt-toolbar .mgmt-search-field input{width:100%}
.mgmt-toolbar select{min-width:0;width:100%}
.mgmt-pagebar{flex-wrap:wrap;gap:8px;margin:16px 0 2px}
.mgmt-pagebar .muted{flex:1 1 100%;text-align:center;order:-1}
.data-modal,.app-dialog-backdrop{padding:calc(10px + env(safe-area-inset-top)) 10px calc(10px + env(safe-area-inset-bottom));place-items:end center}
.data-dialog,.app-dialog{width:100%;max-width:none;max-height:calc(100dvh - 20px - env(safe-area-inset-top) - env(safe-area-inset-bottom));border-radius:18px 18px 12px 12px;padding:18px;overflow:auto}
.data-dialog-head{position:sticky;top:-18px;padding:2px 0 12px;background:var(--surface2);z-index:1}
.app-dialog-actions{flex-direction:column-reverse;gap:10px}
.app-dialog-actions button{width:100%}
.form-grid{grid-template-columns:minmax(0,1fr)}
.batch-mode{grid-template-columns:minmax(0,1fr)}
.batch-steps{justify-content:flex-start;overflow-x:auto;white-space:nowrap;gap:8px;margin:16px 0 20px}
.batch-actions{flex-direction:column-reverse}
.batch-actions button{width:100%}
.batch-preview th,.batch-preview td{padding:9px 10px}
.access-device-grid,#chartDeviceChecks{grid-template-columns:minmax(0,1fr);max-height:42dvh}
.chart-picker-head,.chart-picker-footer{align-items:stretch;flex-direction:column}
.chart-picker-footer .device-actions{margin-top:0}
.chart-picker-footer .device-actions button{flex:1}
#statsChart{height:300px;min-height:240px}
.chart-tooltip{max-width:calc(100vw - 24px);white-space:normal}
.toast{left:14px;right:14px;bottom:calc(14px + env(safe-area-inset-bottom));text-align:center}
}
@media(min-width:761px){.menu{display:none!important}}
@media(min-width:761px) and (max-width:1100px){.content{padding-left:24px;padding-right:24px}.topbar{padding-left:24px;padding-right:24px}.grid{grid-template-columns:repeat(auto-fit,minmax(200px,1fr))}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition-duration:.01ms!important;animation-duration:.01ms!important}}
</style></head><body><div class="shell"><aside class="sidebar" id="sidebar"><div class="brand"><strong>Remote Environment</strong><span>管理控制台</span></div><div class="nav-label">工作区</div><button class="nav-button active" data-view="overview"><span class="nav-icon">◈</span>总览</button><button class="nav-button" data-view="collectors"><span class="nav-icon">⌁</span>采集设备管理</button><button class="nav-button" data-view="clients"><span class="nav-icon">◌</span>客户端设备管理</button><button class="nav-button" data-view="tokens"><span class="nav-icon">⌘</span>Token 管理</button><button class="nav-button" data-view="data"><span class="nav-icon">▤</span>数据面板</button><button class="nav-button" data-view="settings"><span class="nav-icon">⚙</span>设置</button></aside><div class="main"><header class="topbar"><div><button class="menu" id="menu">☰</button><h1 id="pageTitle">总览</h1><div class="muted" id="pageSubtitle">设备、连接与数据总线状态</div></div><div class="top-actions"><button class="theme-button" id="themeButton" onclick="toggleTheme()" title="切换主题">◐</button><button onclick="logout()">退出登录</button></div></header><main class="content"><section class="view active" id="view-overview"><div class="view-head"><div><h2>系统总览</h2><div class="muted">快速了解当前服务运行状态</div></div></div><section class="grid" id="metrics"></section><section class="card overview-devices-card"><div class="section-title"><h3>设备状态</h3><span class="muted">总览设备列表</span></div><section id="overviewDevices" class="grid"></section><div id="overviewDevicesPagebar" class="mgmt-pagebar"></div></section><div id="overviewGuide"></div></section><section class="view" id="view-collectors"><div class="view-head"><div><h2>采集设备管理</h2><div class="muted">管理环境数据采集端</div></div><div class="view-actions"><button class="primary" onclick="openTokenCreate('device')">添加采集设备</button><span id="mgmt-collectors-slot"></span></div></div><section id="collectorDevices" class="grid"></section></section><section class="view" id="view-clients"><div class="view-head"><div><h2>客户端设备管理</h2><div class="muted">管理订阅实时环境数据的消费端</div></div><div class="view-actions"><button class="primary" onclick="openTokenCreate('consumer')">添加客户端设备</button><span id="mgmt-clients-slot"></span></div></div><section id="clientDevices" class="grid"></section></section><section class="view" id="view-tokens"><div class="view-head"><div><h2>Token 管理</h2><div class="muted">分开管理客户端与采集端访问凭证</div></div><span id="mgmt-tokens-slot"></span></div><div class="token-tabs"><button class="tab active" data-token-filter="all">全部</button><button class="tab" data-token-filter="consumer">客户端 Token</button><button class="tab" data-token-filter="device">采集端 Token</button></div><section id="tokens" class="grid"></section></section><section class="view" id="view-settings"><div class="view-head"><div><h2>设置</h2><div class="muted">管理管理员登录安全选项</div></div></div><section class="card"><div class="section-title"><div><h3>启用双重登录验证 (TOTP)</h3><div class="muted">使用 Authenticator 应用生成动态验证码，启用前需要扫码并验证一次。</div></div><input id="totpEnabled" type="checkbox" onchange="toggleTotp(this)"></div></section><section class="card" style="margin-top:16px"><div class="section-title"><div><h3>双重登录验证 (TOTP) 时间漂移容忍度</h3><div class="muted">允许客户端设备与服务器之间的最大时间差异。</div></div><select id="totpTolerance"><option value="0">禁用</option><option value="1">30s</option><option value="2">60s</option></select></div></section><section class="card" style="margin-top:16px"><div class="section-title"><div><h3>修改登录密码</h3><div class="muted">修改后当前登录会话保持有效。</div></div></div><div class="form-grid"><input id="currentPassword" type="password" placeholder="原密码"><input id="newPassword" type="password" placeholder="新密码"><input id="confirmPassword" type="password" placeholder="确认新密码"></div><div class="device-actions"><button onclick="changePassword()">修改密码</button></div></section><div class="device-actions"><button class="primary" onclick="saveSettings()">应用</button></div></section><section class="view" id="view-data"><div class="view-head"><div><h2>数据统计</h2><div class="muted">按时间范围分析上传量与客户端访问量</div></div><div class="toolbar"><button class="range-btn" onclick="setRange(1)">24 小时</button><button class="range-btn" onclick="setRange(7)">7 天</button><button class="range-btn" onclick="setRange(30)">30 天</button><input id="rangeStart" type="datetime-local"><input id="rangeEnd" type="datetime-local"><button class="primary" onclick="loadStatistics()">应用</button></div></div><section class="grid" id="dataMetrics"></section><section class="card chart-card"><div class="section-title"><div><h3>设备趋势</h3><div class="muted">勾选设备后点击应用，在同一张图中对比趋势</div></div><select id="chartMetric" onchange="renderChart()"><option value="uploads">上传量</option><option value="accesses">客户端访问量</option></select></div><div class="chart-picker"><div class="chart-picker-head"><strong>统计设备</strong><span id="chartDeviceSummary" class="muted">暂无设备</span></div><div id="chartDeviceChecks" class="chart-device-checks"></div><div class="chart-picker-footer"><span class="device-actions"><button type="button" id="chartPrev" onclick="changeChartDevicePage(-1)">上一页</button><button type="button" id="chartNext" onclick="changeChartDevicePage(1)">下一页</button></span><button type="button" class="primary" onclick="applyChartDevices()">应用</button></div></div><div id="chartLegend" class="chart-legend"><span class="muted">暂无已选择设备</span></div><div id="statsChart" role="img" aria-label="设备统计折线图"></div></section><section class="card data-details-card"><div class="section-title"><div><h3>设备详细信息</h3><div class="muted">按设备角色筛选最新环境数据</div></div><select id="dataRoleFilter" onchange="loadData()"><option value="all">全部</option><option value="collector">采集端</option><option value="client">客户端</option></select></div><section id="dataPanel" class="grid"></section></section></section><div id="modal" class="modal"></div></main></div></div><div id="dataDialog"></div><div id="appDialog"></div><div id="chartTooltip" class="chart-tooltip"></div><div id="toast" class="toast"></div>
<script>
const $=id=>document.getElementById(id);const esc=s=>String(s??'').replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',"'":'&#39;'}[c]));let devices=[];let currentView='overview';
function storageGet(key){try{return localStorage.getItem(key)}catch(e){return null}}function storageSet(key,value){try{localStorage.setItem(key,value)}catch(e){}}function applyTheme(theme){document.documentElement.dataset.theme=theme;let button=$('themeButton');if(button){button.textContent=theme==='dark'?'☀':'☾';button.title=theme==='dark'?'切换到浅色':'切换到深色'}storageSet('remote-theme',theme)}function toggleTheme(){let active=document.documentElement.dataset.theme||'light';applyTheme(active==='dark'?'light':'dark')}function initTheme(){let saved=storageGet('remote-theme');applyTheme(saved|| (matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'))}initTheme();
async function json(url,opt){let r=await fetch(url,opt);let d=await r.json();if(!r.ok){let detail=d.detail;if(Array.isArray(detail))detail=detail.map(x=>x.msg||x.message||JSON.stringify(x)).join('; ');else if(detail&&typeof detail==='object')detail=detail.message||detail.msg||JSON.stringify(detail);throw Error(detail||r.statusText)}return d}
function notify(text){let t=$('toast');t.textContent=text;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),1800)}
function showDialog(title,message,actions=[{label:'确定',primary:true,onClick:()=>closeAppDialog()}]){$('appDialog').innerHTML=`<div class="app-dialog-backdrop" onclick="if(event.target===this)closeAppDialog()"><section class="app-dialog"><h2>${esc(title)}</h2><div class="app-dialog-message">${esc(message)}</div><div class="app-dialog-actions">${actions.map((a,i)=>`<button class="${a.primary?'primary':''}" onclick="dialogAction(${i})">${esc(a.label)}</button>`).join('')}</div></section></div>`;window.dialogActions=actions}function dialogAction(index){let action=window.dialogActions?.[index]?.onClick;if(action)action()}function closeAppDialog(){$('appDialog').innerHTML='';window.dialogActions=[]}function showInputDialog(title,message,fields,submit){$('appDialog').innerHTML=`<div class="app-dialog-backdrop" onclick="if(event.target===this)closeAppDialog()"><section class="app-dialog"><h2>${esc(title)}</h2><div class="app-dialog-message">${esc(message)}</div>${fields.map(f=>`<input id="dialog-${esc(f.id)}" type="${f.type||'text'}" placeholder="${esc(f.placeholder||'')}" value="${esc(f.value||'')}">`).join('')}<div class="app-dialog-actions"><button onclick="closeAppDialog()">取消</button><button class="primary" onclick="submitDialog()">确定</button></div></section></div>`;window.submitDialog=()=>submit(Object.fromEntries(fields.map(f=>[f.id,$('dialog-'+f.id).value])))}
function metric(label,value){return `<article class="card metric-card"><div class="muted">${label}</div><div class="metric">${esc(value)}</div></article>`}
function deviceKind(d){return d.role==='client'?'client':'collector'}
function nav(view){currentView=view;document.querySelectorAll('.nav-button').forEach(b=>b.classList.toggle('active',b.dataset.view===view));document.querySelectorAll('.view').forEach(v=>v.classList.toggle('active',v.id==='view-'+view));let title={overview:'总览',collectors:'采集设备管理',clients:'客户端设备管理',tokens:'Token 管理',data:'数据统计',settings:'设置'}[view];$('pageTitle').textContent=title;$('pageSubtitle').textContent=view==='data'?'按时间范围查看上传与访问趋势':'设备、连接与数据总线状态';$('sidebar').classList.remove('open');if(view==='data'){requestAnimationFrame(()=>window.statsEcharts?.resize());if($('rangeStart').value)loadStatistics().then(()=>requestAnimationFrame(()=>window.statsEcharts?.resize())).catch(e=>showDialog('统计加载失败',e.message||'无法读取统计数据'))}}
document.querySelectorAll('.nav-button').forEach(b=>b.addEventListener('click',()=>nav(b.dataset.view)));document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>{window.tokenFilter=b.dataset.tokenFilter;mgmt.tokens.page=1;document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===b));loadTokens()}));$('menu').addEventListener('click',()=>$('sidebar').classList.toggle('open'));
async function loadSettings(){try{let d=await json('/admin/settings');let box=$('totpEnabled');window.totpEnabledState=d.totp_enabled;box.checked=d.totp_enabled;box.disabled=false;$('totpTolerance').value=String(d.totp_tolerance)}catch(e){showDialog('设置加载失败',e.message||'无法读取设置')}}
async function openTotpSetup(box){if(!box.checked)return;try{let d=await json('/admin/settings/totp/setup',{method:'POST'});$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog"><div class="data-dialog-head"><div><h2>设置 TOTP 双重验证</h2><div class="muted">使用 Authenticator 扫描二维码，然后输入当前 6 位验证码确认启用。</div></div><button onclick="closeModal();$('totpEnabled').checked=false">关闭</button></div><div style="text-align:center"><img src="${d.qr}" alt="TOTP 二维码" style="width:240px;height:240px;image-rendering:auto"><p class="muted">无法扫码时可手动输入密钥：<code>${esc(d.secret)}</code></p></div><input id="totpSetupCode" inputmode="numeric" maxlength="6" placeholder="6 位验证码"><div class="device-actions"><button class="primary" onclick="confirmTotpSetup('${esc(d.secret)}')">确定并启用</button><button onclick="closeModal();$('totpEnabled').checked=false">取消</button></div></section></div>`}catch(e){box.checked=false;showDialog('TOTP 设置失败',e.message||'无法生成二维码')}}
async function confirmTotpSetup(secret){let code=$('totpSetupCode').value.trim();try{await json('/admin/settings/totp/enable',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({secret,code})});closeModal();let box=$('totpEnabled');box.checked=true;box.disabled=false;notify('TOTP 已启用')}catch(e){showDialog('验证失败',e.message||'验证码不正确')}}
async function requestDisableTotp(){showDialog('关闭双重验证','确认关闭 TOTP 双重登录验证？关闭后管理员登录只需要密码。',[{label:'取消',onClick:()=>closeAppDialog()},{label:'确认关闭 (5s)',primary:true,onClick:()=>disableTotp()}]);let button=document.querySelector('.app-dialog-actions button.primary');if(!button)return;let remaining=5;button.disabled=true;let timer=setInterval(()=>{remaining--;if(remaining<=0){clearInterval(timer);button.disabled=false;button.textContent='确认关闭'}else button.textContent=`确认关闭 (${remaining}s)`},1000)}
async function disableTotp(){try{let d=await json('/admin/settings',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({totp_enabled:false,totp_tolerance:Number($('totpTolerance').value)})});closeAppDialog();window.totpEnabledState=d.totp_enabled;$('totpEnabled').checked=false;notify('TOTP 已关闭')}catch(e){showDialog('关闭失败',e.message||'无法关闭 TOTP')}}
async function saveSettings(){try{let d=await json('/admin/settings',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({totp_enabled:window.totpEnabledState===true,totp_tolerance:Number($('totpTolerance').value)})});window.totpEnabledState=d.totp_enabled;$('totpEnabled').checked=d.totp_enabled;notify('设置已应用')}catch(e){showDialog('保存失败',e.message||'设置保存失败')}}
async function toggleTotp(box){if(box.checked){if(window.totpEnabledState){box.checked=true;requestDisableTotp();return}return openTotpSetup(box)}if(window.totpEnabledState){box.checked=true;requestDisableTotp()}}
async function changePassword(){try{await json('/admin/password',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({current_password:$('currentPassword').value,new_password:$('newPassword').value,confirm_password:$('confirmPassword').value})});['currentPassword','newPassword','confirmPassword'].forEach(id=>$(id).value='');notify('登录密码已修改')}catch(e){showDialog('修改失败',e.message||'无法修改登录密码')}}
function closeModal(){$('modal').innerHTML=''}
async function load(){let d=await json('/api/dashboard');devices=d.devices;window.dashboardSummary=d.data_summary||{};let s=d.stats;$('metrics').innerHTML=metric('设备总数',s.devices)+metric('在线设备',s.online_devices)+metric('数据类型缓存',s.latest_data)+metric('实时数据消息',s.data_messages)+metric('错误数',s.errors);renderOverviewDevices();loadData();refreshManagementDeviceLists();$('overviewGuide').innerHTML=devices.length?'':`<article class="card guide"><h3>开始接入设备</h3><p class="muted">先创建采集端 Token，让采集设备上传环境数据；也可以创建客户端 Token，让客户端订阅数据。</p><div class="device-actions"><button class="primary" onclick="openTokenCreate('device')">创建采集端 Token</button><button onclick="openTokenCreate('consumer')">创建客户端 Token</button></div></article>`;if(!$('rangeStart').value)setRange(1);else loadStatistics().catch(e=>showDialog('统计加载失败',e.message||'无法读取统计数据'))}
function renderFilter(){let f=$('deviceFilter'),old=f.value;f.innerHTML='<option value="">全部设备</option>'+devices.map(x=>`<option value="${esc(x.device_id)}">${esc(x.name||x.device_id)}</option>`).join('');f.value=old}
function renderDevices(target,ds){let sorted=[...ds].sort((a,b)=>Number(b.online)-Number(a.online)||(Number(b.last_seen||0)-Number(a.last_seen||0))||String(a.device_id).localeCompare(String(b.device_id)));$(target).innerHTML=sorted.length?sorted.map(d=>`<article class="card"><h3>${esc(d.name||d.device_id)}</h3><div class="muted">${esc(d.device_id)} · ${esc(d.device_type)} · ${d.role==='client'?'客户端':'采集端'}</div><div class="muted">地址：${esc(d.remote||'暂无')} · 最近连接：${d.last_seen?new Date(d.last_seen).toLocaleString():'暂无'}</div><p class="${d.online?'online':'offline'}">● ${d.online?'在线':'离线'}</p><div>${(d.capabilities||[]).map(x=>`<span class="pill">${esc(x)}</span>`).join('')}</div><div class="muted">最后数据：${esc(d.last_data||'暂无')}</div><div class="device-actions"><button onclick='deleteDevice(${JSON.stringify(d.device_id)})'>删除</button></div></article>`).join(''):'<div class="card empty">暂无设备</div>'}
const overviewDevicesPageSize=12;let overviewDevicesPage=1;function renderOverviewDevices(){let totalPages=Math.max(1,Math.ceil(devices.length/overviewDevicesPageSize));overviewDevicesPage=Math.min(overviewDevicesPage,totalPages);let start=(overviewDevicesPage-1)*overviewDevicesPageSize;renderDevices('overviewDevices',devices.slice(start,start+overviewDevicesPageSize));$('overviewDevicesPagebar').innerHTML=`<button onclick="overviewDevicesMove(-1)" ${overviewDevicesPage<=1?'disabled':''}>上一页</button><span class="muted">第 ${overviewDevicesPage} / ${totalPages} 页，共 ${devices.length} 台设备</span><button onclick="overviewDevicesMove(1)" ${overviewDevicesPage>=totalPages?'disabled':''}>下一页</button>`}function overviewDevicesMove(delta){overviewDevicesPage=Math.max(1,overviewDevicesPage+delta);renderOverviewDevices()}
async function copyToken(value,button){try{await navigator.clipboard.writeText(value);let old=button.textContent;button.textContent='已复制';setTimeout(()=>button.textContent=old,1200)}catch(e){showDialog('复制 Token','请手动复制以下 Token：\\n'+value)}}
async function loadTokens(){let d=await json('/api/tokens');let filter=window.tokenFilter||'all';let tokens=d.tokens.filter(t=>filter==='all'||t.kind===filter);$('tokens').innerHTML=tokens.length?tokens.map(t=>{let dev=devices.find(x=>x.device_id===t.device_id);let kind=t.kind==='device'?'采集端':'客户端';let count=t.kind==='consumer'?(t.access_count??0):(dev?.data_count??0);let countLabel=t.kind==='consumer'?'访问量':'上传量';let online=dev?.online===true;return `<article class="card token-card" data-token-id="${t.id}" data-access="${esc(JSON.stringify(t.access||{}))}"><div class="section-title"><h3>${esc(t.label||kind)}</h3><span class="pill">${kind}</span></div><div class="muted">${t.device_id?`设备：${esc(dev?.name||t.device_id)} <button class="copy-id" onclick='copyToken(${JSON.stringify(t.device_id)},this)'>复制 ID</button>`:'订阅客户端 Token'}</div><div class="muted note-line">备注：${esc(t.note||'暂无')} <button class="copy-id" onclick='editTokenNote(${t.id},${JSON.stringify(t.note||'')})'>编辑备注</button></div><p class="token">${esc(t.token_value||'')}</p><div class="token-summary"><span>${countLabel} <b>${esc(count)}</b></span><span>创建于 ${new Date(t.created_at).toLocaleString()}</span><span class="${online?'online':'offline'}">${online?'在线':'离线'}</span></div><div class="device-actions"><button onclick='copyToken(${JSON.stringify(t.token_value||'')},this)'>复制</button>${t.kind==='consumer'?`<button onclick='openAccessDialog(${t.id})'>授权</button>`:''}<button onclick="toggleToken(${t.id},${!t.enabled})">${t.enabled?'禁用':'启用'}</button><button onclick="deleteToken(${t.id})">删除</button></div></article>`}).join(''):'<div class="card empty">暂无对应 Token</div>'}
async function saveTokenNote(id,note){try{await json('/api/tokens/'+id+'/note',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({note})});await loadTokens();notify('备注已保存')}catch(e){showDialog('备注保存失败',e.message||'无法保存备注')}}
function editTokenNote(id,note){showInputDialog('编辑设备备注','备注仅用于管理标记，不会影响连接权限。',[{id:'note',placeholder:'例如：客厅采集端、测试客户端',value:note||''}],v=>{closeAppDialog();saveTokenNote(id,v.note)})}
function openAccessDialog(tokenId){let token=document.querySelector(`[data-token-id="${tokenId}"]`);let access=token?JSON.parse(token.dataset.access||'{}'):{};let allowed=new Set(access.device_ids||[]);let all=access.allow_all===true;window.accessDevicesPage=0;window.accessDevicesPageSize=15;window.accessDevices=devices.filter(d=>d.role==='collector');window.accessAllowed=allowed;window.accessAll=all;$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog"><div class="data-dialog-head"><div><h2>客户端授权</h2><div class="muted">选择该客户端可以访问的采集设备；默认不授权任何设备。</div></div><button onclick="closeModal()">关闭</button></div><label class="access-all"><input id="accessAll" type="checkbox" ${all?'checked':''} onchange="toggleAccessAll(this)"> <strong>全部采集设备</strong><span class="muted">授权该客户端访问所有采集端</span></label><div id="accessDevices" class="access-list"></div><div id="accessDevicesPagebar" class="mgmt-pagebar"></div><div class="device-actions"><button class="primary" onclick="saveAccess(${tokenId})">保存授权</button><button onclick="closeModal()">取消</button></div></section></div>`;renderAccessDevices()}
function renderAccessDevices(){let all=$('accessAll').checked,list=window.accessDevices||[],pageSize=window.accessDevicesPageSize||15,totalPages=Math.max(1,Math.ceil(list.length/pageSize));window.accessDevicesPage=Math.min(window.accessDevicesPage||0,totalPages-1);let start=window.accessDevicesPage*pageSize;$('accessDevices').className='access-device-grid';$('accessDevices').innerHTML=list.slice(start,start+pageSize).map(d=>`<label class="access-device-card"><input class="access-device" type="checkbox" value="${esc(d.device_id)}" ${!all&&window.accessAllowed.has(d.device_id)?'checked':''} ${all?'disabled':''}><span class="access-device-card-content"><span class="access-device-card-name">${esc(d.name||d.device_id)}</span><span class="access-device-card-id">${esc(d.device_id)}</span><span class="access-device-card-status">${d.online?'在线':'离线'} · ${esc((d.device_type||'未知类型'))}</span></span></label>`).join('')||'<span class="muted">暂无采集设备</span>';$('accessDevicesPagebar').innerHTML=list.length>pageSize?`<button onclick="moveAccessDevices(-1)" ${window.accessDevicesPage<=0?'disabled':''}>上一页</button><span class="muted">第 ${window.accessDevicesPage+1}/${totalPages} 页 · 共 ${list.length} 个</span><button onclick="moveAccessDevices(1)" ${window.accessDevicesPage>=totalPages-1?'disabled':''}>下一页</button>`:''}
function moveAccessDevices(delta){let boxes=[...document.querySelectorAll('.access-device')];boxes.forEach(x=>x.checked?window.accessAllowed.add(x.value):window.accessAllowed.delete(x.value));window.accessDevicesPage=Math.max(0,window.accessDevicesPage+delta);renderAccessDevices()}
function toggleAccessAll(box){if(box.checked)window.accessAllowed.clear();renderAccessDevices()}
async function saveAccess(tokenId){let all=$('accessAll').checked;let ids=all?[]:[...window.accessAllowed];try{await json('/api/tokens/'+tokenId+'/access',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({allow_all:all,device_ids:ids})});closeModal();notify('客户端授权已更新');await loadTokens()}catch(e){showDialog('授权失败',e.message||'授权更新失败')}}

function setRange(days){let end=new Date(),start=new Date(end.getTime()-days*86400000);window.statsRangeDays=days;window.statsPresetDays=days;$('rangeStart').value=toInputDate(start);$('rangeEnd').value=toInputDate(end);loadStatistics().catch(e=>showDialog('统计加载失败',e.message||'无法读取统计数据'))}
function toInputDate(d){let p=n=>String(n).padStart(2,'0');return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`}
let statsData={uploads:{},accesses:{}},statisticsRequestId=0,chartDeviceIds=[],chartSelected=new Set(),chartPending=new Set(),chartDevicePage=0,chartPageSize=25,chartMaxSelected=8,chartDomainStart=0,chartDomainEnd=0,chartSvgWidth=1000,chartPlotLeft=80,chartPlotRight=960,chartPlotTop=42,chartPlotBottom=318;
async function loadStatistics(){if(window.statsPresetDays){let liveEnd=new Date(),liveStart=new Date(liveEnd.getTime()-window.statsPresetDays*86400000);$('rangeStart').value=toInputDate(liveStart);$('rangeEnd').value=toInputDate(liveEnd)}let start=new Date($('rangeStart').value).getTime(),end=new Date($('rangeEnd').value).getTime();if(!Number.isFinite(start)||!Number.isFinite(end)||end<=start){showDialog('统计范围无效','请选择有效的开始和结束时间。');return}let requestId=++statisticsRequestId,rangeDays=Math.max(1,(end-start)/86400000),bucket=window.chartBucketMs||60000;let d=await json(`/api/statistics?start=${start}&end=${end}&bucket=${bucket}`);if(requestId!==statisticsRequestId)return;statsData=d;window.chartBucketMs=Math.max(60000,Number(d.bucket_ms)||60000);let uploadTotal=Object.values(d.uploads||{}).flat().reduce((a,x)=>a+x.count,0),accessTotal=Object.values(d.accesses||{}).flat().reduce((a,x)=>a+x.count,0);$('dataMetrics').innerHTML=metric('上传事件',uploadTotal)+metric('客户端访问',accessTotal)+metric('统计设备',new Set([...Object.keys(d.uploads||{}),...Object.keys(d.accesses||{})]).size);let nextIds=[...new Set([...Object.keys(d.uploads||{}),...Object.keys(d.accesses||{})])].sort(),previousIds=new Set(chartDeviceIds);chartDeviceIds=nextIds;chartPending=new Set([...chartPending].filter(id=>chartDeviceIds.includes(id)));chartSelected=new Set([...chartSelected].filter(id=>chartDeviceIds.includes(id)));if(!previousIds.size){chartPending=new Set(chartDeviceIds.slice(0,chartMaxSelected));chartSelected=new Set(chartDeviceIds.slice(0,chartMaxSelected))}chartDevicePage=Math.min(chartDevicePage,Math.max(0,Math.ceil(chartDeviceIds.length/chartPageSize)-1));window.chartLabelStep=rangeDays<=1?1:rangeDays<=7?6:24;renderChartDevicePicker();renderChart()}
function renderChartDevicePicker(){let start=chartDevicePage*chartPageSize,page=chartDeviceIds.slice(start,start+chartPageSize);$('chartDeviceChecks').innerHTML=page.length?page.map(id=>`<label><input type="checkbox" value="${esc(id)}" ${chartPending.has(id)?'checked':''} onchange="toggleChartDevice('${esc(id)}',this.checked)"> <span>${esc(devices.find(x=>x.device_id===id)?.name||id)}</span><small>${esc(id)}</small></label>`).join(''):'<span class="muted">统计事件还未产生，请确认采集端已重新连接并上传新数据。</span>';$('chartDeviceSummary').textContent=chartDeviceIds.length?`已应用 ${chartSelected.size}/${chartDeviceIds.length} 台 · 待应用 ${chartPending.size}/${chartMaxSelected} 台 · 第 ${chartDevicePage+1}/${Math.max(1,Math.ceil(chartDeviceIds.length/chartPageSize))} 页`:'暂无设备';$('chartPrev').disabled=chartDevicePage===0;$('chartNext').disabled=start+chartPageSize>=chartDeviceIds.length}
function toggleChartDevice(id,checked){if(checked&&chartPending.size>=chartMaxSelected){renderChartDevicePicker();return}if(checked)chartPending.add(id);else chartPending.delete(id);renderChartDevicePicker()}function changeChartDevicePage(delta){let page=[...$('chartDeviceChecks').querySelectorAll('input')];page.forEach(x=>x.checked?chartPending.add(x.value):chartPending.delete(x.value));chartDevicePage=Math.max(0,Math.min(chartDevicePage+delta,Math.max(0,Math.ceil(chartDeviceIds.length/chartPageSize)-1)));renderChartDevicePicker()}
function applyChartDevices(){let page=[...$('chartDeviceChecks').querySelectorAll('input')];page.forEach(x=>x.checked?chartPending.add(x.value):chartPending.delete(x.value));if(chartPending.size>chartMaxSelected){chartPending=new Set([...chartPending].slice(0,chartMaxSelected));renderChartDevicePicker();showDialog('统计设备数量限制',`最多同时选择 ${chartMaxSelected} 台设备。`);return}chartSelected=new Set(chartPending);renderChartDevicePicker();renderChart();notify(`已应用 ${chartSelected.size} 台统计设备`)}
function monotoneChartPath(points){if(points.length<2)return '';let n=points.length,dx=[],slope=[],tangent=[],d=`M ${points[0][0]} ${points[0][1]}`,minY=points[0][1],maxY=points[0][1];for(let i=1;i<points.length;i++){let y=points[i][1];if(y<minY)minY=y;if(y>maxY)maxY=y}for(let i=0;i<n-1;i++){dx[i]=points[i+1][0]-points[i][0];slope[i]=dx[i]===0?0:(points[i+1][1]-points[i][1])/dx[i]}tangent[0]=slope[0];tangent[n-1]=slope[n-2];for(let i=1;i<n-1;i++){if(slope[i-1]*slope[i]<=0)tangent[i]=0;else tangent[i]=(slope[i-1]+slope[i])/2}for(let i=0;i<n-1;i++){let h=dx[i],m=slope[i],a=tangent[i],b=tangent[i+1];if(m===0){a=0;b=0}else{let alpha=a/m,beta=b/m,s=alpha*alpha+beta*beta;if(s>9){let scale=3/Math.sqrt(s);a=scale*alpha*m;b=scale*beta*m}}let c1x=points[i][0]+h/3,c1y=Math.max(minY,Math.min(maxY,points[i][1]+a*h/3)),c2x=points[i+1][0]-h/3,c2y=Math.max(minY,Math.min(maxY,points[i+1][1]-b*h/3));d+=` C ${c1x} ${c1y}, ${c2x} ${c2y}, ${points[i+1][0]} ${Math.max(minY,Math.min(maxY,points[i+1][1]))}`}return d}
function niceChartScale(maxValue,targetTicks=6){let raw=Math.max(1,Number(maxValue)||0),rough=raw/Math.max(1,targetTicks-1),power=Math.pow(10,Math.floor(Math.log10(rough))),fraction=rough/power,step=fraction<=1?1:fraction<=2?2:fraction<=5?5:10;step*=power;let max=Math.max(step,Math.ceil(raw/step)*step);return {min:0,max,step,ticks:Array.from({length:Math.floor(max/step)+1},(_,i)=>i*step)}}
function chartYScale(value){let ratio=Math.max(0,Math.min(1,(Number(value)||0)/Math.max(1,chartYScale.max)));return chartPlotBottom-ratio*(chartPlotBottom-chartPlotTop)}
function completeChartSeries(values,domainStart,domainEnd){let step=Math.max(60000,Number(window.chartBucketMs)||60000),raw=new Map((values||[]).map(item=>[Math.floor(Number(item.bucket)/step)*step,Math.max(0,Number(item.count)||0)])),out=[];for(let bucket=domainStart;bucket<=domainEnd;bucket+=step)out.push({bucket,count:raw.get(bucket)??0});return out}
function chartPathSegments(values,domainStart,domainEnd,w,h,p,max){let ordered=completeChartSeries(values,domainStart,domainEnd),gapLimit=Math.max(15*60000,(domainEnd-domainStart)/120),segments=[],current=[];for(let item of ordered){if(item.count>0){if(current.length&&item.bucket-current[current.length-1].bucket>gapLimit){if(current.length>1)segments.push(current);current=[]}current.push(item)}else if(current.length&&item.bucket-current[current.length-1].bucket>gapLimit){if(current.length>1)segments.push(current);current=[]}}if(current.length>1)segments.push(current);return segments.map(segment=>monotoneChartPath(segment.map(item=>[chartPlotLeft+((item.bucket-domainStart)/Math.max(1,domainEnd-domainStart))*(chartPlotRight-chartPlotLeft),chartYScale(item.count)])))}
function chartEventPoints(values,domainStart,domainEnd){let ordered=completeChartSeries(values,domainStart,domainEnd),points=[],last=-Infinity,gapLimit=Math.max(15*60000,(domainEnd-domainStart)/120);for(let item of ordered){if(item.count<=0)continue;if(item.bucket-last<gapLimit){last=item.bucket;continue}points.push({x:chartPlotLeft+((item.bucket-domainStart)/Math.max(1,domainEnd-domainStart))*(chartPlotRight-chartPlotLeft),y:chartYScale(item.count),count:item.count});last=item.bucket}return points}
function chartAreaPath(points){if(points.length<2)return '';let line=monotoneChartPath(points),last=points[points.length-1],first=points[0];return `${line} L ${last[0]} ${chartPlotBottom} L ${first[0]} ${chartPlotBottom} Z`}
function chartAreaSegments(values,domainStart,domainEnd){let ordered=completeChartSeries(values,domainStart,domainEnd),gapLimit=Math.max(15*60000,(domainEnd-domainStart)/120),segments=[],current=[];for(let item of ordered){if(item.count>0){if(current.length&&item.bucket-current[current.length-1].bucket>gapLimit){if(current.length>1)segments.push(current);current=[]}current.push(item)}else if(current.length&&item.bucket-current[current.length-1].bucket>gapLimit){if(current.length>1)segments.push(current);current=[]}}if(current.length>1)segments.push(current);return segments.map(segment=>chartAreaPath(segment.map(item=>[chartPlotLeft+((item.bucket-domainStart)/Math.max(1,domainEnd-domainStart))*(chartPlotRight-chartPlotLeft),chartYScale(item.count)])))}
function clientXToSvgX(clientX,svg=$('statsChart')){let rect=svg.getBoundingClientRect();return (clientX-rect.left)*(chartSvgWidth/Math.max(1,rect.width))}
function screenXToPlotX(clientX){let svgX=clientXToSvgX(clientX);return Math.max(chartPlotLeft,Math.min(chartPlotRight,svgX))}
function plotXToTimestamp(plotX){let ratio=(plotX-chartPlotLeft)/Math.max(1,chartPlotRight-chartPlotLeft);return chartDomainStart+ratio*(chartDomainEnd-chartDomainStart)}
function renderLegacyChart(){let svg=$('statsChart');if(!svg)return;let ids=[...chartSelected],metricKey=$('chartMetric')?.value||'uploads',rangeStart=new Date($('rangeStart').value).getTime(),rangeEnd=new Date($('rangeEnd').value).getTime(),rangeStartBucket=Math.floor(rangeStart/60000)*60000,rangeEndBucket=Math.floor(rangeEnd/60000)*60000,w=1000,h=360,p=42,domainStart=Number.isFinite(rangeStartBucket)?rangeStartBucket:Date.now()-86400000,domainEnd=Number.isFinite(rangeEndBucket)&&rangeEndBucket>domainStart?rangeEndBucket:domainStart+86400000;chartDomainStart=domainStart;chartDomainEnd=domainEnd;chartSvgWidth=w;let seriesById=new Map(ids.map(id=>[id,completeChartSeries(statsData[metricKey]?.[id]||[],domainStart,domainEnd)])),all=[...seriesById.values()].flat(),rawMax=0;all.forEach(item=>{if(Number(item.count)>rawMax)rawMax=Number(item.count)});let yScale=niceChartScale(rawMax,Math.max(5,Math.min(8,Math.floor((chartPlotBottom-chartPlotTop)/42))));chartYScale.max=yScale.max;let colors=['#4f86f7','#43b98b','#e7a84b','#d96b83','#63b7d8','#9b82d2'],out=`<rect width="1000" height="360" fill="transparent"/>`;yScale.ticks.forEach(value=>{let y=chartYScale(value);let label=Number.isInteger(value)?String(value):String(Number(value.toFixed(2)));out+=`<line class="chart-y-grid" x1="${chartPlotLeft}" y1="${y}" x2="${chartPlotRight}" y2="${y}" stroke="var(--line)" stroke-width="1" opacity="${value===0?'0.5':'0.24'}"/><line class="chart-y-tick" x1="${chartPlotLeft-5}" y1="${y}" x2="${chartPlotLeft}" y2="${y}" stroke="var(--muted)" opacity="0.45"/><text x="${chartPlotLeft-10}" y="${y+4}" text-anchor="end" fill="var(--muted)" opacity="0.82" font-size="11">${esc(label)}</text>`});out+=`<line x1="${chartPlotLeft}" y1="${chartPlotTop}" x2="${chartPlotLeft}" y2="${chartPlotBottom}" stroke="var(--line)" opacity="0.5"/><line x1="${chartPlotLeft}" y1="${chartPlotBottom}" x2="${chartPlotRight}" y2="${chartPlotBottom}" stroke="var(--line)" opacity="0.5"/><line id="chartCrosshair" x1="${chartPlotLeft}" y1="${chartPlotTop}" x2="${chartPlotLeft}" y2="${chartPlotBottom}" stroke="var(--muted)" stroke-width="1" stroke-dasharray="3 5" opacity="0"/><rect class="chart-hover-layer" x="${chartPlotLeft}" y="${chartPlotTop}" width="${chartPlotRight-chartPlotLeft}" height="${chartPlotBottom-chartPlotTop}" fill="transparent"/>`;let legend=ids.map((id,idx)=>`<span class="chart-legend-item"><i style="background:${colors[idx%colors.length]}"></i>${esc(devices.find(x=>x.device_id===id)?.name||id)}</span>`).join('');$('chartLegend').innerHTML=legend||'<span class="muted">暂无已选择设备</span>';let span=domainEnd-domainStart,targetTicks=Math.max(4,Math.min(12,Math.floor((svg.getBoundingClientRect().width||800)/110))),rawStep=span/targetTicks,steps=[60000,300000,600000,900000,1800000,3600000,10800000,21600000,43200000,86400000,172800000,604800000,2592000000],tickStep=steps.find(step=>step>=rawStep)||steps[steps.length-1];for(let tick=Math.ceil(domainStart/tickStep)*tickStep;tick<=domainEnd;tick+=tickStep){let x=chartPlotLeft+((tick-domainStart)/Math.max(1,domainEnd-domainStart))*(chartPlotRight-chartPlotLeft),label=new Date(tick).toLocaleString([],tickStep<3600000?{hour:'2-digit',minute:'2-digit'}:tickStep<86400000?{month:'2-digit',day:'2-digit',hour:'2-digit'}:{month:'2-digit',day:'2-digit'});out+=`<line x1="${x}" y1="${chartPlotBottom}" x2="${x}" y2="${chartPlotBottom+6}" stroke="var(--line)"/><text x="${x}" y="${h-12}" text-anchor="middle" fill="var(--muted)" font-size="11">${esc(label)}</text>`}ids.forEach((id,idx)=>{let color=colors[idx%colors.length],areaSegments=chartAreaSegments(seriesById.get(id),domainStart,domainEnd),segments=chartPathSegments(seriesById.get(id),domainStart,domainEnd,w,h,p,yScale.max),events=chartEventPoints(seriesById.get(id),domainStart,domainEnd);areaSegments.forEach(path=>{out+=`<path fill="${color}" opacity="0.06" d="${path}"/>`});segments.forEach(path=>{out+=`<path fill="none" stroke="${color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" d="${path}"/>`});events.forEach(point=>{out+=`<circle cx="${point.x}" cy="${point.y}" r="3.5" fill="var(--surface2)" stroke="${color}" stroke-width="2" opacity="0.95"/>`})});if(!ids.length)out+='<text x="500" y="180" text-anchor="middle" fill="var(--muted)" font-size="16">请勾选设备并点击应用</text>';svg.innerHTML=out;svg.onmousemove=updateChartHover;svg.onmouseleave=hideChartTooltip;svg.onmouseenter=updateChartHover;hideChartTooltip()}
function hideChartTooltip(){$('chartTooltip').classList.remove('show');let cross=$('chartCrosshair');if(cross)cross.setAttribute('opacity','0')}function moveChartTooltip(event){let tip=$('chartTooltip'),margin=12,w=tip.offsetWidth,h=tip.offsetHeight,left=event.clientX+14,top=event.clientY+14;if(left+w>window.innerWidth-margin)left=event.clientX-w-14;if(top+h>window.innerHeight-margin)top=event.clientY-h-14;tip.style.left=`${Math.max(margin,left)}px`;tip.style.top=`${Math.max(margin,top)}px`}function formatChartHoverTime(time){let days=Number(window.statsRangeDays||1);return new Date(time).toLocaleString([],days<=1?{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}:days<=7?{month:'2-digit',day:'2-digit',hour:'2-digit'}:{month:'2-digit',day:'2-digit',hour:'2-digit'})}function findNearestBucket(values,time){let ordered=[...values].sort((a,b)=>a.bucket-b.bucket);if(!ordered.length)return {bucket:Math.floor(time/60000)*60000,count:0};return ordered.reduce((nearest,item)=>Math.abs(item.bucket-time)<Math.abs(nearest.bucket-time)?item:nearest,ordered[0])}function updateChartHover(event){let svg=$('statsChart'),start=chartDomainStart,end=chartDomainEnd;if(!Number.isFinite(start)||!Number.isFinite(end)||end<=start)return hideChartTooltip();let plotX=screenXToPlotX(event.clientX),time=plotXToTimestamp(plotX),ratio=(plotX-chartPlotLeft)/Math.max(1,chartPlotRight-chartPlotLeft),cross=$('chartCrosshair');cross.setAttribute('x1',plotX);cross.setAttribute('x2',plotX);cross.setAttribute('opacity','0.7');let metricKey=$('chartMetric')?.value||'uploads',colors=['#0071e3','#30d158','#ff9f0a','#ff375f','#64d2ff','#bf5af2'],rows=[...chartSelected].map((id,idx)=>{let values=completeChartSeries(statsData[metricKey]?.[id]||[],start,end),name=devices.find(d=>d.device_id===id)?.name||id,item=findNearestBucket(values,Math.round(time/60000)*60000);return `<div><i style="background:${colors[idx%colors.length]}"></i>${esc(name)}：<b>${item.count}</b></div>`}).join('');$('chartTooltip').innerHTML=`<b>${formatChartHoverTime(Math.round(time/60000)*60000)}</b>${rows}`;$('chartTooltip').classList.add('show');moveChartTooltip(event)}
function renderChartLegend(ids){let node=$('chartLegend');if(!node)return;let palette=['#4f86f7','#43b98b','#e7a84b','#d96b83','#63b7d8','#9b82d2'];node.innerHTML=ids.length?ids.map((id,index)=>`<span class="chart-legend-item"><i style="color:${palette[index%palette.length]};background:${palette[index%palette.length]}"></i>${esc(devices.find(x=>x.device_id===id)?.name||id)}</span>`).join(''):'<span class="muted">暂无已选择设备</span>'}
function renderChart(){if(typeof echarts==='undefined')return;let node=$('statsChart');if(!node)return;let chart=window.statsEcharts||(window.statsEcharts=echarts.init(node)),ids=[...chartSelected],metricKey=$('chartMetric')?.value||'uploads',start=new Date($('rangeStart').value).getTime(),end=new Date($('rangeEnd').value).getTime(),chartStep=Math.max(60000,Number(window.chartBucketMs)||60000),domainStart=Math.floor(start/chartStep)*chartStep,domainEnd=Math.floor(end/chartStep)*chartStep;renderChartLegend(ids);let palette=['#4f86f7','#43b98b','#e7a84b','#d96b83','#63b7d8','#9b82d2'],css=getComputedStyle(document.documentElement),textColor=css.getPropertyValue('--muted').trim()||'#6e6e73',lineColor=css.getPropertyValue('--line').trim()||'rgba(0,0,0,.09)',surface=css.getPropertyValue('--surface2').trim()||'#fff',series=ids.map((id,index)=>({name:devices.find(x=>x.device_id===id)?.name||id,type:'line',step:'end',showSymbol:true,symbol:'circle',symbolSize:4,hoverAnimation:true,itemStyle:{color:palette[index%palette.length]},lineStyle:{width:2,color:palette[index%palette.length]},areaStyle:{color:palette[index%palette.length],opacity:0.06},emphasis:{focus:'series',symbolSize:7},data:completeChartSeries(statsData[metricKey]?.[id]||[],domainStart,domainEnd).map(item=>[item.bucket,item.count])}));chart.setOption({animationDuration:420,animationEasing:'cubicOut',color:palette,grid:{left:58,right:24,top:24,bottom:42,containLabel:true},legend:{show:ids.length>0,top:0,left:0,itemWidth:9,itemHeight:9,itemGap:18,textStyle:{color:textColor,fontSize:12}},tooltip:{trigger:'axis',axisPointer:{type:'line',lineStyle:{color:textColor,width:1,opacity:0.5}},backgroundColor:surface,borderColor:lineColor,borderWidth:1,borderRadius:10,padding:[10,12],textStyle:{color:css.getPropertyValue('--text').trim()||'#1d1d1f',fontSize:12},formatter:params=>{let time=params?.[0]?.value?.[0];let title=Number.isFinite(Number(time))?new Date(Number(time)).toLocaleString([],{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'';return `<div style="font-weight:650;margin-bottom:6px">${esc(title)}</div>`+params.map(item=>`<div style="display:flex;justify-content:space-between;gap:24px;align-items:center"><span>${item.marker}${esc(item.seriesName)}</span><b>${esc(item.value?.[1]??0)}</b></div>`).join('')}},xAxis:{type:'time',boundaryGap:false,axisLine:{lineStyle:{color:lineColor,opacity:0.55}},axisTick:{show:false},axisLabel:{color:textColor,fontSize:11,hideOverlap:true},splitLine:{show:false},min:domainStart,max:domainEnd},yAxis:{type:'value',min:0,scale:false,splitNumber:5,axisLine:{show:false},axisTick:{show:false},axisLabel:{color:textColor,fontSize:11},splitLine:{show:true,lineStyle:{color:lineColor,opacity:0.28,type:'dashed'}}},series:series.length?series:[{name:'暂无数据',type:'line',data:[[domainStart,0],[domainEnd,0]],showSymbol:false,lineStyle:{opacity:0},itemStyle:{opacity:0}}]},true);chart.setOption({graphic:ids.length?[]:{type:'text',left:'center',top:'middle',style:{text:'请勾选设备并点击应用',fill:textColor,fontSize:16}}});requestAnimationFrame(()=>chart.resize())}
function initEchartsResize(){let node=$('statsChart'),view=$('view-data');if(!node||typeof echarts==='undefined')return;let resize=()=>requestAnimationFrame(()=>window.statsEcharts?.resize());['rangeStart','rangeEnd'].forEach(id=>$(id)?.addEventListener('input',()=>{window.statsPresetDays=null}));window.addEventListener('resize',resize,{passive:true});if(window.ResizeObserver){let observer=new ResizeObserver(resize);observer.observe(node);if(node.parentElement)observer.observe(node.parentElement);if(view)observer.observe(view)}}
function formatBytes(n){n=Number(n||0);return n<1024?n+' B':n<1048576?(n/1024).toFixed(1)+' KB':(n/1048576).toFixed(2)+' MB'}
function summaryFor(id){let summary=window.dashboardSummary?.[id]||{};return {upload_count:Number(summary.upload_count||0),total_bytes:Number(summary.total_bytes||0),last_data_at:summary.last_data_at||null}}
function loadData(){return json('/api/latest-data').then(d=>{let role=$('dataRoleFilter')?.value||'all',grouped={};d.data.filter(x=>{let dev=devices.find(y=>y.device_id===x.device_id);return role==='all'||dev?.role===role}).forEach(x=>(grouped[x.device_id]??=[]).push(x));$('dataPanel').innerHTML=Object.keys(grouped).length?Object.entries(grouped).map(([id,items])=>{let s=summaryFor(id);return `<article class="card data-device" onclick='openDataDialog(${JSON.stringify(id)},${JSON.stringify(items)})'><h3>${esc(devices.find(x=>x.device_id===id)?.name||id)}</h3><div class="muted device-meta">${esc(id)} · ${devices.find(x=>x.device_id===id)?.role==='client'?'客户端':'采集端'} · ${items.length} 类最新数据</div><div class="muted">上传量：${s.upload_count} · 总数据量：${formatBytes(s.total_bytes)} · 上次更新时间：${s.last_data_at?new Date(s.last_data_at).toLocaleString():'暂无'}</div><div class="device-actions"><button type="button" onclick='event.stopPropagation();openDataDialog(${JSON.stringify(id)},${JSON.stringify(items)})'>查看数据</button></div></article>`}).join(''):'<div class="card empty">暂无符合筛选条件的实时数据</div>'})}
function structuredValue(value){if(value===null||value===undefined)return '暂无';if(typeof value==='boolean')return value?'是':'否';if(Array.isArray(value))return value.length?value.map(structuredValue).join(', '):'[]';if(typeof value==='object')return Object.entries(value).map(([key,item])=>`<div class="data-field"><span class="data-field-label">${esc(key)}</span><span class="data-field-value">${structuredValue(item)}</span></div>`).join('');return esc(value)}
function dataField(label,value,unit=''){return `<div class="data-field"><span class="data-field-label">${esc(label)}</span><span class="data-field-value">${structuredValue(value)}${unit?` <small>${esc(unit)}</small>`:''}</span></div>`}
function dataSection(title,fields){return `<section class="data-section"><h4>${esc(title)}</h4><div class="data-fields">${fields.filter(Boolean).join('')}</div></section>`}
function dataRaw(title,value,open=false){let text;try{text=JSON.stringify(value,null,2)}catch(_){text=String(value)}return `<details class="data-raw" ${open?'open':''}><summary>${esc(title)}</summary><pre>${esc(text)}</pre></details>`}
function dataRows(title,rows,fields){let columns=[['__index','序号'],...fields],extensionRows=rows.map((row,index)=>{let extra=Object.fromEntries(Object.entries(row||{}).filter(([key])=>!fields.some(([field])=>field===key)));return Object.keys(extra).length?{index:index+1,fields:extra}:null}).filter(Boolean);let content=rows.length?`<div class="data-table-scroll"><table class="data-table"><thead><tr>${columns.map(([,label])=>`<th>${esc(label)}</th>`).join('')}</tr></thead><tbody>${rows.slice(0,50).map((row,index)=>`<tr><td>${index+1}</td>${fields.map(([key,,unit])=>`<td>${structuredValue(row?.[key])}${unit?` <small>${esc(unit)}</small>`:''}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:'<div class="empty">无记录</div>';return dataSection(title,[content,extensionRows.length?dataRaw('记录扩展字段 JSON',extensionRows):''])}
function renderWifiData(data){return dataSection('连接状态',[dataField('已连接',data.is_connected),data.is_connected?dataField('网关',data.gateway):'',data.is_connected?dataField('IP 地址',data.ip_address):'',data.is_connected?dataField('DNS 服务器',data.dns_servers):'',dataField('扫描开始',data.scan_started_at),dataField('扫描结束',data.scan_finished_at),dataField('接口',data.interface)])+dataRows('Wi-Fi 网络',data.networks||[],[['ssid','SSID'],['bssid','BSSID'],['band','频段'],['channel','信道'],['frequency_mhz','频率','MHz'],['signal_dbm','信号','dBm'],['rssi','RSSI','dBm'],['security','安全方式'],['hidden','隐藏'],['timestamp','采集时间']])+dataRaw('Wi-Fi 数据原始 JSON',data)}
function renderBluetoothData(data){return dataSection('扫描信息',[dataField('扫描开始',data.scan_started_at),dataField('扫描结束',data.scan_finished_at),dataField('技术',data.technology),dataField('蓝牙已开启',data.is_enabled)])+dataRows('Bluetooth 设备',data.devices||[],[['address','地址'],['address_type','地址类型'],['name','名称'],['is_connected','已连接'],['is_paired','已配对'],['rssi','RSSI','dBm'],['tx_power','TX Power','dBm'],['manufacturer_id','厂商 ID'],['manufacturer_data','厂商数据 · Base64'],['service_uuids','服务 UUID'],['service_data','服务数据 · UUID/Base64'],['raw','RAW · Base64'],['rawHex','RAW HEX'],['rawLength','RAW 长度','bytes'],['timestamp','采集时间']])}
function renderCellData(data){let observation=rows=>dataRows('基站观测',rows,[['radio','无线制式'],['technology','技术'],['mcc','MCC'],['mnc','MNC'],['lac','LAC'],['tac','TAC'],['cid','Cell ID'],['pci','PCI'],['arfcn','ARFCN'],['rssi','RSSI','dBm'],['signal_dbm','信号','dBm'],['rsrp','RSRP','dBm'],['rsrq','RSRQ','dB'],['asu','ASU']]);return dataSection('蜂窝网络',[dataField('观测时间',data.observed_at),dataField('网络类型',data.network_type),dataField('SIM 卡槽',data.sim_slot),dataField('已连接',data.is_connected),dataField('已注册',data.registered)])+observation(data.serving?[data.serving]:[])+observation(data.neighbors||[])}
function renderGpsData(data){return dataSection('定位结果',[dataField('定位时间',data.fix_at),dataField('Provider',data.provider),dataField('纬度',data.latitude,'degree'),dataField('经度',data.longitude,'degree'),dataField('海拔',data.altitude_m,'m'),dataField('精度',data.accuracy_m,'m'),dataField('速度',data.speed_mps,'m/s'),dataField('方向',data.bearing_deg,'degree'),dataField('卫星数',data.satellites),dataField('定位质量',data.fix_quality),dataField('模拟位置',data.mocked)])+(data.points?.length?dataRows('轨迹点',data.points,[['timestamp','时间'],['latitude','纬度','degree'],['longitude','经度','degree'],['altitude_m','海拔','m'],['accuracy_m','精度','m']]):'')}
function renderGnssData(data){return dataSection('GNSS 汇总',[dataField('观测时间',data.fix_at),dataField('星座',data.constellation)])+dataRows('卫星观测',data.satellites||[],[['type','星座类型'],['svid','SVID'],['azimuth_deg','方位角','degree'],['elevation_deg','高度角','degree'],['frequency_mhz','频率','MHz'],['snr_db','信噪比','dB'],['almanac','历书'],['ephemeris','星历'],['used','参与解算']])}
function renderSensorData(data){let samples=[...(data.samples||[]),...(data.readings||[])];return dataSection('传感器信息',[dataField('传感器类型',data.sensor_type||data.sensor),dataField('单位',data.unit),dataField('采样率',data.sampling_hz,'Hz'),dataField('时间',data.timestamp),dataField('值',data.value),dataField('数值数组',data.values)])+(samples.length?dataRows('采样记录',samples,[['timestamp','时间'],['value','值'],['x','X'],['y','Y'],['z','Z']]):'')}
function renderEnvironmentData(data){let readings=data.readings||{};return dataSection('环境读数',Object.entries(readings).map(([key,reading])=>dataField(key,reading?.value,reading?.unit)))+dataSection('扩展环境字段',Object.entries(data).filter(([key])=>key!=='timestamp'&&key!=='readings').map(([key,value])=>dataField(key,value)))+dataRaw('环境数据原始 JSON',data)}
function renderOtherData(data){return dataSection('扩展数据',[dataField('数据类型',data.type),dataField('格式',data.format),dataRaw('原始 JSON',data,true)])}
function renderStructuredData(x){let type=x.data_type_normalized||x.data_type||'other',labels={wifi:'Wi-Fi',bluetooth:'Bluetooth',cell:'Cell',gps:'GPS',gnss:'GNSS',sensor:'Sensor',environment:'Environment',other:'Other'},renderers={wifi:renderWifiData,bluetooth:renderBluetoothData,cell:renderCellData,gps:renderGpsData,gnss:renderGnssData,sensor:renderSensorData,environment:renderEnvironmentData,other:renderOtherData},data=x.data&&typeof x.data==='object'?x.data:{},known=new Set(['scan_started_at','scan_finished_at','interface','is_connected','is_enabled','is_paired','gateway','dns_servers','ip_address','networks','technology','devices','observed_at','network_type','sim_slot','registered','serving','neighbors','fix_at','provider','latitude','longitude','altitude_m','accuracy_m','speed_mps','bearing_deg','satellites','fix_quality','mocked','points','constellation','sensor_type','sensor','unit','sampling_hz','timestamp','value','values','samples','readings']),extension=Object.entries(data).filter(([key])=>!known.has(key));return `<details class="data-item data-type-card" open><summary class="data-type-summary"><strong>${esc(labels[type]||'Other')}</strong><span class="pill">${esc(type)}</span><small>原始类型 ${esc(x.data_type)} · Sequence ${esc(x.sequence)} · ${new Date(x.timestamp).toLocaleString()}</small></summary><div class="data-type-content">${renderers[type](data)}${extension.length?dataSection('扩展字段',extension.map(([key,value])=>dataField(key,value))):''}${extension.length?dataRaw('扩展字段原始 JSON',Object.fromEntries(extension)):''}</div></details>`}
function renderData(x){return renderStructuredData(x)} function openDeviceForm(kind='',d={}){$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog"><div class="data-dialog-head"><div><h2>${d.device_id?'编辑设备':'设备信息'}</h2><div class="muted">${d.device_id?'修改已连接或已登记设备的信息':'设备记录由对应 Token 首次连接时自动创建'}</div></div><button onclick="closeModal()">关闭</button></div><div class="form-grid"><input id="fId" placeholder="Device ID" value="${esc(d.device_id||'')}" ${d.device_id?'readonly':''}><input id="fName" placeholder="设备名称" value="${esc(d.name||'')}"><input id="fType" data-role="${kind}" placeholder="设备类型" value="${esc(d.device_type||(kind==='client'?'android':'collector'))}"><input id="fCaps" placeholder="能力，逗号分隔" value="${esc((d.capabilities||[]).join(','))}"></div><div class="device-actions"><button class="primary" onclick="saveDevice('${esc(d.device_id||'')}')">保存</button><button onclick="closeModal()">取消</button></div></section></div>`} function openTokenCreate(kind){let isDevice=kind==='device';$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog"><div class="data-dialog-head"><div><h2>${isDevice?'创建采集端 Token':'创建客户端 Token'}</h2><div class="muted">${isDevice?'为 ESP32、Linux 等采集设备生成凭证':'为 Android 等客户端生成订阅凭证'}</div></div><button onclick="closeModal()">关闭</button></div><div class="form-grid">${isDevice?'<input id="tokenDeviceId" placeholder="Device ID，例如 esp32-001">':''}<input id="tokenLabel" placeholder="名称" value="${isDevice?'采集设备':'客户端'}"></div><div class="device-actions"><button id="tokenCreateSubmit" class="primary" onclick="submitTokenCreate('${kind}')">创建 Token</button><button onclick="closeModal()">取消</button></div></section></div>`}function closeModal(){$('modal').innerHTML='' }
let tokenCreateInFlight=false;async function submitTokenCreate(kind){if(tokenCreateInFlight)return;let button=$('tokenCreateSubmit'),body={kind,label:$('tokenLabel').value.trim()||kind};if(kind==='device'){body.device_id=$('tokenDeviceId').value.trim();if(!body.device_id){closeModal();showDialog('无法创建 Token','请输入 Device ID。');return}}tokenCreateInFlight=true;if(button){button.disabled=true;button.textContent='创建中...'}try{let d=await json('/api/tokens',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});closeModal();showDialog('Token 已创建',d.token,[{label:'复制并关闭',primary:true,onClick:async()=>{try{await navigator.clipboard.writeText(d.token);notify('Token 已复制')}catch(e){}closeAppDialog()}}]);await loadTokens();load()}catch(e){tokenCreateInFlight=false;showDialog('创建失败',e.message||'Token 创建失败')}finally{if(!$('modal').innerHTML)tokenCreateInFlight=false}}
 function editDevice(d){openDeviceForm('',d)}
async function saveDevice(oldId){let id=$('fId').value.trim();let kind=$('fType').value.trim();let body={name:$('fName').value.trim(),device_type:kind,capabilities:$('fCaps').value.split(',').map(x=>x.trim()).filter(Boolean)};try{let endpoint=oldId?'/api/devices/'+encodeURIComponent(oldId):($('fType').dataset.role==='client'?'/api/clients':'/api/devices');if(!oldId)body.device_id=id;await json(endpoint,{method:oldId?'PUT':'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});$('modal').innerHTML='';notify('设备已保存');load()}catch(e){showDialog('保存失败',e.message||'设备保存失败')}}
async function deleteDevice(id){showDialog('删除设备','删除设备及其缓存和绑定 Token？',[{label:'取消',onClick:()=>closeAppDialog()},{label:'删除',primary:true,onClick:async()=>{await fetch('/api/devices/'+encodeURIComponent(id),{method:'DELETE'});closeAppDialog();notify('设备已删除');load()}}])}
async function createConsumerToken(){openTokenCreate('consumer')}async function createDeviceToken(){openTokenCreate('device')}
async function toggleToken(id,e){try{await json('/api/tokens/'+id+'/enabled',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({enabled:e})});await loadTokens();notify(e?'Token 已启用':'Token 已禁用')}catch(error){showDialog('操作失败',error.message||'Token 状态更新失败')}}
async function deleteToken(id){showDialog('删除 Token','确认删除该 Token？',[{label:'取消',onClick:()=>closeAppDialog()},{label:'删除',primary:true,onClick:async()=>{try{await json('/api/tokens/'+id,{method:'DELETE'});closeAppDialog();await loadTokens();notify('Token 已删除')}catch(e){showDialog('删除失败',e.message||'Token 删除失败')}}}])}
function openDataDialog(id,items){let deviceName=devices.find(x=>x.device_id===id)?.name||id;$('dataDialog').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeDataDialog()"><section class="data-dialog"><div class="data-dialog-head"><div><h2>${esc(deviceName)}</h2><div class="muted">${esc(id)} · ${items.length} 类最新数据</div></div><button onclick="closeDataDialog()">关闭</button></div><div class="data-items">${items.map(renderData).join('')}</div></section></div>`}
function closeDataDialog(){$('dataDialog').innerHTML=''}
async function logout(){showDialog('退出登录','确定要退出当前管理会话吗？',[{label:'取消',onClick:()=>closeAppDialog()},{label:'退出',primary:true,onClick:async()=>{await fetch('/admin/logout',{method:'POST'});location.reload()}}])}load();setInterval(load,3000);

/* Management controls: server-side search/pagination and batch actions. */
const mgmt={collectors:{page:1,q:''},clients:{page:1,q:''},tokens:{page:1,q:''}};
function mgmtToolbar(view,title,kind){const key=kind==='tokens'?'tokens':kind;let action='';if(kind==='tokens'){action='<select id="mgmt-tokens-selection" onchange="mgmtTokenSelection(this.value)"><option value="">选择操作</option><option value="all">全选</option><option value="invert">反选</option><option value="none">全不选</option></select><select id="mgmt-tokens-action" onchange="mgmtTokenAction(this.value)"><option value="">批量操作</option><option value="enable">启用</option><option value="disable">禁用</option><option value="delete">删除</option><option value="authorize">授权全部采集设备</option></select>'}return `<div class="mgmt-toolbar" id="mgmt-${key}-toolbar"><span class="mgmt-search-field"><input id="mgmt-${key}-q" placeholder="搜索设备 ID、名称、备注或 Token" value="${esc(mgmt[key].q)}"><button type="button" class="mgmt-search-clear" aria-label="清空搜索" title="清空搜索" onclick="mgmtClearSearch('${key}')">×</button></span><button onclick="mgmtSearch('${key}')">搜索</button>${kind==='tokens'?'':`<button onclick="mgmtBatchAdd('${kind}')">批量添加</button>`}${action}</div>`}
function mgmtSearch(key){mgmt[key].q=$('mgmt-'+key+'-q').value.trim();mgmt[key].page=1;mgmtLoad(key)}
function mgmtClearSearch(key){let input=$('mgmt-'+key+'-q');if(!input)return;input.value='';mgmt[key].q='';mgmt[key].page=1;mgmtLoad(key)}
function mgmtUrl(key){let p=mgmt[key];let endpoint=key==='tokens'?'/api/tokens':key==='collectors'?'/api/collectors':'/api/clients';let suffix=key==='tokens'&&window.tokenFilter&&window.tokenFilter!=='all'?`&kind=${encodeURIComponent(window.tokenFilter)}`:'';return endpoint+`?q=${encodeURIComponent(p.q)}&page=${p.page}&page_size=15${suffix}`}
function mgmtPageBar(key,page){return `<div class="mgmt-pagebar" id="mgmt-${key}-pagebar"><button onclick="mgmtMove('${key}',-1)" ${page.page<=1?'disabled':''}>上一页</button><span class="muted">第 ${page.page} / ${Math.max(1,Math.ceil(page.total/page.page_size))} 页，共 ${page.total} 条</span><button onclick="mgmtMove('${key}',1)" ${page.page*page.page_size>=page.total?'disabled':''}>下一页</button></div>`}
function renderManagementTokens(tokens){let sorted=[...tokens].sort((a,b)=>Number(b.online)-Number(a.online)||(Number(b.last_used_at||0)-Number(a.last_used_at||0))||Number(b.id)-Number(a.id));$('tokens').innerHTML=sorted.length?sorted.map(t=>{let dev=devices.find(x=>x.device_id===t.device_id),kind=t.kind==='device'?'采集端':'客户端',online=dev?.online===true,count=t.kind==='consumer'?(t.access_count??0):(dev?.data_count??0);return `<article class="card token-card" data-token-id="${t.id}" data-access="${esc(JSON.stringify(t.access||{}))}"><input class="mgmt-check-tokens token-select" type="checkbox" value="${t.id}" aria-label="选择 Token ${esc(t.label||kind)}"><div class="section-title"><h3>${esc(t.label||kind)}</h3><span class="pill">${kind}</span></div><div class="muted">${t.device_id?`设备：${esc(dev?.name||t.device_id)} <button class="copy-id" onclick='copyToken(${JSON.stringify(t.device_id)},this)'>复制 ID</button>`:'订阅客户端 Token'}</div><div class="muted note-line">备注：${esc(t.note||'暂无')} <button class="copy-id" onclick='editTokenNote(${t.id},${JSON.stringify(t.note||'')})'>编辑备注</button></div><div class="token-copy"><p class="token">${esc(t.token_value||'')}</p><button type="button" class="token-copy-button" onclick='copyToken(${JSON.stringify(t.token_value||'')},this)'>复制Token</button></div><div class="token-summary"><span>${t.kind==='consumer'?'访问量':'上传量'} <b>${esc(count)}</b></span><span>创建于 ${new Date(t.created_at).toLocaleString()}</span><span class="${online?'online':'offline'}">${online?'在线':'离线'}</span></div><div class="device-actions"><button onclick="toggleToken(${t.id},${!t.enabled})">${t.enabled?'禁用':'启用'}</button>${t.kind==='consumer'?`<button onclick='openAccessDialog(${t.id})'>授权</button>`:''}<button onclick="deleteToken(${t.id})">删除</button></div></article>`}).join(''):'<div class="card empty">暂无匹配 Token</div>'}
async function mgmtLoad(key){let requestId=(mgmt[key].requestId||0)+1;mgmt[key].requestId=requestId;try{let d=await json(mgmtUrl(key));if(requestId!==mgmt[key].requestId)return;let rows=key==='tokens'?d.tokens:(key==='collectors'?d.collectors:d.clients);let page=d.pagination;let oldBar=$('mgmt-'+key+'-pagebar');if(oldBar)oldBar.remove();if(key==='tokens'){let selected=new Set([...document.querySelectorAll('.mgmt-check-tokens:checked')].map(x=>x.value));$('tokens').innerHTML='';renderManagementTokens(rows);document.querySelectorAll('.mgmt-check-tokens').forEach(x=>{x.checked=selected.has(x.value)});$('tokens').insertAdjacentHTML('afterend',mgmtPageBar(key,page))}else{let target=key==='collectors'?'collectorDevices':'clientDevices';renderDevices(target,rows);$(target).insertAdjacentHTML('afterend',mgmtPageBar(key,page))}}catch(e){if(requestId!==mgmt[key].requestId)return;let target=key==='tokens'?'tokens':key==='collectors'?'collectorDevices':'clientDevices';$(target).innerHTML=`<div class="card empty">管理数据加载失败：${esc(e.message||'请求失败')}</div>`}}
function loadTokens(){return mgmtLoad('tokens')}
function refreshManagementDeviceLists(){if($('mgmt-collectors-toolbar')){mgmtLoad('collectors');mgmtLoad('clients');mgmtLoad('tokens')}}
function mgmtMove(key,delta){mgmt[key].page=Math.max(1,mgmt[key].page+delta);mgmtLoad(key)}
function mgmtTokenSelection(action){let boxes=[...document.querySelectorAll('.mgmt-check-tokens')];if(action==='all')boxes.forEach(x=>x.checked=true);if(action==='none')boxes.forEach(x=>x.checked=false);if(action==='invert')boxes.forEach(x=>x.checked=!x.checked);$('mgmt-tokens-selection').value=''}
function mgmtTokenAction(action){$('mgmt-tokens-action').value='';if(!action)return;let ids=[...document.querySelectorAll('.mgmt-check-tokens:checked')].map(x=>x.value);if(!ids.length)return showDialog('批量操作','请先选择至少一条 Token');let labels={enable:'启用',disable:'禁用',delete:'删除',authorize:'授权全部采集设备'};showDialog('确认批量操作',`确定要对已选择的 ${ids.length} 个 Token 执行“${labels[action]}”吗？`,[{label:'取消',onClick:()=>closeAppDialog()},{label:'确认执行',primary:true,onClick:()=>mgmtBatch(action)}])}
async function mgmtBatch(action){let ids=[...document.querySelectorAll('.mgmt-check-tokens:checked')].map(x=>x.value);try{await json('/api/tokens/batch',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({ids,action,allow_all:action==='authorize'})});closeAppDialog();notify('批量操作已完成');mgmtLoad('tokens')}catch(e){showDialog('批量操作失败',e.message||'操作失败')}}
function mgmtBatchAdd(kind){let isCollector=kind==='collectors'||kind==='device',role=isCollector?'collector':'client',title=isCollector?'批量添加采集设备':kind==='clients'?'批量添加客户端设备':'批量添加 Token';$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog batch-dialog"><div class="data-dialog-head"><div><h2>${title}</h2><div class="muted">通过表单生成设备并预览确认，无需填写 JSON。</div></div><button onclick="closeModal()">关闭</button></div><div class="batch-steps"><span class="active">① 生成设备</span><i>→</i><span>② 预览确认</span><i>→</i><span>③ 导入结果</span></div><div class="batch-form"><div class="batch-field"><label>添加方式</label><div class="batch-mode"><label class="batch-mode-card active"><input type="radio" checked> <b>自动生成</b><small>推荐</small></label><label class="batch-mode-card disabled"><input type="radio" disabled> <b>JSON 导入</b><small>暂不需要手工编辑</small></label></div></div><div class="batch-field"><label for="batchCount">数量</label><input id="batchCount" type="number" min="1" max="500" value="100"></div><div class="batch-field"><label for="batchIdPrefix">ID 前缀</label><input id="batchIdPrefix" value="${isCollector?'collector':'client'}"></div><div class="batch-field"><label for="batchNamePrefix">名称前缀</label><input id="batchNamePrefix" value="${isCollector?'采集端':'客户端'}"></div><div class="batch-field"><label for="batchDeviceType">设备类型</label><select id="batchDeviceType"><option value="generic">generic</option><option value="android">Android</option><option value="linux">Linux</option><option value="esp32">ESP32</option></select></div><div class="batch-field"><label for="batchRole">角色</label><select id="batchRole" disabled><option value="${role}">${role}</option></select></div></div><div class="device-actions batch-actions"><button onclick="closeModal()">取消</button><button class="primary" onclick="generateMgmtBatch('${kind}')">生成并预览 →</button></div></section></div>`}
function generateMgmtBatch(kind){let count=Math.min(500,Math.max(1,Number($('batchCount').value)||0)),idPrefix=$('batchIdPrefix').value.trim(),namePrefix=$('batchNamePrefix').value.trim(),deviceType=$('batchDeviceType').value,role=$('batchRole').value;if(!idPrefix||!namePrefix)return showDialog('无法生成','请填写 ID 前缀和名称前缀。');let items=Array.from({length:count},(_,i)=>({device_id:`${idPrefix}-${String(i+1).padStart(String(count).length,'0')}`,name:`${namePrefix} ${i+1}`,device_type:deviceType,role}));window.pendingMgmtBatch={kind,items};let preview=items.slice(0,8).map((x,i)=>`<tr><td>${i+1}</td><td>${esc(x.device_id)}</td><td>${esc(x.name)}</td><td>${esc(x.device_type)}</td><td>${esc(x.role)}</td></tr>`).join('');$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog batch-dialog"><div class="data-dialog-head"><div><h2>预览确认</h2><div class="muted">即将创建 ${count} 个设备及对应 Token。</div></div><button onclick="closeModal()">关闭</button></div><div class="batch-steps"><span>① 生成设备</span><i>→</i><span class="active">② 预览确认</span><i>→</i><span>③ 导入结果</span></div><div class="batch-summary"><b>共 ${count} 条</b><span>ID 前缀：${esc(idPrefix)}</span><span>名称前缀：${esc(namePrefix)}</span></div><div class="batch-preview"><table><thead><tr><th>#</th><th>设备 ID</th><th>名称</th><th>类型</th><th>角色</th></tr></thead><tbody>${preview}</tbody></table>${count>8?`<div class="muted batch-more">还有 ${count-8} 条记录未展开显示</div>`:''}</div><div class="device-actions batch-actions"><button onclick="mgmtBatchAdd('${kind}')">← 返回修改</button><button class="primary" onclick="submitMgmtBatch('${kind}')">确认导入 ${count} 个设备 →</button></div></section></div>`}
async function submitMgmtBatch(kind){let pending=window.pendingMgmtBatch;if(!pending?.items?.length)return mgmtBatchAdd(kind);try{let d=await json('/api/devices/batch',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({items:pending.items})});let rows=(d.created||[]).slice(0,8).map(x=>`<tr><td>${esc(x.device_id)}</td><td>${esc(x.role)}</td><td><code>${esc(x.token)}</code><button class="copy-id" onclick='copyToken(${JSON.stringify(x.token)},this)'>复制 Token</button></td></tr>`).join('');window.pendingMgmtBatch=null;$('modal').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeModal()"><section class="data-dialog batch-dialog"><div class="data-dialog-head"><div><h2>导入完成</h2><div class="muted">已成功创建 ${d.count} 个设备及 Token。</div></div><button onclick="closeModal()">关闭</button></div><div class="batch-steps"><span>① 生成设备</span><i>→</i><span>② 预览确认</span><i>→</i><span class="active">③ 导入结果</span></div><div class="batch-result-note">Token 只在本次结果中显示，请复制并安全保存。以下显示前 8 条。</div><div class="batch-preview"><table><thead><tr><th>设备 ID</th><th>角色</th><th>Token</th></tr></thead><tbody>${rows}</tbody></table>${d.count>8?`<div class="muted batch-more">其余 ${d.count-8} 个 Token 可通过服务端创建记录继续管理。</div>`:''}</div><div class="device-actions batch-actions"><button class="primary" onclick="closeModal();mgmtLoad('${kind==='tokens'?'tokens':kind}')">完成</button></div></section></div>`;mgmtLoad(kind==='tokens'?'tokens':kind)}catch(e){showDialog('批量创建失败',e.message||'设备创建失败')}}
function installMgmtControls(){if($('mgmt-collectors-toolbar'))return;[['collectors','mgmt-collectors-slot'],['clients','mgmt-clients-slot'],['tokens','mgmt-tokens-slot']].forEach(([kind,slot])=>{let node=$(slot);if(node)node.outerHTML=mgmtToolbar(kind,kind==='collectors'?'': '',kind)});mgmtLoad('collectors');mgmtLoad('clients');mgmtLoad('tokens')}
function initChartResizeObserver(){let node=$('statsChart')?.parentElement;if(!node||!window.ResizeObserver)return;new ResizeObserver(()=>renderChart()).observe(node)}
installMgmtControls();loadSettings();initEchartsResize();
</script></body></html>"""

def create_app(*, database_path: str | Path | None = None, proxy_prefix: str | None = None) -> FastAPI:
    data_path = Path(database_path or os.environ.get("REMOTE_ENV_DB", "./data/remote_env.sqlite3"))
    database = Database(data_path)
    bus = RemoteBus(database)
    admin_sessions: dict[str, float] = {}
    login_failures: dict[str, list[float]] = {}
    login_totp_cooldown: dict[str, float] = {}
    session_lock = threading.RLock()
    def is_admin(request: Request) -> bool:
        session = request.cookies.get("remote_admin_session")
        if not session:
            return False
        with session_lock:
            expires = admin_sessions.get(session)
            if expires is None or expires < time.time():
                admin_sessions.pop(session, None)
                return False
        return True

    def require_admin(request: Request) -> None:
        if not is_admin(request):
            raise HTTPException(status_code=401, detail="administrator login required")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.database = database
        app.state.bus = bus
        yield
        database.close()

    app = FastAPI(title="Remote Environment Server", version="0.1.0", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    configured_prefix = proxy_prefix if proxy_prefix is not None else os.environ.get("REMOTE_ENV_PREFIX", "")
    app.add_middleware(PrefixPathMiddleware, prefix=configured_prefix)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:; frame-ancestors 'none'"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        if not database.has_admin_password():
            return HTMLResponse(_render_document(ADMIN_SETUP_HTML, request))
        if not is_admin(request):
            return HTMLResponse(_render_document(ADMIN_LOGIN_HTML, request))
        return HTMLResponse(_render_document(DASHBOARD_HTML, request))

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "stats": database.stats()}

    @app.get("/admin/status")
    async def admin_status() -> dict[str, bool]:
        return {"configured": database.has_admin_password()}

    @app.post("/admin/setup")
    async def admin_setup(request: AdminSetupRequest) -> JSONResponse:
        if database.has_admin_password():
            raise HTTPException(status_code=409, detail="administrator password already configured")
        if request.password != request.password_confirm:
            raise HTTPException(status_code=422, detail="passwords do not match")
        database.set_admin_password(request.password)
        return JSONResponse({"ok": True})

    @app.post("/admin/login")
    async def admin_login(request: AdminLoginRequest, raw_request: Request) -> JSONResponse:
        if not database.has_admin_password():
            raise HTTPException(status_code=409, detail="administrator setup required")
        client_key = raw_request.client.host if raw_request.client else "unknown"
        with session_lock:
            attempts = [stamp for stamp in login_failures.get(client_key, []) if time.time() - stamp < 300]
            if len(attempts) >= 5:
                raise HTTPException(status_code=429, detail="too many login attempts")
        if not database.verify_admin_password(request.password):
            with session_lock:
                login_failures.setdefault(client_key, []).append(time.time())
            raise HTTPException(status_code=401, detail="invalid administrator password")
        totp_enabled = database.get_server_config(ADMIN_TOTP_ENABLED_KEY, "0") == "1"
        if totp_enabled and not request.totp_code:
            return JSONResponse({"ok": False, "requires_totp": True}, status_code=428)
        if totp_enabled:
            with session_lock:
                cooldown_until = login_totp_cooldown.get(client_key, 0.0)
            if cooldown_until > time.time():
                raise HTTPException(status_code=429, detail=f"TOTP retry available in {max(1, int(cooldown_until - time.time()) + 1)} seconds")
            if not _verify_totp(
                database.get_server_config(ADMIN_TOTP_SECRET_KEY, "") or "",
                request.totp_code or "",
                int(database.get_server_config(ADMIN_TOTP_TOLERANCE_KEY, "0") or 0),
            ):
                with session_lock:
                    login_totp_cooldown[client_key] = time.time() + 5
                raise HTTPException(status_code=401, detail="invalid TOTP code; retry after 5 seconds")
        session = secrets.token_urlsafe(32)
        with session_lock:
            admin_sessions[session] = time.time() + 8 * 60 * 60
        response = JSONResponse({"ok": True})
        response.set_cookie("remote_admin_session", session, max_age=8 * 60 * 60, httponly=True, samesite="strict", secure=os.environ.get("REMOTE_ENV_COOKIE_SECURE", "0") == "1", path="/")
        return response

    @app.get("/admin/settings")
    async def admin_settings(request: Request) -> dict[str, Any]:
        require_admin(request)
        return {
            "totp_enabled": database.get_server_config(ADMIN_TOTP_ENABLED_KEY, "0") == "1",
            "totp_tolerance": int(database.get_server_config(ADMIN_TOTP_TOLERANCE_KEY, "0") or 0),
        }

    @app.post("/admin/settings/totp/setup")
    async def admin_totp_setup(request: Request) -> dict[str, str]:
        require_admin(request)
        if database.get_server_config(ADMIN_TOTP_ENABLED_KEY, "0") == "1":
            raise HTTPException(status_code=409, detail="TOTP is already enabled")
        secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
        uri = _totp_uri(secret)
        return {"secret": secret, "uri": uri, "qr": _totp_qr_data_uri(uri)}

    @app.post("/admin/settings/totp/enable")
    async def admin_totp_enable(request: Request, payload: AdminTotpEnableRequest) -> dict[str, Any]:
        require_admin(request)
        tolerance = int(database.get_server_config(ADMIN_TOTP_TOLERANCE_KEY, "0") or 0)
        if not _verify_totp(payload.secret, payload.code, tolerance):
            raise HTTPException(status_code=422, detail="invalid TOTP code")
        database.set_server_config(ADMIN_TOTP_SECRET_KEY, payload.secret)
        database.set_server_config(ADMIN_TOTP_ENABLED_KEY, "1")
        return {"ok": True, "totp_enabled": True}

    @app.post("/admin/settings")
    async def save_admin_settings(request: Request, payload: AdminSettingsRequest) -> dict[str, Any]:
        require_admin(request)
        if payload.totp_enabled and not database.get_server_config(ADMIN_TOTP_SECRET_KEY):
            raise HTTPException(status_code=409, detail="configure TOTP before enabling it")
        database.set_server_config(ADMIN_TOTP_TOLERANCE_KEY, str(payload.totp_tolerance))
        database.set_server_config(ADMIN_TOTP_ENABLED_KEY, "1" if payload.totp_enabled else "0")
        return {"ok": True, "totp_enabled": payload.totp_enabled, "totp_tolerance": payload.totp_tolerance}

    @app.post("/admin/password")
    async def change_admin_password(request: Request, payload: AdminPasswordChangeRequest) -> dict[str, bool]:
        require_admin(request)
        if not database.verify_admin_password(payload.current_password):
            raise HTTPException(status_code=401, detail="invalid current password")
        if payload.new_password != payload.confirm_password:
            raise HTTPException(status_code=422, detail="new passwords do not match")
        if payload.new_password == payload.current_password:
            raise HTTPException(status_code=422, detail="new password must differ from current password")
        database.set_admin_password(payload.new_password)
        return {"ok": True}

    @app.post("/admin/logout")
    async def admin_logout(request: Request) -> JSONResponse:
        session = request.cookies.get("remote_admin_session")
        with session_lock:
            admin_sessions.pop(session, None)
        response = JSONResponse({"ok": True})
        response.delete_cookie("remote_admin_session", path="/")
        return response

    @app.get("/admin/me")
    async def admin_me(request: Request) -> dict[str, bool]:
        return {"authenticated": is_admin(request), "configured": database.has_admin_password()}

    @app.get("/api/dashboard")
    async def dashboard_data(request: Request) -> dict[str, Any]:
        require_admin(request)
        return {"stats": {**database.stats(), **bus.metrics}, "devices": database.list_devices(), "data_summary": database.data_summary()}
    @app.get("/api/devices")
    async def devices(request: Request, q: str = "", role: str | None = None, page: int = 1, page_size: int = 25) -> dict[str, Any]:
        require_admin(request)
        rows, total = database.list_devices_page(query=q, role=role, page=page, page_size=page_size)
        return {"devices": rows, "pagination": {"page": max(1, page), "page_size": min(max(1, page_size), 100), "total": total}}

    @app.post("/api/tokens/batch")
    async def batch_token_action(request: Request, payload: BatchActionRequest) -> dict[str, Any]:
        require_admin(request)
        try:
            ids = [int(value) for value in payload.ids]
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="ids must contain integer token IDs")
        records = []
        for token_id in ids:
            try:
                records.append(database.get_token(token_id))
            except KeyError:
                raise HTTPException(status_code=404, detail="token not found")
        if payload.action == "authorize":
            known = {d["device_id"] for d in database.list_devices() if d["role"] == "collector"}
            unknown = sorted(set(payload.device_ids) - known)
            if unknown or (payload.allow_all and payload.device_ids):
                raise HTTPException(status_code=422, detail="invalid authorization selection")
            if any(record.token_kind != "consumer" for record in records):
                raise HTTPException(status_code=422, detail="authorize requires consumer tokens")
            for token_id in ids:
                database.set_consumer_access(token_id, allow_all=payload.allow_all, device_ids=payload.device_ids)
        else:
            enabled = payload.action == "enable"
            for token_id in ids:
                if payload.action == "delete":
                    database.delete_token(token_id)
                    await bus.invalidate_token(token_id, reason="token deleted")
                else:
                    database.set_token_enabled(token_id, enabled)
                    if not enabled:
                        await bus.invalidate_token(token_id)
        return {"ok": True, "count": len(ids), "action": payload.action}

    @app.get("/api/clients")
    async def clients(request: Request, q: str = "", page: int = 1, page_size: int = 25) -> dict[str, Any]:
        require_admin(request)
        rows, total = database.list_devices_page(query=q, role="client", page=page, page_size=page_size)
        return {"clients": rows, "pagination": {"page": max(1, page), "page_size": min(max(1, page_size), 100), "total": total}}

    @app.get("/api/collectors")
    async def collectors(request: Request, q: str = "", page: int = 1, page_size: int = 25) -> dict[str, Any]:
        require_admin(request)
        rows, total = database.list_devices_page(query=q, role="collector", page=page, page_size=page_size)
        return {"collectors": rows, "pagination": {"page": max(1, page), "page_size": min(max(1, page_size), 100), "total": total}}

    @app.post("/api/devices/batch")
    async def create_devices_batch(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
        require_admin(request)
        items = payload.get("items", [])
        if not isinstance(items, list) or not items or len(items) > 500:
            raise HTTPException(status_code=422, detail="items must contain 1..500 devices")
        normalized_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        existing_ids = {item["device_id"] for item in database.list_devices()}
        existing_ids.update(token.device_id for token in database.list_tokens() if token.device_id)
        for item in items:
            if not isinstance(item, dict) or item.get("role") not in {"collector", "client"}:
                raise HTTPException(status_code=422, detail="invalid batch device")
            device_id = item.get("device_id")
            name = item.get("name", "")
            device_type = item.get("device_type", "")
            capabilities = item.get("capabilities", [])
            if not isinstance(device_id, str) or not 1 <= len(device_id.strip()) <= 128:
                raise HTTPException(status_code=422, detail="device_id must be a 1..128 character string")
            if not isinstance(name, str) or len(name) > 128:
                raise HTTPException(status_code=422, detail="name must be a string of at most 128 characters")
            if not isinstance(device_type, str) or not 1 <= len(device_type.strip()) <= 64:
                raise HTTPException(status_code=422, detail="device_type must be a 1..64 character string")
            if not isinstance(capabilities, list) or len(capabilities) > 64 or not all(isinstance(value, str) for value in capabilities):
                raise HTTPException(status_code=422, detail="capabilities must be a list of at most 64 strings")
            device_id = device_id.strip()
            if device_id in seen_ids:
                raise HTTPException(status_code=409, detail="duplicate device_id in batch")
            if device_id in existing_ids:
                raise HTTPException(status_code=409, detail="device_id already exists")
            seen_ids.add(device_id)
            normalized_items.append({
                **item,
                "device_id": device_id,
                "name": name.strip() or device_id,
                "device_type": device_type.strip(),
                "capabilities": capabilities,
            })
        created = []
        for item in normalized_items:
            device_id = item["device_id"]
            name = item["name"]
            kind = "device" if item["role"] == "collector" else "consumer"
            record, raw = database.create_token(kind=kind, device_id=device_id, label=name)
            database.upsert_device(device_id=device_id, name=name, device_type=item["device_type"],
                                   capabilities=item["capabilities"], online=False, role=item["role"])
            created.append({"id": record.token_id, "device_id": device_id, "role": item["role"], "token": raw})
        return {"created": created, "count": len(created)}
    @app.post("/api/clients")
    async def create_client(request: Request, payload: DeviceCreateRequest) -> dict[str, Any]:
        require_admin(request)
        database.upsert_device(
            device_id=payload.device_id, name=payload.name, device_type=payload.device_type,
            capabilities=payload.capabilities, online=False, role="client",
        )
        return {"ok": True, "device_id": payload.device_id}
    @app.post("/api/devices")
    async def create_device(request: Request, payload: DeviceCreateRequest) -> dict[str, Any]:
        require_admin(request)
        database.upsert_device(
            device_id=payload.device_id,
            name=payload.name,
            device_type=payload.device_type,
            capabilities=payload.capabilities,
            online=False,
            role="collector",
        )
        return {"ok": True, "device_id": payload.device_id}

    @app.put("/api/devices/{device_id}")
    async def update_device(device_id: str, request: Request, payload: DeviceUpdateRequest) -> dict[str, Any]:
        require_admin(request)
        if not any(item["device_id"] == device_id for item in database.list_devices()):
            raise HTTPException(status_code=404, detail="device not found")
        database.update_device(
            device_id,
            name=payload.name,
            device_type=payload.device_type,
            capabilities=payload.capabilities,
        )
        return {"ok": True, "device_id": device_id}

    @app.delete("/api/devices/{device_id}")
    async def delete_device(device_id: str, request: Request) -> dict[str, Any]:
        require_admin(request)
        token_ids = [token.token_id for token in database.list_tokens() if token.device_id == device_id]
        database.delete_device(device_id)
        for token_id in token_ids:
            await bus.invalidate_token(token_id, reason="device deleted")
        return {"ok": True, "device_id": device_id}

    @app.get("/api/statistics")
    async def statistics(request: Request, start: int = 0, end: int | None = None, bucket: int = 60000) -> dict[str, Any]:
        require_admin(request)
        end_ms = end if end is not None else now_ms() + 1
        if start < 0 or end_ms <= start or end_ms - start > 366 * 24 * 60 * 60 * 1000:
            raise HTTPException(status_code=422, detail="invalid time range")
        return database.statistics(start, end_ms, bucket)

    @app.get("/api/latest-data")
    async def latest_data(request: Request, device_id: str | None = None) -> dict[str, Any]:
        require_admin(request)
        return {"data": database.list_latest_data(device_id)}

    @app.get("/api/tokens")
    async def tokens(request: Request, q: str = "", kind: str | None = None, page: int = 1, page_size: int = 25) -> dict[str, Any]:
        require_admin(request)
        access_counts = database.access_counts(0, now_ms() + 1)
        token_rows, total = database.list_tokens_page(query=q, kind=kind, page=page, page_size=page_size)
        return {
            "tokens": [
                {
                    "id": token.token_id,
                    "kind": token.token_kind,
                    "device_id": token.device_id,
                    "label": token.label,
                    "note": token.note,
                    "token_value": token.token_value,
                    "enabled": token.enabled,
                    "created_at": token.created_at,
                    "last_used_at": token.last_used_at,
                    "client": token.token_kind == "consumer",
                    "access": database.get_consumer_access(token.token_id) if token.token_kind == "consumer" else None,
                    "access_count": access_counts.get(token.token_id, 0),
                }
                for token in token_rows
            ],
            "pagination": {"page": max(1, page), "page_size": min(max(1, page_size), 100), "total": total},
        }

    @app.post("/api/tokens")
    async def create_token(request: Request, payload: TokenCreateRequest) -> dict[str, Any]:
        require_admin(request)
        if payload.kind == "device" and not payload.device_id:
            raise HTTPException(status_code=422, detail="device_id is required for device tokens")
        record, raw = database.create_token(
            kind=payload.kind,
            device_id=payload.device_id,
            label=payload.label,
        )
        # Raw token is returned exactly once to the explicit management action.
        return {
            "id": record.token_id,
            "kind": record.token_kind,
            "device_id": record.device_id,
            "token": raw,
            "fingerprint": raw[-12:],
        }

    @app.post("/api/tokens/{token_id}/note")
    async def set_token_note(token_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="request body must be valid JSON")
        if not isinstance(payload, dict) or not isinstance(payload.get("note", ""), str):
            raise HTTPException(status_code=422, detail="note must be a string")
        note = payload.get("note", "")[:500]
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.set_token_note(token_id, note)
        return {"ok": True, "token_id": token_id, "note": note}

    @app.post("/api/tokens/{token_id}/enabled")
    async def toggle_token(token_id: int, request: Request, payload: TokenToggleRequest) -> dict[str, Any]:
        require_admin(request)
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.set_token_enabled(token_id, payload.enabled)
        closed = 0 if payload.enabled else await bus.invalidate_token(token_id)
        return {"ok": True, "enabled": payload.enabled, "closed_sessions": closed}

    @app.post("/api/tokens/{token_id}/access")
    async def set_token_access(token_id: int, request: Request, payload: TokenAccessRequest) -> dict[str, Any]:
        require_admin(request)
        try:
            token = database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        if token.token_kind != "consumer":
            raise HTTPException(status_code=422, detail="access rules apply only to consumer tokens")
        known_collectors = {
            device["device_id"]
            for device in database.list_devices()
            if device["role"] == "collector"
        }
        unknown = sorted(set(payload.device_ids) - known_collectors)
        if unknown:
            raise HTTPException(status_code=422, detail={"unknown_device_ids": unknown})
        if payload.allow_all and payload.device_ids:
            raise HTTPException(status_code=422, detail="allow_all cannot include device_ids")
        database.set_consumer_access(
            token_id,
            allow_all=payload.allow_all,
            device_ids=[] if payload.allow_all else payload.device_ids,
        )
        return {"ok": True, "token_id": token_id, "access": database.get_consumer_access(token_id)}

    @app.get("/api/tokens/{token_id}/access")
    async def get_token_access(token_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        try:
            token = database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        if token.token_kind != "consumer":
            raise HTTPException(status_code=422, detail="access rules apply only to consumer tokens")
        return {"token_id": token_id, "access": database.get_consumer_access(token_id)}

    @app.post("/api/tokens/{token_id}/revoke")
    async def revoke_token(token_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.revoke_token(token_id)
        await bus.invalidate_token(token_id, reason="token revoked")
        return {"ok": True}

    @app.delete("/api/tokens/{token_id}")
    async def delete_token(token_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.delete_token(token_id)
        await bus.invalidate_token(token_id, reason="token deleted")
        return {"ok": True}

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await bus.handle(websocket)

    return app


app = create_app()
