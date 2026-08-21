# RemoteEnvServer API 文档

版本：`v1`

RemoteEnvServer 是一个通用远程环境数据总线。Collector（ESP32、Linux、Windows 或其他采集设备）通过 WebSocket 上传环境数据，Android ZhangVirtualEnv 作为 Consumer 订阅设备数据。

服务端负责：

- Token 身份认证
- 设备注册与在线状态
- 环境数据校验
- 最新数据缓存
- Consumer 订阅与实时转发
- Token 管理
- Dashboard 与运行状态查询

服务端不解析所有环境类型的业务字段。`data` 对象由对应的数据 Consumer 或 Provider 解释，因此新增 `gnss`、`sensor`、`nfc` 等类型时不需要修改核心传输机制。

## 1. 地址与启动

### HTTP 管理 API

默认地址：

```text
http://127.0.0.1:8000
```

启动命令：

```powershell
uv run python main.py --host 0.0.0.0 --port 8000 --db .\data\remote_env.sqlite3
```

### WebSocket

```text
ws://<host>:8000/ws
```

生产环境建议使用 TLS 反向代理：

```text
wss://<host>/ws
```

生产环境不应将明文 `ws://` 直接暴露到公网。

## 2. HTTP API 通用约定

- 请求和响应均使用 UTF-8 JSON。
- HTTP 管理 API 当前用于服务器管理和 Token 管理。
- WebSocket 数据通道使用独立的 Consumer/Collector Token。
- Token 原文只在创建时返回一次。
- Token 列表接口不会返回 Token 原文，只返回元数据。
- 时间字段统一使用 Unix epoch 毫秒。

### 通用错误格式

FastAPI 参数校验错误使用标准 HTTP 错误响应；业务错误通常为：

```json
{
  "detail": "token not found"
}
```

## 3. HTTP 管理 API

管理页面首次访问时，如果数据库尚未设置管理员密码，会要求先设置密码；之后所有管理页面和管理 API 都需要管理员登录。
## 3.1 管理员接口

```http
GET  /admin/status
POST /admin/setup
POST /admin/login
POST /admin/logout
GET  /admin/me
```

管理员密码要求至少 12 个字符。服务端使用 PBKDF2-HMAC-SHA256 派生存储，不保存明文密码。
登录成功后通过 HttpOnly、SameSite=Strict Cookie 建立 8 小时管理会话。

管理 API 在没有有效管理员会话时返回：

```json
{
  "detail": "administrator login required"
}
```

HTTP 状态码为 `401`。

### 3.2 健康检查

```http
GET /healthz
```

示例响应：

```json
{
  "ok": true,
  "stats": {
    "devices": 2,
    "online_devices": 1,
    "latest_data": 3
  }
}
```

### 3.2 Dashboard 页面

```http
GET /
```

返回轻量 Web 管理页面，显示：

- 服务状态
- 设备数量
- 在线设备数量
- 最新数据数量
- 消息数量
- 数据消息数量
- 字节吞吐量
- 错误数量
- 设备列表

### 3.3 Dashboard JSON 数据

```http
GET /api/dashboard
```

示例响应：

```json
{
  "stats": {
    "devices": 2,
    "online_devices": 1,
    "latest_data": 3,
    "messages": 120,
    "data_messages": 80,
    "bytes": 45210,
    "errors": 2
  },
  "devices": []
}
```

### 3.4 获取设备列表

管理器还支持以下设备管理接口：

```http
POST /api/devices
PUT /api/devices/{device_id}
DELETE /api/devices/{device_id}
GET /api/latest-data?device_id=<optional>
```

这些接口供后台管理器维护设备信息和查看最新环境数据。

```http
GET /api/devices
```

示例响应：

```json
{
  "devices": [
    {
      "device_id": "esp32-001",
      "name": "ESP32-001",
      "device_type": "esp32",
      "capabilities": ["bluetooth", "wifi"],
      "online": true,
      "last_seen": 1755745200123,
      "last_data": 1755745199000
    }
  ]
}
```

字段说明：

| 字段 | 类型 | 说明 |
|---|---|---|
| `device_id` | string | 设备逻辑身份，不能用 Token 替代 |
| `name` | string | 设备显示名称 |
| `device_type` | string | 设备类型，例如 `esp32` |
| `capabilities` | string[] | 支持的数据类型 |
| `online` | boolean | 根据连接和心跳判断的在线状态 |
| `last_seen` | integer/null | 最后心跳或数据时间 |
| `last_data` | integer/null | 最后一次上传数据时间 |

### 3.5 获取 Token 元数据

需要管理员会话。后台管理页面会返回完整 `token_value`，用于后端管理员复制和运维；不应将该接口暴露到公网。

```http
GET /api/tokens
```

示例响应：

```json
{
  "tokens": [
    {
      "id": 1,
      "kind": "device",
      "device_id": "esp32-001",
      "label": "ESP32-001",
      "enabled": true,
      "created_at": 1755745200123,
      "last_used_at": 1755745299000
    }
  ]
}
```

注意：响应会返回后端管理器所保存的 `token_value`。这是后台管理页面的管理数据，不应将该接口暴露给普通用户或公网。

### 3.6 创建 Token

```http
POST /api/tokens
Content-Type: application/json
```

ESP32 必须创建 `kind=device` 的 Device Token，不能使用 Android 客户端使用的
`kind=consumer` Token。Device Token 与 `device_id` 绑定。

也可以直接在 Dashboard 的 **Create token** 区域填写 Device ID，然后点击
**Create device token**。

#### 创建 Consumer Token

请求：

```json
{
  "kind": "consumer",
  "label": "Android ZhangVirtualEnv"
}
```

#### 创建设备 Token

请求：

```json
{
  "kind": "device",
  "device_id": "esp32-001",
  "label": "ESP32-001"
}
```

示例响应：

```json
{
  "id": 2,
  "kind": "device",
  "device_id": "esp32-001",
  "token": "rev1_xxxxxxxxxxxxxxxxxxxxxxxxx",
  "fingerprint": "xxxxxxxxxxxx"
}
```

安全要求：

- `kind=device` 时必须填写 `device_id`。
- 服务端只保存 Token 的 SHA-256 hash。
- `token` 原文只在创建响应中返回一次。
- 普通日志不得记录 Token 原文。

### 3.7 启用或禁用 Token

```http
POST /api/tokens/{token_id}/enabled
Content-Type: application/json
```

请求：

```json
{
  "enabled": false
}
```

响应：

```json
{
  "ok": true
}
```

禁用后，该 Token 无法用于新的 WebSocket 认证。

### 3.8 撤销 Token

```http
POST /api/tokens/{token_id}/revoke
```

响应：

```json
{
  "ok": true
}
```

撤销操作会同时将 Token 设置为禁用状态，并记录撤销时间。撤销后的 Token 不应再次使用。

### 3.9 删除 Token

```http
DELETE /api/tokens/{token_id}
```

响应：

```json
{
  "ok": true
}
```

删除 Token 不会删除对应的 Device 记录，也不会改变 `device_id`。

## 4. WebSocket 通用约定

连接地址：

```text
ws://<host>:8000/ws
```

或生产地址：

```text
wss://<host>/ws
```

连接建立后，客户端必须首先发送 `auth` 消息。认证成功前，不允许上传数据或订阅设备。

消息使用 JSON Text Frame：

```json
{
  "type": "message_type"
}
```

### 4.1 Token 类型

服务端定义两种 Token：

| Token 类型 | WebSocket 角色 | 权限 |
|---|---|---|
| `consumer` | `consumer` | 获取设备列表、订阅和接收数据 |
| `device` | `collector` | 注册绑定设备、上传环境数据 |

设备 Token 必须绑定一个固定的 `device_id`。Token 轮换不会改变设备逻辑身份。

## 5. WebSocket 认证

### 5.1 Consumer 认证

Android ZhangVirtualEnv 应发送：

```json
{
  "type": "auth",
  "role": "consumer",
  "token": "rev1_xxxxxxxxxxxxxxxxxxxxxxxxx"
}
```

### 5.2 Collector 认证

ESP32 或其他采集设备应发送：

```json
{
  "type": "auth",
  "role": "collector",
  "token": "rev1_xxxxxxxxxxxxxxxxxxxxxxxxx",
  "device_id": "esp32-001",
  "device": {
    "name": "ESP32-001",
    "device_type": "esp32",
    "capabilities": ["bluetooth", "wifi"]
  }
}
```

字段说明：

| 字段 | 必填 | 说明 |
|---|---|---|
| `type` | 是 | 固定为 `auth` |
| `role` | 是 | `consumer` 或 `collector` |
| `token` | 是 | 对应角色 Token |
| `device_id` | Collector 必填 | 必须与 Token 绑定的设备 ID 一致 |
| `device` | Collector 必填 | 设备注册信息 |

### 5.3 认证成功

```json
{
  "type": "auth_result",
  "success": true,
  "role": "consumer",
  "server_time": 1755745200123
}
```

认证成功后，服务端会发送当前设备列表：

```json
{
  "type": "device_list",
  "devices": []
}
```

### 5.4 认证失败

```json
{
  "type": "error",
  "code": "invalid_token",
  "message": "authentication failed",
  "retryable": false
}
```

常见原因：

- Token 不存在
- Token 已禁用
- Token 已撤销
- Consumer 使用了 Device Token
- Collector 使用了 Consumer Token
- `device_id` 与 Token 绑定关系不匹配

## 6. 设备列表消息

服务端在以下情况下发送 `device_list`：

- Consumer 认证成功
- Collector 上线
- Collector 断开
- 设备状态发生变化

格式：

```json
{
  "type": "device_list",
  "devices": [
    {
      "device_id": "esp32-001",
      "name": "ESP32-001",
      "device_type": "esp32",
      "capabilities": ["bluetooth", "wifi", "cell"],
      "online": true,
      "last_seen": 1755745200123,
      "last_data": 1755745199000
    }
  ]
}
```

设备列表为空是合法状态，不代表服务器异常。

## 7. Consumer 订阅

### 7.1 订阅设备

```json
{
  "type": "subscribe",
  "device_id": "esp32-001",
  "data_types": ["bluetooth", "wifi", "cell"]
}
```

`data_types` 使用协议名称：

- `bluetooth`：蓝牙环境
- `wifi`：WiFi 环境
- `cell`：基站环境

### 7.2 订阅确认

```json
{
  "type": "subscription_result",
  "success": true,
  "device_id": "esp32-001",
  "data_types": ["bluetooth", "cell", "wifi"]
}
```

如果服务器已有缓存数据，订阅后会先发送缓存数据，再发送实时更新。

### 7.3 取消订阅

```json
{
  "type": "unsubscribe",
  "device_id": "esp32-001",
  "data_types": ["bluetooth", "wifi", "cell"]
}
```

Android 切换设备时应先取消旧设备订阅，再订阅新设备，并清理旧 Provider 状态。

## 8. 环境数据上传

只有已经通过认证的 Collector 可以上传环境数据。

### 8.1 通用 Envelope

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "esp32-001",
  "data_type": "bluetooth",
  "timestamp": 1755745200123,
  "sequence": 18291,
  "data": {}
}
```

字段说明：

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | string | 固定为 `environment_data` |
| `version` | integer | 当前为 `1` |
| `device_id` | string | 必须等于认证时的设备 ID |
| `data_type` | string | 数据类型标识 |
| `timestamp` | integer | Unix epoch 毫秒 |
| `sequence` | integer | 每个设备和数据类型单调递增 |
| `data` | object | 类型专属数据，服务器保留原始内容 |

### 8.2 Bluetooth 数据

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "esp32-001",
  "data_type": "bluetooth",
  "timestamp": 1755745200123,
  "sequence": 18291,
  "data": {
    "raw": "base64-or-vendor-data",
    "devices": [
      {
        "name": "Beacon-001",
        "address": "AA:BB:CC:DD:EE:FF",
        "rssi": -65,
        "uuid": "0000180d-0000-1000-8000-00805f9b34fb",
        "manufacturer_data": "...",
        "service_data": "..."
      }
    ]
  }
}
```

Android 适配现有 `ble` 引擎时，将协议类型 `bluetooth` 映射为本地引擎类型 `ble`。

### 8.3 WiFi 数据

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "esp32-001",
  "data_type": "wifi",
  "timestamp": 1755745200123,
  "sequence": 8,
  "data": {
    "raw": "vendor-raw-data",
    "networks": [
      {
        "ssid": "TestWiFi",
        "bssid": "11:22:33:44:55:66",
        "rssi": -52,
        "frequency": 2412,
        "capabilities": "[WPA2-PSK-CCMP]"
      }
    ]
  }
}
```

### 8.4 Cell 数据

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "esp32-001",
  "data_type": "cell",
  "timestamp": 1755745200123,
  "sequence": 5,
  "data": {
    "raw": "vendor-raw-data",
    "entries": [
      {
        "type": "LTE",
        "mcc": 460,
        "mnc": 11,
        "tac": 12345,
        "ci": 240160428,
        "pci": 428,
        "rsrp": -95
      }
    ]
  }
}
```

### 8.5 空数据

某个数据类型没有结果时，应发送空数组，而不是省略整个数据对象：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "esp32-001",
  "data_type": "wifi",
  "timestamp": 1755745200123,
  "sequence": 9,
  "data": {
    "raw": "...",
    "networks": []
  }
}
```

空数据表示当前没有发现结果，不表示设备失效或离线。

## 9. 环境数据转发

Consumer 订阅后，服务端发送：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "esp32-001",
  "data_type": "bluetooth",
  "timestamp": 1755745200123,
  "sequence": 18291,
  "data": {
    "devices": []
  },
  "cached": false
}
```

字段 `cached`：

| 值 | 说明 |
|---|---|
| `true` | 这是订阅时从 SQLite 最新缓存恢复的数据 |
| `false` | 这是 Collector 上传后实时转发的数据 |

## 10. Sequence 规则

Sequence 在每个设备和每个数据类型内独立判断。

例如：

```text
esp32-001 / bluetooth: 1, 2, 3, 4
esp32-001 / wifi:      1, 2, 3
esp32-002 / bluetooth: 1, 2
```

服务端只接受比当前缓存更大的 Sequence。旧数据会收到：

```json
{
  "type": "error",
  "code": "sequence_rejected",
  "message": "sequence is not newer",
  "retryable": true
}
```

Sequence 被拒绝不会删除当前有效缓存。

## 11. 心跳与 Pong

服务端底层 WebSocket 会使用 Ping/Pong 保活。客户端还可以发送应用层心跳：

```json
{
  "type": "heartbeat",
  "timestamp": 1755745200123
}
```

服务端响应：

```json
{
  "type": "pong",
  "timestamp": 1755745200123,
  "server_time": 1755745200124
}
```

也支持简单 Ping：

```json
{
  "type": "ping"
}
```

响应：

```json
{
  "type": "pong",
  "server_time": 1755745200124
}
```

客户端应在断线后：

1. 使用指数退避重连
2. 重新发送认证消息
3. 重新获取设备列表
4. 恢复之前的设备订阅

## 12. 错误码

| 错误码 | 说明 | 是否建议重试 |
|---|---|---:|
| `unauthorized` | 当前角色没有执行该操作的权限 | 否 |
| `invalid_token` | Token 不正确、禁用或已撤销 | 否 |
| `invalid_message` | JSON 或字段校验失败 | 修正消息后 |
| `unknown_device` | Device ID 不存在或与 Token 不匹配 | 否 |
| `rate_limited` | 超过设备数据上传频率限制 | 是 |
| `payload_too_large` | 消息超过最大大小 | 否，缩小消息 |
| `sequence_rejected` | Sequence 不是更新值 | 否，修正 Sequence |
| `server_busy` | 服务端资源暂时不可用 | 是 |

错误格式：

```json
{
  "type": "error",
  "code": "invalid_message",
  "message": "详细错误信息",
  "retryable": false
}
```

## 13. 限制与安全

当前默认限制：

- 单条 WebSocket JSON 消息最大约 `1 MiB`
- 单设备默认每分钟最多约 `60` 条数据消息
- `data_type` 最长 `64` 个字符
- 单次订阅最多 `32` 个数据类型
- Token 最大长度 `512` 个字符
- Device ID 最大长度 `128` 个字符

安全要求：

- 禁止匿名上传
- Device Token 必须绑定 Device ID
- Token 使用安全随机数生成
- SQLite 只保存 Token hash
- 日志中不输出 Token 原文
- 生产环境使用 `wss://`
- 不应通过 URL Query 参数传递 Token
- 设备切换时清理旧订阅和旧 Provider 数据
- 远程服务器断开不能阻塞 Android Hook 或导致模块崩溃

## 14. Android ZhangVirtualEnv 对接说明

Android 侧推荐调用顺序：

```text
连接 WebSocket
    -> auth consumer
    -> 接收 device_list
    -> subscribe device_id
    -> 接收 environment_data
    -> 按 data_type 转换为现有 EnvStateEngine 数据
    -> 通过 ApiClient 写入 Backend
    -> 现有 EnvStateCache / Hook 使用数据
```

协议类型与现有引擎类型的映射：

| 协议类型 | ZhangVirtualEnv 引擎类型 |
|---|---|
| `bluetooth` | `ble` |
| `wifi` | `wifi` |
| `cell` | `cell` |

远程接管应按类型独立进行：

```text
Remote Bluetooth = ON -> 接管 ble
Remote WiFi      = OFF -> 保持本地 wifi
Remote Cell      = ON -> 接管 cell
```

远程类型没有新数据时，不应立即用空对象覆盖本地或上一份有效远程数据。

## 15. 兼容性与扩展

新增数据类型只需要发送新的 `data_type`：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "linux-collector-001",
  "data_type": "gnss",
  "timestamp": 1755745200123,
  "sequence": 1,
  "data": {
    "raw": "...",
    "satellites": []
  }
}
```

服务端核心会执行通用字段校验、缓存和路由，不要求修改数据库表或 WebSocket 核心逻辑。

## 16. 相关文档

- [项目 README](../README.md)
- [协议设计与架构说明](../../ZhangVirtualEnv/docs/remote-environment/protocol.md)
- [ESP32 示例](../esp32/README.md)
