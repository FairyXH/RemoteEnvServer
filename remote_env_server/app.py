from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .bus import RemoteBus
from .database import Database
from .models import AdminLoginRequest, AdminSetupRequest, DeviceCreateRequest, DeviceUpdateRequest, TokenCreateRequest, TokenToggleRequest

LOGGER = logging.getLogger("remote_env.api")


ADMIN_SETUP_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>设置管理员密码</title><style>body{font-family:system-ui;background:#0b0d11;color:#eef1f7;display:grid;place-items:center;height:100vh}.card{background:#1c2330;padding:28px;border-radius:18px;width:min(90vw,420px)}input,button{display:block;width:100%;box-sizing:border-box;margin:10px 0;padding:12px;border-radius:8px;border:1px solid #46536a;background:#10151f;color:#fff}button{background:#3478e5;cursor:pointer}</style><div class="card"><h1>首次设置管理员密码</h1><p>密码至少 12 个字符。</p><input id="p" type="password" placeholder="管理员密码"><input id="q" type="password" placeholder="确认密码"><button onclick="setup()">设置并进入</button><pre id="e"></pre></div><script>async function setup(){let r=await fetch('/admin/setup',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:p.value,password_confirm:q.value})});if(r.ok)location.reload();else e.textContent=(await r.json()).detail}</script>"""
ADMIN_LOGIN_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>管理员登录</title><style>body{font-family:system-ui;background:#0b0d11;color:#eef1f7;display:grid;place-items:center;height:100vh}.card{background:#1c2330;padding:28px;border-radius:18px;width:min(90vw,420px)}input,button{display:block;width:100%;box-sizing:border-box;margin:10px 0;padding:12px;border-radius:8px;border:1px solid #46536a;background:#10151f;color:#fff}button{background:#3478e5;cursor:pointer}</style><div class="card"><h1>管理员登录</h1><input id="p" type="password" placeholder="管理员密码"><button onclick="login()">登录</button><pre id="e"></pre></div><script>async function login(){let r=await fetch('/admin/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:p.value})});if(r.ok)location.reload();else e.textContent=(await r.json()).detail}</script>"""
DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Remote Environment Console</title>
<style>
:root{color-scheme:dark;font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;--bg:#08090a;--panel:#0f1011;--surface:#191a1b;--surface2:#23252a;--text:#f7f8f8;--muted:#8a8f98;--subtle:#62666d;--line:rgba(255,255,255,.08);--accent:#7170ff;--green:#27a644;--red:#ff7777}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-size:14px}button,input,select{font:inherit;color:var(--text);background:rgba(255,255,255,.03);border:1px solid var(--line);border-radius:7px;padding:9px 11px}button{cursor:pointer}button:hover{background:rgba(255,255,255,.08)}button.primary{background:var(--accent);border-color:var(--accent)}button.primary:hover{background:#828fff}.shell{min-height:100vh;display:grid;grid-template-columns:232px 1fr}.sidebar{background:var(--panel);border-right:1px solid var(--line);padding:22px 14px;position:sticky;top:0;height:100vh}.brand{padding:4px 10px 26px}.brand strong{display:block;font-size:16px;letter-spacing:-.2px}.brand span{display:block;color:var(--muted);font-size:12px;margin-top:5px}.nav-label{color:var(--subtle);font-size:11px;text-transform:uppercase;letter-spacing:.08em;padding:12px 10px 7px}.nav-button{display:flex;align-items:center;gap:10px;width:100%;border:0;background:transparent;text-align:left;color:var(--muted);margin:2px 0;padding:10px;border-radius:7px}.nav-button.active,.nav-button:hover{color:var(--text);background:rgba(255,255,255,.06)}.nav-icon{width:18px;text-align:center;color:var(--accent)}.main{min-width:0}.topbar{height:72px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;padding:0 32px;background:rgba(8,9,10,.9)}.topbar h1{font-size:20px;font-weight:500;letter-spacing:-.3px;margin:0}.topbar .muted{margin-top:4px}.content{max-width:1440px;padding:30px 32px 56px}.view{display:none}.view.active{display:block}.view-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:24px}.view-head h2{font-size:24px;font-weight:500;letter-spacing:-.5px;margin:0 0 6px}.muted{color:var(--muted);font-size:13px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}.card{background:rgba(255,255,255,.025);border:1px solid var(--line);border-radius:10px;padding:16px;box-shadow:0 0 0 1px rgba(0,0,0,.2)}.metric{font-size:28px;font-weight:500;letter-spacing:-.8px;margin-top:8px}.metric-card{min-height:112px}.section{margin-top:30px}.section-title{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}.section-title h3{font-size:15px;font-weight:500;margin:0}.online{color:#55e39a}.offline{color:var(--red)}.pill{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:3px 8px;color:#d0d6e0;font-size:12px;margin:2px}.device-actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:14px}.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.token{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;word-break:break-all;color:#ffd37d;background:rgba(0,0,0,.2);padding:10px;border-radius:6px}.empty{color:var(--muted);padding:24px 0}.data-device{cursor:pointer;transition:border-color .15s,background .15s}.data-device:hover{border-color:rgba(113,112,255,.6);background:rgba(113,112,255,.06)}.data-device h3{margin:0;font-size:15px;font-weight:500}.data-device .device-meta{margin-top:8px}.data-modal{position:fixed;inset:0;z-index:20;background:rgba(0,0,0,.72);display:grid;place-items:center;padding:20px}.data-dialog{width:min(720px,94vw);max-height:82vh;overflow:auto;background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:20px;box-shadow:0 18px 60px rgba(0,0,0,.5)}.data-dialog-head{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;margin-bottom:8px}.data-items{margin-top:12px}.data-item{border-top:1px solid var(--line);padding:14px 0}.data-row{border-top:1px solid rgba(255,255,255,.05);padding:9px 0}.modal{margin-top:16px}.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:9px}.form-grid input{width:100%}.toast{position:fixed;right:24px;bottom:24px;background:var(--surface2);border:1px solid var(--line);padding:12px 15px;border-radius:8px;display:none}.toast.show{display:block}@media(max-width:760px){.shell{display:block}.sidebar{position:fixed;z-index:5;left:-240px;transition:left .2s;width:232px}.sidebar.open{left:0}.topbar{padding:0 18px}.content{padding:24px 18px}.menu{display:block!important}.topbar h1{font-size:17px}}.menu{display:none;border:0;background:transparent;font-size:20px;padding:8px}
</style></head><body><div class="shell"><aside class="sidebar" id="sidebar"><div class="brand"><strong>Remote Environment</strong><span>管理控制台</span></div><div class="nav-label">工作区</div><button class="nav-button active" data-view="overview"><span class="nav-icon">◈</span>总览</button><button class="nav-button" data-view="collectors"><span class="nav-icon">⌁</span>采集设备管理</button><button class="nav-button" data-view="clients"><span class="nav-icon">◌</span>客户端设备管理</button><button class="nav-button" data-view="tokens"><span class="nav-icon">⌘</span>Token 管理</button><button class="nav-button" data-view="data"><span class="nav-icon">▤</span>数据面板</button></aside><div class="main"><header class="topbar"><div><button class="menu" id="menu">☰</button><h1 id="pageTitle">总览</h1><div class="muted" id="pageSubtitle">设备、连接与数据总线状态</div></div><button onclick="logout()">退出登录</button></header><main class="content"><section class="view active" id="view-overview"><div class="view-head"><div><h2>系统总览</h2><div class="muted">快速了解当前服务运行状态</div></div></div><section class="grid" id="metrics"></section><section class="section"><div class="section-title"><h3>设备状态</h3><button class="primary" onclick="openDeviceForm()">新增设备</button></div><section id="overviewDevices" class="grid"></section></section></section><section class="view" id="view-collectors"><div class="view-head"><div><h2>采集设备管理</h2><div class="muted">管理 ESP32、Linux 等环境数据采集端</div></div><button class="primary" onclick="openDeviceForm('collector')">新增采集设备</button></div><section id="collectorDevices" class="grid"></section></section><section class="view" id="view-clients"><div class="view-head"><div><h2>客户端设备管理</h2><div class="muted">管理订阅实时环境数据的消费端</div></div><button class="primary" onclick="openDeviceForm('client')">新增客户端</button></div><section id="clientDevices" class="grid"></section></section><section class="view" id="view-tokens"><div class="view-head"><div><h2>Token 管理</h2><div class="muted">分离管理消费者与采集设备凭证</div></div><div class="toolbar"><button onclick="createConsumerToken()">创建 Consumer Token</button><button class="primary" onclick="createDeviceToken()">创建 Device Token</button></div></div><section id="tokens" class="grid"></section></section><section class="view" id="view-data"><div class="view-head"><div><h2>数据面板</h2><div class="muted">按设备查看最新环境数据，默认收起，点击设备展开</div></div><select id="deviceFilter" onchange="loadData()"><option value="">全部设备</option></select></div><section id="dataPanel" class="grid"></section></section><div id="modal" class="modal"></div></main></div></div><div id="dataDialog"></div><div id="toast" class="toast"></div>
<script>
const $=id=>document.getElementById(id);const esc=s=>String(s??'').replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',"'":'&#39;'}[c]));let devices=[];let currentView='overview';
async function json(url,opt){let r=await fetch(url,opt);let d=await r.json();if(!r.ok)throw Error(d.detail||r.statusText);return d}
function notify(text){let t=$('toast');t.textContent=text;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),1800)}
function metric(label,value){return `<article class="card metric-card"><div class="muted">${label}</div><div class="metric">${esc(value)}</div></article>`}
function deviceKind(d){return /collector|esp32|linux|sensor|gateway/i.test(d.device_type||'')?'collector':'client'}
function nav(view){currentView=view;document.querySelectorAll('.nav-button').forEach(b=>b.classList.toggle('active',b.dataset.view===view));document.querySelectorAll('.view').forEach(v=>v.classList.toggle('active',v.id==='view-'+view));let title={overview:'总览',collectors:'采集设备管理',clients:'客户端设备管理',tokens:'Token 管理',data:'数据面板'}[view];$('pageTitle').textContent=title;$('pageSubtitle').textContent=view==='data'?'按设备查看最新环境数据':'设备、连接与数据总线状态';$('sidebar').classList.remove('open')}
document.querySelectorAll('.nav-button').forEach(b=>b.addEventListener('click',()=>nav(b.dataset.view)));$('menu').addEventListener('click',()=>$('sidebar').classList.toggle('open'));
async function load(){let d=await json('/api/dashboard');devices=d.devices;let s=d.stats;$('metrics').innerHTML=metric('设备总数',s.devices)+metric('在线设备',s.online_devices)+metric('数据类型缓存',s.latest_data)+metric('实时数据消息',s.data_messages)+metric('错误数',s.errors);renderDevices('overviewDevices',devices);renderDevices('collectorDevices',devices.filter(d=>deviceKind(d)==='collector'));renderDevices('clientDevices',devices.filter(d=>deviceKind(d)==='client'));renderFilter();await loadTokens();await loadData()}
function renderFilter(){let f=$('deviceFilter'),old=f.value;f.innerHTML='<option value="">全部设备</option>'+devices.map(x=>`<option value="${esc(x.device_id)}">${esc(x.name||x.device_id)}</option>`).join('');f.value=old}
function renderDevices(target,ds){$(target).innerHTML=ds.length?ds.map(d=>`<article class="card"><h3>${esc(d.name||d.device_id)}</h3><div class="muted">${esc(d.device_id)} · ${esc(d.device_type)}</div><p class="${d.online?'online':'offline'}">● ${d.online?'在线':'离线'}</p><div>${(d.capabilities||[]).map(x=>`<span class="pill">${esc(x)}</span>`).join('')}</div><div class="muted">最后数据：${esc(d.last_data||'暂无')}</div><div class="device-actions"><button onclick='editDevice(${JSON.stringify(d)})'>编辑</button><button onclick='deleteDevice(${JSON.stringify(d.device_id)})'>删除</button></div></article>`).join(''):'<div class="card empty">暂无设备</div>'}
async function copyToken(value,button){try{await navigator.clipboard.writeText(value);let old=button.textContent;button.textContent='已复制';setTimeout(()=>button.textContent=old,1200)}catch(e){prompt('复制 Token：',value)}}
async function loadTokens(){let d=await json('/api/tokens');$('tokens').innerHTML=d.tokens.length?d.tokens.map(t=>`<article class="card"><h3>${esc(t.label||t.kind)}</h3><div class="muted">${esc(t.kind)} ${t.device_id?'· '+esc(t.device_id):''}</div><p class="token">${esc(t.token_value||'')}</p><div class="device-actions"><button onclick="copyToken(${JSON.stringify(t.token_value||'')},this)">复制</button><button onclick="toggleToken(${t.id},${!t.enabled})">${t.enabled?'禁用':'启用'}</button><button onclick="deleteToken(${t.id})">删除</button></div></article>`).join(''):'<div class="card empty">暂无 Token</div>'}
async function loadData(){let q=$('deviceFilter').value?('?device_id='+encodeURIComponent($('deviceFilter').value)):'';let d=await json('/api/latest-data'+q);let grouped={};d.data.forEach(x=>(grouped[x.device_id]??=[]).push(x));$('dataPanel').innerHTML=Object.keys(grouped).length?Object.entries(grouped).map(([id,items])=>`<article class="card data-device" onclick='openDataDialog(${JSON.stringify(id)},${JSON.stringify(items)})'><h3>${esc(devices.find(x=>x.device_id===id)?.name||id)}</h3><div class="muted device-meta">${esc(id)} · ${items.length} 类最新数据</div><div class="device-actions"><button type="button" onclick='event.stopPropagation();openDataDialog(${JSON.stringify(id)},${JSON.stringify(items)})'>查看数据</button></div></article>`).join(''):'<div class="card empty">暂无实时数据</div>'}
function renderData(x){let arr=x.data?.devices||x.data?.networks||x.data?.entries||[];let title=x.data_type==='bluetooth'?'Bluetooth':x.data_type==='wifi'?'WiFi':x.data_type==='cell'?'Cell':x.data_type;let rows=arr.slice(0,12).map((v,i)=>`<div class="data-row"><b>#${i+1}</b> ${Object.entries(v).filter(([k])=>k!=='raw').map(([k,val])=>`<span class="pill">${esc(k)}: ${esc(val)}</span>`).join('')}</div>`).join('');return `<div class="data-item"><h3>${esc(title)}</h3><div class="muted">Sequence ${esc(x.sequence)} · ${new Date(x.timestamp).toLocaleString()}</div><p>${arr.length} 条记录</p>${rows||'<div class="empty">该数据类型暂无条目</div>'}</div>`}
function openDeviceForm(kind='',d={}){$('modal').innerHTML=`<article class="card"><div class="section-title"><h3>${d.device_id?'编辑设备':'新增设备'}</h3><button onclick="$('modal').innerHTML=''">关闭</button></div><div class="form-grid"><input id="fId" placeholder="Device ID" value="${esc(d.device_id||'')}" ${d.device_id?'readonly':''}><input id="fName" placeholder="设备名称" value="${esc(d.name||'')}"><input id="fType" placeholder="设备类型" value="${esc(d.device_type||(kind==='client'?'android':'esp32'))}"><input id="fCaps" placeholder="能力，逗号分隔" value="${esc((d.capabilities||[]).join(','))}"></div><div class="device-actions"><button class="primary" onclick="saveDevice('${esc(d.device_id||'')}')">保存</button><button onclick="$('modal').innerHTML=''">取消</button></div></article>`;$('modal').scrollIntoView({behavior:'smooth',block:'nearest'})}
function editDevice(d){openDeviceForm('',d)}
async function saveDevice(oldId){let id=$('fId').value.trim();let body={name:$('fName').value.trim(),device_type:$('fType').value.trim(),capabilities:$('fCaps').value.split(',').map(x=>x.trim()).filter(Boolean)};if(!oldId){body.device_id=id;await json('/api/devices',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)})}else await json('/api/devices/'+encodeURIComponent(oldId),{method:'PUT',headers:{'content-type':'application/json'},body:JSON.stringify(body)});$('modal').innerHTML='';notify('设备已保存');load()}
async function deleteDevice(id){if(confirm('删除设备及其缓存和绑定 Token？')){await fetch('/api/devices/'+encodeURIComponent(id),{method:'DELETE'});notify('设备已删除');load()}}
async function createConsumerToken(){let d=await json('/api/tokens',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({kind:'consumer',label:'dashboard'})});alert('Token 已创建：\\n'+d.token);loadTokens()}
async function createDeviceToken(){let id=prompt('Device ID，例如 esp32-001');if(!id)return;let label=prompt('设备名称',id)||id;let d=await json('/api/tokens',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({kind:'device',device_id:id,label})});alert('Token 已创建：\\n'+d.token);loadTokens()}
async function toggleToken(id,e){await json('/api/tokens/'+id+'/enabled',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({enabled:e})});loadTokens()}
async function revokeToken(id){await fetch('/api/tokens/'+id+'/revoke',{method:'POST'});loadTokens()}
async function deleteToken(id){if(confirm('删除 Token？')){await fetch('/api/tokens/'+id,{method:'DELETE'});loadTokens()}}
function openDataDialog(id,items){let deviceName=devices.find(x=>x.device_id===id)?.name||id;$('dataDialog').innerHTML=`<div class="data-modal" onclick="if(event.target===this)closeDataDialog()"><section class="data-dialog"><div class="data-dialog-head"><div><h2>${esc(deviceName)}</h2><div class="muted">${esc(id)} · ${items.length} 类最新数据</div></div><button onclick="closeDataDialog()">关闭</button></div><div class="data-items">${items.map(renderData).join('')}</div></section></div>`}
function closeDataDialog(){$('dataDialog').innerHTML=''}
async function logout(){await fetch('/admin/logout',{method:'POST'});location.reload()}load();setInterval(load,3000);
</script></body></html>"""

def create_app(*, database_path: str | Path | None = None) -> FastAPI:
    data_path = Path(database_path or os.environ.get("REMOTE_ENV_DB", "./data/remote_env.sqlite3"))
    database = Database(data_path)
    bus = RemoteBus(database)
    admin_sessions: dict[str, float] = {}
    login_failures: dict[str, list[float]] = {}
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

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:; frame-ancestors 'none'"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        if not database.has_admin_password():
            return HTMLResponse(ADMIN_SETUP_HTML)
        if not is_admin(request):
            return HTMLResponse(ADMIN_LOGIN_HTML)
        return HTMLResponse(DASHBOARD_HTML)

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
        session = secrets.token_urlsafe(32)
        with session_lock:
            admin_sessions[session] = time.time() + 8 * 60 * 60
        response = JSONResponse({"ok": True})
        response.set_cookie("remote_admin_session", session, max_age=8 * 60 * 60, httponly=True, samesite="strict", secure=os.environ.get("REMOTE_ENV_COOKIE_SECURE", "0") == "1", path="/")
        return response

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
        return {"stats": {**database.stats(), **bus.metrics}, "devices": database.list_devices()}

    @app.get("/api/devices")
    async def devices(request: Request) -> dict[str, Any]:
        require_admin(request)
        return {"devices": database.list_devices()}

    @app.post("/api/devices")
    async def create_device(request: Request, payload: DeviceCreateRequest) -> dict[str, Any]:
        require_admin(request)
        database.upsert_device(
            device_id=payload.device_id,
            name=payload.name,
            device_type=payload.device_type,
            capabilities=payload.capabilities,
            online=False,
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
        database.delete_device(device_id)
        return {"ok": True, "device_id": device_id}

    @app.get("/api/latest-data")
    async def latest_data(request: Request, device_id: str | None = None) -> dict[str, Any]:
        require_admin(request)
        return {"data": database.list_latest_data(device_id)}

    @app.get("/api/tokens")
    async def tokens(request: Request) -> dict[str, Any]:
        require_admin(request)
        return {
            "tokens": [
                {
                    "id": token.token_id,
                    "kind": token.token_kind,
                    "device_id": token.device_id,
                    "label": token.label,
                    "token_value": token.token_value,
                    "enabled": token.enabled,
                    "created_at": token.created_at,
                    "last_used_at": token.last_used_at,
                }
                for token in database.list_tokens()
            ]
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

    @app.post("/api/tokens/{token_id}/enabled")
    async def toggle_token(token_id: int, request: Request, payload: TokenToggleRequest) -> dict[str, Any]:
        require_admin(request)
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.set_token_enabled(token_id, payload.enabled)
        return {"ok": True}

    @app.post("/api/tokens/{token_id}/revoke")
    async def revoke_token(token_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        try:
            database.get_token(token_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="token not found")
        database.revoke_token(token_id)
        return {"ok": True}

    @app.delete("/api/tokens/{token_id}")
    async def delete_token(token_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        database.delete_token(token_id)
        return {"ok": True}

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await bus.handle(websocket)

    return app


app = create_app()
