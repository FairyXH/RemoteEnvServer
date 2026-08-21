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

服务端区分两种 Token：

- `consumer` Token：供 Android ZhangVirtualEnv 客户端订阅设备数据；
- `device` Token：供 ESP32、Linux 等 Collector 上传数据，且必须绑定 `device_id`。

Collector 的应用层 heartbeat 会刷新设备在线状态，并向已认证 Consumer 广播最新设备列表。Android Consumer 每 5 秒发送一次 ping，服务端返回 pong；环境数据仍按 WebSocket `environment_data` 事件实时推送。
首次创建消费者 Token：

```powershell
$body = @{ kind = "consumer"; label = "android" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/tokens -ContentType 'application/json' -Body $body
```

创建设备 Token：

```powershell
$body = @{ kind = "device"; device_id = "esp32-sim-001"; label = "ESP32 Simulator" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/tokens -ContentType 'application/json' -Body $body
```

也可以打开 Dashboard，在 **Create token** 区域填写 Device ID 后点击 **Create device token**。
ESP32 不能使用 Consumer Token。ESP32 配置、局域网地址和随机模拟器说明见 [`esp32/README.md`](esp32/README.md)。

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
│   ├── remote_env_simulator.ino
│   └── remote_env_collector.ino
├── docs/
├── pyproject.toml
└── main.py
```

管理员登录后：

- `/api/dashboard`
- `/api/devices`
- `/api/latest-data`
- `/api/tokens`
- `/api/devices/*`
- `/api/tokens/*`

才允许访问。`/healthz`、`/admin/status`、WebSocket `/ws` 和管理员登录/设置接口不需要管理会话。

协议规范位于 Android 工程的 `docs/remote-environment/protocol.md`，服务端 API 参考见 [`docs/api.md`](docs/api.md)，服务端协议配套说明位于 [`docs/protocol.md`](docs/protocol.md)。
