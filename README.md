# RemoteEnvServer

通用远程环境数据总线：Collector（ESP32/Linux/Windows 等）通过 WebSocket 上传环境
数据，Android ZhangVirtualEnv 作为 Consumer 订阅实时数据。服务端负责认证、设备管理、
SQLite 最新数据缓存、订阅路由和一个轻量管理页面。

## Quick start

```powershell
uv sync --extra test
uv run python main.py --host 0.0.0.0 --port 8000 --db .\data\remote_env.sqlite3
```

打开 `http://127.0.0.1:8000/` 查看 Dashboard。WebSocket endpoint 为 `/ws`。
生产部署应使用反向代理和 `wss://`，不要把明文 `ws://` 暴露到公网。

## Token

首次创建消费者 Token：

```powershell
$body = @{ kind = "consumer"; label = "android" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/tokens -ContentType 'application/json' -Body $body
```

创建设备 Token：

```powershell
$body = @{ kind = "device"; device_id = "esp32-001"; label = "ESP32-001" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/tokens -ContentType 'application/json' -Body $body
```

Raw Token 只在创建/轮换响应中返回；SQLite 仅保存 SHA-256 hash。普通日志只记录 Token
fingerprint，不记录凭证本身。

## Layout

```text
RemoteEnvServer/
├── remote_env_server/
│   ├── app.py       FastAPI routes, dashboard, token API, WebSocket route
│   ├── bus.py       auth, heartbeat, subscriptions, cache routing, rate limits
│   ├── database.py  SQLite schema and persistence
│   └── models.py    Pydantic protocol validation
├── tests/
├── esp32/
├── docs/
├── pyproject.toml
└── main.py
```

协议规范位于 Android 工程的 `docs/remote-environment/protocol.md`，服务端配套说明位于
`docs/protocol.md`。
