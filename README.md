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

## Dashboard device management

The `采集设备管理` and `客户端设备管理` add buttons create the corresponding access Token. They do not manually insert an offline device row. A collector or consumer device record is created or updated when that Token successfully authenticates over WebSocket and submits its device metadata. The existing device API remains available for editing or deleting already known device records.


服务端区分两种 Token：

- `consumer` Token：供 Android ZhangVirtualEnv 客户端订阅设备数据；
- `device` Token：供 ESP32、Linux 等 Collector 上传数据，且必须绑定 `device_id`。

Bluetooth environment data preserves per-device `raw` as Base64-encoded complete ScanRecord bytes when the collector provides them. `rawHex` and `rawLength` are diagnostic companions; manufacturer data alone is not treated as complete RAW. The Android hook decodes `raw` to reconstruct the scan record.

Collector `sequence` values must increase strictly for each `(device_id, data_type)` pair and are retained in the server's latest-data cache across reconnects. The bundled simulated Collector therefore seeds its counters from the current millisecond timestamp instead of restarting at `1`; if the server rejects a payload, the script now prints the returned error code and message immediately.

## 客户端 Token 数据授权

客户端 Token 默认不允许访问任何采集设备。管理员可在 Dashboard 的客户端 Token 卡片点击“授权”，选择一个或多个采集设备，或选择“全部”。选择“全部”时后端按全量授权保存并忽略具体设备列表；不选择任何设备表示拒绝全部访问。服务端会校验设备必须是已知采集端，并在设备列表、订阅、缓存回放和实时广播路径重复执行权限检查，不能通过伪造前端请求绕过授权。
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

## Bluetooth RAW 广播数据

Bluetooth 设备条目使用以下字段传输原始广播：

- `raw`：完整 ScanRecord 字节的 Base64 编码，Android Hook 按此字段重建 `ScanRecord`；
- `rawHex`：同一字节序列的 HEX 诊断表示；
- `rawLength`：原始字节长度；
- `manufacturerData`、`serviceData`、`serviceUuids`：结构化辅助字段。

`manufacturerData` 不是完整 RAW，不能替代 `raw`。Python `simulated_collector.py` 和随机模拟器会生成完整 RAW 示例。实体 ESP32 只有在 BLE 库能够取得完整原始 AD payload 时才能填写 `raw`；如果只能取得 Manufacturer Data，应明确标记为部分数据。

Raw Token 只在创建/轮换响应中返回；SQLite 仅保存 SHA-256 hash。普通日志只记录 Token
fingerprint，不记录凭证本身。

- 客户端 Token 卡片的统计字段为访问量：服务端按每次实时广播、缓存回放和订阅刷新成功发送给 Consumer 的事件累计访问次数。
- 上传统计事件在保存最新数据的同一 SQLite 事务中写入，避免消息处理过程中的异步或进程重启导致统计丢失。
- 禁用或删除 Token 会主动关闭该 Token 的全部活动 WebSocket 会话；采集端停止上传，客户端停止接收，重新启用后必须重新连接。
- 趋势卡片与上方统计卡片之间增加独立间距；趋势下方的设备详情放入大卡片，并支持全部/采集端/客户端筛选。
- 设备卡片显示连接地址、最近连接时间；Token 卡片支持持久化备注和复制设备 ID。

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
