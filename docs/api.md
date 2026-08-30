# RemoteEnvServer API 与协议参考

版本：`v1`（实现版本：`0.1.0`）

本文在保留原有接口说明的基础上，补充 RemoteEnvServer 当前源码中全部 HTTP API、WebSocket 消息、字段约束、请求传入方式、响应格式、状态码和典型调用流程。文档以 `remote_env_server/app.py`、`remote_env_server/models.py`、`remote_env_server/bus.py` 和 `remote_env_server/database.py` 的当前运行实现为准。

> 示例中的 `<host>`、ID、Token、密码和时间戳均为占位值。不要把真实凭据复制到公开文档、日志或版本库。

## 目录

1. [地址、传输和通用约定](#1-地址传输和通用约定)
2. [认证和错误格式](#2-认证和错误格式)
3. [HTTP API 总览](#3-http-api-总览)
4. [健康和管理员 API](#4-健康和管理员-api)
5. [设备 API](#5-设备-api)
6. [Token API](#6-token-api)
7. [统计和最新数据 API](#7-统计和最新数据-api)
8. [WebSocket 协议](#8-websocket-协议)
9. [数据模型和字段字典](#9-数据模型和字段字典)
10. [状态码、错误码和重试](#10-状态码错误码和重试)
11. [完整接入流程](#11-完整接入流程)
12. [反向代理、部署和测试](#12-反向代理部署和测试)
13. [安全检查清单](#13-安全检查清单)
14. [许可证](#14-许可证)

## 1. 地址、传输和通用约定

### 1.1 服务地址

直连开发环境：

```text
HTTP:      http://<host>:<port>
Dashboard: http://<host>:<port>/
WebSocket: ws://<host>:<port>/ws
```

默认端口为 `8000`，默认监听地址为 `0.0.0.0`。生产环境应使用 HTTPS/WSS：

```text
HTTPS:     https://<host>/
WebSocket: wss://<host>/ws
```

目录反代示例：

```text
Dashboard: https://<host>/envser/
HTTP API:  https://<host>/envser/api/...
WebSocket: wss://<host>/envser/ws
```

页面中的管理请求使用相对路径，因此目录地址必须带结尾 `/`。服务收到精确的目录路径 `/envser` 时，会重定向到 `/envser/`。

### 1.2 反向代理路径模式

**代理剥离前缀（推荐）**：

```text
外部 /envser/api/devices -> 后端 /api/devices
外部 /envser/ws          -> 后端 /ws
```

Nginx 使用 `proxy_pass http://127.0.0.1:8000/;`，服务端不设置 `--prefix`。

**代理保留前缀**：

```text
外部 /envser/api/devices -> 后端 /envser/api/devices
外部 /envser/ws          -> 后端 /envser/ws
```

启动时设置：

```bash
uv run python main.py --prefix /envser
```

或者设置环境变量 `REMOTE_ENV_PREFIX=/envser`。中间件会在 HTTP 和 WebSocket 路由匹配前剥离该前缀。

### 1.3 编码、时间和数据规则

- HTTP 请求体和响应体均为 UTF-8 JSON，除首页 HTML 外；
- WebSocket 使用 JSON Text Frame；
- 时间字段使用 Unix epoch 毫秒整数，例如 `1760000000000`；
- 所有时间区间均采用左闭右开 `[start, end)`，即包含 `start`、不包含 `end`；
- 二进制内容必须在 JSON 内编码为 Base64 或 HEX 字符串；
- `data_type` 在新上传/订阅中必须是 8 个 canonical 值；兼容别名只在服务端入口归一化；历史未知类型读取为 `other`；
- `version`、`timestamp`、`sequence` 以及所有标准数字字段必须是 JSON integer/number，不接受字符串数字；
- 服务端按 `data_type` 选择条件 schema，标准字段严格验证，模型配置 `extra="allow"` 保留全部扩展字段；
- `data` 必须是 JSON 对象，不能直接传数组、字符串或 `null`；
- 扩展 Envelope 字段会被允许并随数据保存/转发；认证、订阅、心跳和管理模型则禁止未声明字段（批量接口的设备条目除外，见下文）。

### 1.4 标识符建议

`device_id` 是设备和 Token 绑定的稳定字符串，长度为 1-128 个字符。建议使用不含空格的 ASCII 标识，例如：

```text
collector-office-01
client-android-01
```

服务端对 `device_id` 主要执行长度和非空校验；大小写不会自动统一，调用方应自行保持同一大小写。

## 2. 认证和错误格式

### 2.1 管理员 Cookie

首次设置、登录、健康检查、管理员状态和当前会话查询不要求已登录；其余管理员 HTTP API 需要 Cookie：

```http
Cookie: remote_admin_session=<opaque-session>
```

登录成功后服务端通过 `Set-Cookie` 写入该 Cookie：

- `HttpOnly`；
- `SameSite=Strict`；
- `Path=/`；
- 默认有效期 8 小时；
- 仅当 `REMOTE_ENV_COOKIE_SECURE=1` 时设置 `Secure`。

客户端应使用支持 Cookie 的 HTTP 会话保存登录响应中的 Cookie，不要手工把 Cookie 写入 URL、查询参数或日志。

### 2.2 通用 HTTP 错误

常规错误响应：

```json
{"detail":"错误说明"}
```

FastAPI/Pydantic 字段校验错误通常为：

```json
{
  "detail": [
    {"type":"string_too_short","loc":["body","password"],"msg":"String should have at least 12 characters","input":"x"}
  ]
}
```

业务校验也可能返回对象，例如：

```json
{"detail":{"unknown_device_ids":["collector-missing"]}}
```

### 2.3 WebSocket 错误

WebSocket 错误不是 HTTP 状态码，而是 JSON 消息：

```json
{
  "type":"error",
  "code":"access_denied",
  "message":"client is not authorized for this collector",
  "retryable":false
}
```

字段：

| 字段 | 类型 | 意义 |
|---|---|---|
| `type` | string | 固定为 `error` |
| `code` | string | 机器可判断的错误码 |
| `message` | string | 人类可读的原因 |
| `retryable` | boolean | 是否可以在不修改凭据/请求的情况下退避重试 |

## 3. HTTP API 总览

| 方法 | 路径 | 登录 | 用途 |
|---|---|---:|---|
| `GET` | `/healthz` | 否 | 服务健康和持久化统计 |
| `GET` | `/admin/status` | 否 | 查询是否已设置管理员密码 |
| `POST` | `/admin/setup` | 否（仅首次） | 设置管理员密码 |
| `POST` | `/admin/login` | 否 | 创建管理员会话 Cookie |
| `GET` | `/admin/me` | 否 | 查询当前会话状态 |
| `POST` | `/admin/logout` | 否 | 注销当前会话 |
| `GET` | `/admin/settings` | 是 | 查询 TOTP 设置 |
| `POST` | `/admin/settings/totp/setup` | 是 | 生成 TOTP 密钥和二维码 |
| `POST` | `/admin/settings/totp/enable` | 是 | 校验并启用 TOTP |
| `POST` | `/admin/settings` | 是 | 保存 TOTP 开关和容忍窗口 |
| `POST` | `/admin/password` | 是 | 修改管理员密码 |
| `GET` | `/api/dashboard` | 是 | 查询控制台总览 |
| `GET` | `/api/devices` | 是 | 分页查询全部设备 |
| `POST` | `/api/devices` | 是 | 创建或更新 Collector 设备记录 |
| `GET` | `/api/collectors` | 是 | 分页查询 Collector |
| `GET` | `/api/clients` | 是 | 分页查询 client |
| `POST` | `/api/clients` | 是 | 创建或更新 client 设备记录 |
| `POST` | `/api/devices/batch` | 是 | 批量创建设备及对应 Token |
| `PUT` | `/api/devices/{device_id}` | 是 | 更新设备元数据 |
| `DELETE` | `/api/devices/{device_id}` | 是 | 删除设备、缓存、绑定 Token |
| `GET` | `/api/latest-data` | 是 | 查询最新 Envelope 快照 |
| `GET` | `/api/tokens` | 是 | 分页查询 Token |
| `POST` | `/api/tokens` | 是 | 创建 device 或 consumer Token |
| `POST` | `/api/tokens/{token_id}/note` | 是 | 设置 Token 备注 |
| `POST` | `/api/tokens/{token_id}/enabled` | 是 | 启用/禁用 Token |
| `POST` | `/api/tokens/{token_id}/revoke` | 是 | 撤销 Token |
| `DELETE` | `/api/tokens/{token_id}` | 是 | 删除 Token |
| `POST` | `/api/tokens/batch` | 是 | 批量启用、禁用、删除或授权 |
| `GET` | `/api/tokens/{token_id}/access` | 是 | 查询 Consumer 授权 |
| `POST` | `/api/tokens/{token_id}/access` | 是 | 更新 Consumer 授权 |
| `GET` | `/api/statistics` | 是 | 查询上传/访问时间序列 |
| `WS` | `/ws` | Token | Collector/Consumer 实时通道 |

## 4. 健康和管理员 API

### 4.1 `GET /healthz` - 健康检查

无需 Cookie。

请求：无查询参数、无请求体。

```bash
curl -i http://127.0.0.1:8000/healthz
```

响应 `200`：

```json
{
  "ok": true,
  "stats": {
    "devices": 0,
    "online_devices": 0,
    "latest_data": 0,
    "upload_events": 0,
    "access_events": 0
  }
}
```

`stats` 字段：

| 字段 | 类型 | 意义 |
|---|---|---|
| `devices` | integer | `devices` 表中的设备总数 |
| `online_devices` | integer | 当前在线设备数；超过 20 秒没有活动会被标记离线 |
| `latest_data` | integer | 最新数据表中的设备-数据类型组合数 |
| `upload_events` | integer | 已接受上传事件总数 |
| `access_events` | integer | 实际发送给 Consumer 的访问事件总数 |

该接口可证明 HTTP 服务可响应和数据库可读取，但不能证明 Collector/Consumer 业务链路正常。

### 4.2 `GET /admin/status` - 配置状态

无需登录。

```http
GET /admin/status
```

响应 `200`：

```json
{"configured":true}
```

| 字段 | 类型 | 意义 |
|---|---|---|
| `configured` | boolean | 数据库中是否存在管理员密码配置 |

### 4.3 `POST /admin/setup` - 首次设置密码

只有数据库尚未配置管理员密码时成功。

```http
POST /admin/setup
Content-Type: application/json
```

请求体：

```json
{
  "password":"<at-least-12-characters>",
  "password_confirm":"<same-password>"
}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `password` | string | 是 | 长度 12-256；管理员登录密码 |
| `password_confirm` | string | 是 | 长度 12-256；必须逐字符等于 `password` |

成功 `200`：

```json
{"ok":true}
```

错误：已配置返回 `409`；长度或 JSON 字段错误返回 `422`；两次密码不同返回 `422`。

### 4.4 `POST /admin/login` - 管理员登录

```http
POST /admin/login
Content-Type: application/json
```

请求体：

```json
{
  "password":"<admin-password>",
  "totp_code":"<optional-six-digit-code>"
}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `password` | string | 是 | 长度 12-256；与设置的管理员密码比较 |
| `totp_code` | string/null | 否 | `null` 或恰好 6 位数字；启用 TOTP 时必须提供 |

成功 `200`：

```http
Set-Cookie: remote_admin_session=<opaque-session>; Max-Age=28800; Path=/; HttpOnly; SameSite=Strict
```

```json
{"ok":true}
```

状态码：

| 状态码 | 条件 |
|---:|---|
| `401` | 密码错误或 TOTP 错误 |
| `409` | 尚未完成首次设置 |
| `422` | 字段格式不符合模型约束 |
| `428` | TOTP 已启用但缺少 `totp_code` |
| `429` | 同一客户端 5 分钟内失败登录达到 5 次，或 TOTP 错误后仍在 5 秒冷却期 |

密码错误会计入按客户端 IP 统计的失败次数；成功登录不会自动清除历史失败记录，失败记录只保留 5 分钟。

### 4.5 `GET /admin/me` - 当前会话

无需登录也可调用，用于判断前端是否已登录。

```http
GET /admin/me
```

响应 `200`：

```json
{"authenticated":true,"configured":true}
```

| 字段 | 类型 | 意义 |
|---|---|---|
| `authenticated` | boolean | 当前 Cookie 是否对应未过期管理员会话 |
| `configured` | boolean | 是否已设置管理员密码 |

### 4.6 `POST /admin/logout` - 注销

Cookie 存在时删除对应内存会话，无 Cookie 也返回成功。

```http
POST /admin/logout
Cookie: remote_admin_session=<opaque-session>
```

响应 `200`：

```http
Set-Cookie: remote_admin_session=; expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/
```

```json
{"ok":true}
```

### 4.7 `GET /admin/settings` - 查询 TOTP 设置

需要管理员 Cookie。

```http
GET /admin/settings
Cookie: remote_admin_session=<opaque-session>
```

响应：

```json
{"totp_enabled":false,"totp_tolerance":0}
```

| 字段 | 类型 | 意义 |
|---|---|---|
| `totp_enabled` | boolean | 登录时是否要求 TOTP |
| `totp_tolerance` | integer | TOTP 允许的时间窗口，当前只能为 `0`、`1`、`2`；窗口单位为 30 秒 |

### 4.8 `POST /admin/settings/totp/setup` - 生成 TOTP 配置

需要管理员 Cookie。请求无体。

```http
POST /admin/settings/totp/setup
Cookie: remote_admin_session=<opaque-session>
```

成功响应：

```json
{
  "secret":"<base32-secret>",
  "uri":"otpauth://totp/RemoteEnvServer:admin?secret=<base32-secret>&issuer=RemoteEnvServer",
  "qr":"data:image/png;base64,<png-bytes>"
}
```

| 字段 | 类型 | 意义和使用方法 |
|---|---|---|
| `secret` | string | Base32 密钥；无法扫码时手工录入 Authenticator |
| `uri` | string | 标准 `otpauth://` URI；可交给支持 URI 导入的认证器 |
| `qr` | string | PNG 二维码 Data URI，可直接放入 HTML `<img src>` |

此接口只生成临时配置，不会启用 TOTP。已启用时返回 `409`。

### 4.9 `POST /admin/settings/totp/enable` - 校验并启用 TOTP

```http
POST /admin/settings/totp/enable
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{"secret":"<secret-from-setup>","code":"<six-digit-code>"}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `secret` | string | 是 | 长度 16-64；应使用上一步生成的 Base32 密钥 |
| `code` | string | 是 | 必须为 6 位数字；Authenticator 当前验证码 |

成功：

```json
{"ok":true,"totp_enabled":true}
```

验证码不匹配返回 `422`。启用后登录必须传入六位 TOTP 验证码。

### 4.10 `POST /admin/settings` - 保存 TOTP 开关

```http
POST /admin/settings
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{"totp_enabled":true,"totp_tolerance":1}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `totp_enabled` | boolean | 是 | `true` 启用，`false` 关闭 |
| `totp_tolerance` | integer | 是 | 只能为 `0`、`1` 或 `2`；每个单位为 30 秒 |

成功：

```json
{"ok":true,"totp_enabled":true,"totp_tolerance":1}
```

启用但数据库没有已保存密钥返回 `409`。

### 4.11 `POST /admin/password` - 修改管理员密码

```http
POST /admin/password
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{
  "current_password":"<current-password>",
  "new_password":"<new-password>",
  "confirm_password":"<same-new-password>"
}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `current_password` | string | 是 | 长度 12-256；当前密码 |
| `new_password` | string | 是 | 长度 12-256；新密码 |
| `confirm_password` | string | 是 | 长度 12-256；必须等于新密码 |

成功：`{"ok":true}`。当前密码错误返回 `401`；两次新密码不同、与旧密码相同或字段不合格返回 `422`。

### 4.12 `GET /api/dashboard` - 控制台总览

需要管理员 Cookie。

```http
GET /api/dashboard
Cookie: remote_admin_session=<opaque-session>
```

响应：

```json
{
  "stats": {
    "devices": 1,
    "online_devices": 1,
    "latest_data": 2,
    "upload_events": 7,
    "access_events": 12,
    "messages": 20,
    "data_messages": 7,
    "bytes": 4096,
    "errors": 1
  },
  "devices": [],
  "data_summary": {
    "collector-example": {
      "upload_count":7,
      "total_bytes":2048,
      "last_data_at":1760000000000
    }
  }
}
```

`stats` 包含数据库统计以及 WebSocket 总线运行时指标：`messages`、`data_messages`、`bytes`、`errors`。`devices` 是全部设备的未分页列表，`data_summary` 以 `device_id` 为键。

## 5. 设备 API

### 5.1 设备角色

| 角色 | 数据库存储值 | 创建方式 | 典型用途 |
|---|---|---|---|
| Collector | `collector` | `/api/devices` 或批量接口；也可由 Collector WebSocket 首次认证自动登记 | 上传环境数据 |
| Client | `client` | `/api/clients` 或批量接口；Consumer WebSocket 首次认证自动登记 | 订阅数据 |

注意：`/api/devices` 创建的是 `collector` 记录，`/api/clients` 创建的是 `client` 记录。设备记录和 Token 是两个概念；创建设备记录不会创建 Token。

### 5.2 设备请求字段

创建 `/api/devices`、`/api/clients` 使用：

```json
{
  "device_id":"collector-example",
  "name":"Example Collector",
  "device_type":"generic",
  "capabilities":["wifi","sensor"]
}
```

| 字段 | 类型 | 必填 | 约束、归一化和意义 |
|---|---|---:|---|
| `device_id` | string | 是 | 长度 1-128；设备稳定唯一 ID |
| `name` | string | 是 | 长度 1-128；展示名称 |
| `device_type` | string | 是 | 长度 1-64；设备类型，如 `android`、`esp32`、`generic` |
| `capabilities` | string[] | 否 | 最多 64 项；每项必须是字符串；首尾空白删除、空字符串丢弃、去重后按字典序保存 |

`DeviceUpdateRequest` 禁止额外字段。创建成功：

```json
{"ok":true,"device_id":"collector-example"}
```

创建接口实际使用数据库 `upsert`：同一 `device_id` 已存在时会更新设备元数据，而不是返回资源冲突；若该 ID 已被 Token 占用，仍应保持设备角色和绑定关系一致。

### 5.3 `GET /api/devices` - 查询全部设备

```http
GET /api/devices?q=android&role=collector&page=1&page_size=25
Cookie: remote_admin_session=<opaque-session>
```

查询参数：

| 参数 | 类型 | 默认值 | 传入方式和意义 |
|---|---|---:|---|
| `q` | string | `""` | URL 查询参数；不区分大小写匹配 `device_id`、`name`、`device_type` |
| `role` | string/null | 无 | 仅支持 `collector` 或 `client` 的业务筛选；传入其他值会得到空结果或由框架按字符串处理，不应使用 |
| `page` | integer | `1` | URL 查询参数；小于 1 时响应页码按 1 返回 |
| `page_size` | integer | `25` | URL 查询参数；服务端限制为 1-100，超出范围会被截断到该范围 |

响应键固定为 `devices`：

```json
{
  "devices":[
    {
      "device_id":"collector-example",
      "name":"Example Collector",
      "device_type":"generic",
      "remote":"<client-address>",
      "capabilities":["sensor","wifi"],
      "online":true,
      "last_seen":1760000000000,
      "last_data":1760000000000,
      "data_count":2,
      "last_data_by_type":{"sensor":1760000000000,"wifi":1760000000000},
      "role":"collector",
      "client":false
    }
  ],
  "pagination":{"page":1,"page_size":25,"total":1}
}
```

设备字段见 [9.2](#92-设备对象)。列表查询会先把最近 20 秒没有活动的设备标记为离线。

### 5.4 `GET /api/collectors` 和 `GET /api/clients`

两者参数与分页行为相同，区别仅为固定角色和响应数组键。

```http
GET /api/collectors?q=office&page=1&page_size=15
GET /api/clients?q=android&page=1&page_size=15
```

响应分别为：

```json
{"collectors":[...],"pagination":{"page":1,"page_size":15,"total":1}}
```

```json
{"clients":[...],"pagination":{"page":1,"page_size":15,"total":1}}
```

### 5.5 `POST /api/devices` - 创建/登记 Collector

```http
POST /api/devices
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{
  "device_id":"collector-example",
  "name":"Example Collector",
  "device_type":"generic",
  "capabilities":["wifi","bluetooth"]
}
```

成功 `200`：

```json
{"ok":true,"device_id":"collector-example"}
```

### 5.6 `POST /api/clients` - 创建/登记 Client

请求格式与 `/api/devices` 完全相同，服务端固定把 `role` 保存为 `client`：

```http
POST /api/clients
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{
  "device_id":"client-example",
  "name":"Example Consumer",
  "device_type":"android",
  "capabilities":["environment_data"]
}
```

成功：`{"ok":true,"device_id":"client-example"}`。

### 5.7 `POST /api/devices/batch` - 批量创建设备及 Token

请求体必须是对象，`items` 必须为 1-500 项数组：

```http
POST /api/devices/batch
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{
  "items":[
    {
      "device_id":"collector-example-1",
      "name":"Example Collector 1",
      "device_type":"generic",
      "capabilities":["wifi"],
      "role":"collector"
    },
    {
      "device_id":"client-example-1",
      "name":"Example Client 1",
      "device_type":"android",
      "capabilities":["environment_data"],
      "role":"client"
    }
  ]
}
```

每个条目：

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `device_id` | string | 是 | 去首尾空格后长度 1-128；批次内及数据库/已有 Token 绑定中必须唯一 |
| `name` | string | 否 | 字符串且最多 128；空字符串会归一为 `device_id` |
| `device_type` | string | 是 | 去首尾空格后长度 1-64 |
| `capabilities` | string[] | 否 | 最多 64 个字符串；保留列表内容，不做模型级去重 |
| `role` | string | 是 | 只能为 `collector` 或 `client`；决定生成的 Token kind |

条目中的其他字段目前会被保留到内部归一对象但不影响 Token 创建；客户端不要依赖额外字段。

服务端在第一次写入前完整校验数组类型、数量、角色、格式、批次重复 ID、已存在设备 ID 和已有 Token 绑定。失败不应开始创建。成功响应：

```json
{
  "created":[
    {"id":1,"device_id":"collector-example-1","role":"collector","token":"rev1_<raw-token>"},
    {"id":2,"device_id":"client-example-1","role":"client","token":"rev1_<raw-token>"}
  ],
  "count":2
}
```

当 `role=collector` 时生成 `kind=device` Token；当 `role=client` 时生成 `kind=consumer` Token。Token 原文只在本次响应显示，必须立即安全保存。格式错误返回 `422`，重复或已存在 ID 返回 `409`。

### 5.8 `PUT /api/devices/{device_id}` - 更新设备元数据

路径中的 `device_id` 必须 URL 编码，例如空格应编码为 `%20`。

```http
PUT /api/devices/collector-example
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{
  "name":"Updated Collector",
  "device_type":"generic",
  "capabilities":["wifi","sensor"]
}
```

请求体不包含 `device_id`，也不允许额外字段。成功：

```json
{"ok":true,"device_id":"collector-example"}
```

不存在返回 `404`。该接口不改变设备 ID、角色、Token、在线状态或最新数据。

### 5.9 `DELETE /api/devices/{device_id}` - 删除设备

```http
DELETE /api/devices/collector-example
Cookie: remote_admin_session=<opaque-session>
```

成功：

```json
{"ok":true,"device_id":"collector-example"}
```

删除内容：设备记录、该设备全部最新 Envelope、`device_id` 绑定的 Token，并关闭这些 Token 的当前 WebSocket 会话。不存在的设备当前实现仍返回 `200`，因此客户端如需确认删除前状态，应先查询设备；该行为与 Token 删除不同。

## 6. Token API

### 6.1 Token 类型和格式

| `kind` | 绑定设备 | WebSocket 角色 | 权限 |
|---|---|---|---|
| `device` | 必须绑定 `device_id` | `collector` | 只能以对应设备上传 |
| `consumer` | 创建时可不绑定；首次 Consumer 连接后绑定 | `consumer` | 按授权规则订阅 Collector |

Token 原文格式为：

```text
rev1_<URL-safe-random-value>
```

服务端按 SHA-256 哈希认证，同时当前管理列表返回 `token_value` 供受保护管理页面显示和复制。创建接口返回的 `token` 是原文；调用方不得把 Token 当作可重复生成的密码。

### 6.2 `POST /api/tokens` - 创建 Token

```http
POST /api/tokens
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

创建 Collector Token：

```json
{"kind":"device","device_id":"collector-example","label":"Office Collector"}
```

创建 Consumer Token：

```json
{"kind":"consumer","label":"Analytics Consumer"}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `kind` | string | 是 | 只能为 `device` 或 `consumer` |
| `device_id` | string/null | 条件必填 | `kind=device` 时必须传；Consumer 创建时可省略，首次连接后由服务端绑定 |
| `label` | string | 否 | 默认空字符串，最多 128 字符；管理页面展示名称 |

成功响应：

```json
{
  "id":1,
  "kind":"device",
  "device_id":"collector-example",
  "token":"rev1_<shown-once-token>",
  "fingerprint":"<last-12-chars-of-token>"
}
```

`fingerprint` 当前实现为 Token 原文末 12 个字符，仅用于人工识别；它不是认证凭据。`kind=device` 缺少 `device_id` 返回 `422`。创建 Token 不会自动创建设备记录。

### 6.3 `GET /api/tokens` - 查询 Token

```http
GET /api/tokens?q=office&kind=consumer&page=1&page_size=25
Cookie: remote_admin_session=<opaque-session>
```

查询参数：

| 参数 | 类型 | 默认值 | 传入方式和意义 |
|---|---|---:|---|
| `q` | string | `""` | URL 查询参数；不区分大小写匹配 Token 原文、label、note、device_id 和关联设备名称 |
| `kind` | string/null | 无 | 可选 `device` 或 `consumer`；其他值不会触发类型筛选，不应使用 |
| `page` | integer | `1` | 页码，小于 1 时响应页码为 1 |
| `page_size` | integer | `25` | 服务端限制为 1-100 |

响应：

```json
{
  "tokens":[
    {
      "id":1,
      "kind":"consumer",
      "device_id":null,
      "label":"Analytics Consumer",
      "note":"controlled test",
      "token_value":"rev1_<token>",
      "enabled":true,
      "created_at":1760000000000,
      "last_used_at":1760000001000,
      "client":true,
      "access":{"allow_all":false,"device_ids":["collector-example"]},
      "access_count":12
    }
  ],
  "pagination":{"page":1,"page_size":25,"total":1}
}
```

Token 查询仅管理员可用。`token_value` 是完整 Token 原文，调用方必须把响应当作敏感管理数据处理。

### 6.4 `POST /api/tokens/{token_id}/note` - 设置备注

路径参数 `token_id` 为整数。

```http
POST /api/tokens/1/note
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{"note":"controlled test"}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `note` | string | 否 | 不传时按空字符串处理；服务端最多保存前 500 个字符 |

成功：

```json
{"ok":true,"token_id":1,"note":"controlled test"}
```

JSON 解析失败返回 `400`；`note` 非字符串返回 `422`；Token 不存在返回 `404`。

### 6.5 `POST /api/tokens/{token_id}/enabled` - 启用/禁用

```http
POST /api/tokens/1/enabled
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

```json
{"enabled":false}
```

| 字段 | 类型 | 必填 | 意义 |
|---|---|---:|---|
| `enabled` | boolean | 是 | `true` 允许认证，`false` 禁止认证 |

成功：

```json
{"ok":true,"enabled":false,"closed_sessions":1}
```

禁用会关闭该 Token 的现有 WebSocket 会话，关闭码为 `4001`；启用不会自动重连。Token 不存在返回 `404`。

### 6.6 `POST /api/tokens/{token_id}/revoke` - 撤销

```http
POST /api/tokens/1/revoke
Cookie: remote_admin_session=<opaque-session>
```

无请求体。成功：

```json
{"ok":true}
```

撤销会将 `enabled=false` 并写入 `revoked_at`；之后不能认证，即使再次调用 enabled 接口也不应把撤销记录当作正常轮换。现有会话会被关闭。不存在返回 `404`。

### 6.7 `DELETE /api/tokens/{token_id}` - 删除

```http
DELETE /api/tokens/1
Cookie: remote_admin_session=<opaque-session>
```

成功：`{"ok":true}`。

删除 Token 同时清理 Consumer 授权关联，并关闭绑定会话。不存在返回 `404`。删除 Collector Token 不会删除其设备记录；删除设备则会级联删除该设备绑定的 Token。

### 6.8 `POST /api/tokens/batch` - 批量 Token 操作

```http
POST /api/tokens/batch
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

启用、禁用或删除：

```json
{"ids":[1,"2"],"action":"disable"}
```

批量授权：

```json
{
  "ids":[3,4],
  "action":"authorize",
  "allow_all":false,
  "device_ids":["collector-example"]
}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `ids` | (integer|string)[] | 是 | 1-500 项；服务端逐项转换为整数；所有 ID 必须先存在 |
| `action` | string | 是 | 只能为 `delete`、`enable`、`disable`、`authorize` |
| `allow_all` | boolean | 否 | 仅 `authorize` 使用；默认 `false` |
| `device_ids` | string[] | 否 | 最多 1000 项；仅 `authorize` 使用；指定已存在 Collector ID |

授权时：所有 Token 必须为 `consumer`；`allow_all=true` 时 `device_ids` 必须为空；指定 ID 必须全部是已知 Collector。服务端会先取得并校验全部 Token，再执行操作。成功：

```json
{"ok":true,"count":2,"action":"disable"}
```

ID 无法转为整数返回 `422`；任何 Token 不存在返回 `404`；混合 device/consumer 授权返回 `422`。

### 6.9 `GET /api/tokens/{token_id}/access` - 查询授权

```http
GET /api/tokens/3/access
Cookie: remote_admin_session=<opaque-session>
```

成功：

```json
{"token_id":3,"access":{"allow_all":false,"device_ids":["collector-example"]}}
```

只能查询 Consumer Token。不存在返回 `404`；device Token 返回 `422`。

### 6.10 `POST /api/tokens/{token_id}/access` - 更新授权

```http
POST /api/tokens/3/access
Content-Type: application/json
Cookie: remote_admin_session=<opaque-session>
```

指定设备：

```json
{"allow_all":false,"device_ids":["collector-example","collector-lab"]}
```

授权全部：

```json
{"allow_all":true,"device_ids":[]}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `allow_all` | boolean | 否 | 默认 `false`；为 `true` 时授权所有当前及未来 Collector |
| `device_ids` | string[] | 否 | 默认空数组；去空白、去重、排序；每项必须为已存在 Collector ID |

成功：

```json
{
  "ok":true,
  "token_id":3,
  "access":{"allow_all":false,"device_ids":["collector-example"]}
}
```

规则：新 Consumer 默认 `{ "allow_all": false, "device_ids": [] }`；`allow_all=true` 与非空 `device_ids` 互斥；未知设备返回 `422` 且 detail 包含 `unknown_device_ids`；device Token 返回 `422`。设备列表、订阅、刷新、缓存回放和实时广播都会在服务端重新检查权限。

## 7. 统计和最新数据 API

### 7.1 `GET /api/latest-data` - 最新快照

查询全部设备：

```http
GET /api/latest-data
Cookie: remote_admin_session=<opaque-session>
```

查询单个设备：

```http
GET /api/latest-data?device_id=collector-example
Cookie: remote_admin_session=<opaque-session>
```

| 参数 | 类型 | 必填 | 传入方式和意义 |
|---|---|---:|---|
| `device_id` | string/null | 否 | URL 查询参数；传入时只返回该设备的最新数据 |

响应：

```json
{
  "data":[
    {
      "type":"environment_data",
      "version":1,
      "device_id":"collector-example",
      "data_type":"wifi",
      "timestamp":1760000000000,
      "sequence":7,
      "data":{"networks":[]}
    }
  ]
}
```

每个设备和 `data_type` 只保留一份最新 Envelope，不是历史明细查询。

### 7.2 `GET /api/statistics` - 上传/访问统计

```http
GET /api/statistics?start=1760000000000&end=1760086400000&bucket=60000
Cookie: remote_admin_session=<opaque-session>
```

| 参数 | 类型 | 默认值 | 约束和意义 |
|---|---|---:|---|
| `start` | integer | `0` | Unix epoch 毫秒；范围起点，必须 `>=0` |
| `end` | integer/null | 当前时间+1ms | Unix epoch 毫秒；未传时取服务当前时间+1 |
| `bucket` | integer | `60000` | requested minimum aggregation interval; server rounds up to a minute-aligned interval when the range would exceed 10,000 buckets |

`end` 必须大于 `start`，查询范围不能超过 366 天，否则 `422`。

响应：

```json
{
  "start":1760000000000,
  "end":1760086400000,
  "bucket_ms":60000,
  "uploads":{
    "collector-example":[
      {"bucket":1760000000000,"count":2}
    ]
  },
  "accesses":{
    "collector-example":[
      {"bucket":1760000000000,"count":2}
    ]
  }
}
```

| 字段 | 类型 | 意义 |
|---|---|---|
| `start` | integer | 实际查询起点 |
| `end` | integer | 实际查询终点（不包含） |
| `bucket_ms` | integer | actual aggregation interval, at least `60000`; may be larger for long ranges |
| `uploads` | object | 以 Collector `device_id` 为键的上传事件序列 |
| `accesses` | object | 以 Collector `device_id` 为键的 Consumer 实际发送事件序列 |
| `bucket` | integer | 分钟桶起点的 epoch 毫秒 |
| `count` | integer | 该桶内事件数 |

上传事件在服务成功校验并保存 Environment Envelope 时记录；访问事件在缓存回放或实时广播实际发送给 Consumer 时记录。没有事件的时间桶不会返回，客户端绘图应自行补零。服务端最多返回约 10,000 个桶；当请求范围较长时，`bucket_ms` 会自动提升并必须按响应值绘图，不得假设固定 1 分钟。

## 8. WebSocket 协议

`WEBSOCKET /ws`（代码路由装饰器对应的 WebSocket 端点）

### 8.1 连接和第一帧

连接：

```text
ws://<host>:8000/ws
wss://<host>/envser/ws
```

服务接受连接后，客户端必须发送第一条 Text Frame，且必须是 `auth` JSON。未认证前不能发送订阅、上传或心跳业务消息。

服务成功认证后按顺序发送：

1. `auth_result`；
2. 当前会话可见的 `device_list`。

客户端库示例（Python）：

```python
import json
from websocket import create_connection

ws = create_connection("ws://127.0.0.1:8000/ws")
ws.send(json.dumps(auth_message, separators=(",", ":")))
print(ws.recv())  # auth_result
print(ws.recv())  # device_list
```

### 8.2 `auth` - Collector 认证

```json
{
  "type":"auth",
  "role":"collector",
  "token":"rev1_<device-token>",
  "device_id":"collector-example",
  "device":{
    "name":"Example Collector",
    "device_type":"generic",
    "capabilities":["wifi"]
  }
}
```

字段：

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `type` | string | 是 | 必须为 `auth` |
| `role` | string | 是 | 必须为 `collector` |
| `token` | string | 是 | 长度 1-512；必须是启用且未撤销的 `device` Token |
| `device_id` | string | 是 | 长度 1-128；必须与 Token 绑定的 ID 完全一致 |
| `device` | object | 是 | 必须包含 `name`、`device_type`、`capabilities` |

`device` 对象字段与设备注册字段相同。认证成功后服务会更新设备在线状态、远端地址和元数据。缺少设备元数据返回 `invalid_message`；Token/ID 不匹配返回 `invalid_token`。

### 8.3 `auth` - Consumer 认证

```json
{
  "type":"auth",
  "role":"consumer",
  "token":"rev1_<consumer-token>",
  "device_id":"client-example",
  "device":{
    "name":"Example Consumer",
    "device_type":"android",
    "capabilities":["environment_data"]
  }
}
```

`device_id` 和 `device` 都可以省略：

- 省略 `device_id` 时使用 `consumer-<token_id>`；
- 省略 `device` 时使用默认名称 `Consumer <token_id>`、类型 `consumer`、空能力列表；
- Consumer Token 第一次成功连接后会绑定实际 `device_id`；
- 后续连接若使用不同 ID，返回 `device_identity_conflict`，不会覆盖原绑定；
- `role=consumer` 必须使用 `kind=consumer` Token。

认证字段仍受 `AuthMessage` 约束：禁止未知字段，Token 长度 1-512，ID 长度 1-128。

### 8.4 `auth_result` - 认证结果

成功：

```json
{"type":"auth_result","success":true,"role":"consumer","server_time":1760000000000}
```

| 字段 | 类型 | 意义 |
|---|---|---|
| `type` | string | 固定 `auth_result` |
| `success` | boolean | 成功时为 `true` |
| `role` | string | 服务识别的 `consumer` 或 `collector` |
| `server_time` | integer | 服务端当前 epoch 毫秒 |

失败不会发送成功的 `auth_result`，而是发送 WebSocket `error`；服务端随后结束未认证处理。

### 8.5 `device_list` - 可见设备列表

```json
{
  "type":"device_list",
  "devices":[
    {
      "device_id":"collector-example",
      "name":"Example Collector",
      "device_type":"generic",
      "online":true,
      "role":"collector"
    }
  ]
}
```

Collector 会话收到全部设备列表；Consumer 只收到授权的 `role=collector`。管理员修改授权、连接状态变化时，服务可能主动再次发送 `device_list`。Consumer 不应把本地旧列表视为授权依据。

### 8.6 `subscribe`、`refresh` 和 `unsubscribe`

订阅或刷新：

```json
{
  "type":"subscribe",
  "device_id":"collector-example",
  "data_types":["wifi","bluetooth"]
}
```

```json
{
  "type":"refresh",
  "device_id":"collector-example",
  "data_types":["wifi"]
}
```

取消：

```json
{
  "type":"unsubscribe",
  "device_id":"collector-example",
  "data_types":["wifi"]
}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `type` | string | 是 | 只能为 `subscribe`、`refresh`、`unsubscribe` |
| `device_id` | string | 是 | 长度 1-128；目标 Collector ID |
| `data_types` | string[] | 否 | 最多 32 项；每项必须为 8 个 canonical 值，兼容别名会归一化、去重并保留首次顺序 |

`subscribe` 和 `refresh` 都会登记/更新该设备订阅的数据类型并回放最新数据：`subscribe` 回放消息带 `cached=true`，`refresh` 回放消息带 `cached=false` 且 `refresh=true`。这里的 `refresh` 只是服务端缓存回放，不会要求 Collector 立即重新采样；客户端应将其视为 replay。

成功响应：

```json
{"type":"subscription_result","success":true,"device_id":"collector-example","data_types":["bluetooth","wifi"]}
```

只有 Consumer 可订阅。未授权返回：

```json
{"type":"error","code":"access_denied","message":"client is not authorized for this collector","retryable":false}
```

每个会话最多订阅 500 个不同 `device_id`；对已存在设备重复订阅不会增加订阅数量。超限返回 `subscription_limit`。

### 8.7 `environment_data` - Collector 上传

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-example",
  "data_type":"wifi",
  "timestamp":1760000000000,
  "sequence":7,
  "data":{
    "networks":[
      {
        "ssid":"test-network",
        "bssid":"02:00:00:00:00:01",
        "signal_dbm":-42,
        "raw":"<base64>",
        "rawHex":"020000000001",
        "rawLength":6
      }
    ]
  }
}
```

| 字段 | 类型 | 必填 | 约束和意义 |
|---|---|---:|---|
| `type` | string | 是 | 应为 `environment_data`；模型默认值为该值，但上传消息应明确传入 |
| `version` | integer | 是 | 当前只能为 `1` |
| `device_id` | string | 是 | 长度 1-128；必须等于当前 Collector 会话 ID |
| `data_type` | string | 是 | 8 个 canonical 值；兼容别名在入口归一化 |
| `timestamp` | integer | 是 | 必须大于 0；数据采集时间，epoch 毫秒 |
| `sequence` | integer | 是 | 必须 `>=0`；建议直接使用发送时的 Unix epoch 毫秒时间戳；对同一 `device_id + data_type` 必须严格递增，不能因进程重启、断线重连或重新上传而重置为 `0` |
| `data` | object | 是 | canonical 类型对应的条件 schema；标准字段强类型验证，未知扩展字段保留 |
| 其他字段 | 任意 JSON 值 | 否 | 因 Envelope `extra=allow` 被保留，并随 Envelope 保存/转发 |

服务端处理顺序：校验上传者角色、按设备限流、校验 Envelope 与条件 data schema、校验设备身份、按 canonical `(device_id, data_type)` 比较包括历史别名在内的最新序列号、保存最新数据和上传事件、返回 `data_result`、异步广播给符合权限和数据类型订阅的 Consumer。

当前每个设备上传速率默认最多 60 次/60 秒；超过返回 `rate_limited`。单条 WebSocket Text Frame UTF-8 编码后最大 1 MiB；超出返回 `payload_too_large`。

### 8.8 `data_result` - 上传确认

Collector 上传成功后收到：

```json
{
  "type":"data_result",
  "success":true,
  "device_id":"collector-example",
  "data_type":"wifi",
  "sequence":7
}
```

| 字段 | 类型 | 意义 |
|---|---|---|
| `type` | string | 固定 `data_result` |
| `success` | boolean | 服务已接受并保存 |
| `device_id` | string | 接受的数据设备 ID |
| `data_type` | string | 归一化后的数据类型 |
| `sequence` | integer | 接受的序列号 |

只有服务成功保存后才代表上传事件成立；收到 ACK/结果后再推进客户端发送窗口。

### 8.9 Consumer 接收的 Envelope

实时广播示例：

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-example",
  "data_type":"wifi",
  "timestamp":1760000000000,
  "sequence":7,
  "data":{"networks":[]},
  "cached":false
}
```

缓存回放会在 Envelope 外层添加：

```json
{"cached":true}
```

`refresh` 回放会添加：

```json
{"cached":false,"refresh":true}
```

原始 `data` 和 Envelope 扩展字段不得被客户端按固定字段白名单丢弃。每次实际发送给 Consumer 都会记录一个访问事件。

### 8.10 `heartbeat` 和 `ping`

应用层 heartbeat：

```json
{"type":"heartbeat","timestamp":1760000000000}
```

响应：

```json
{"type":"pong","timestamp":1760000000000,"server_time":1760000000001}
```

`timestamp` 必须为大于 0 的整数，额外字段会被拒绝。Heartbeat 会更新会话设备在线状态并触发设备列表广播。

轻量 ping：

```json
{"type":"ping"}
```

响应：

```json
{"type":"pong","server_time":1760000000001}
```

Consumer 收到 ping 后服务还会为当前订阅重新进行权限检查并发送最新缓存；Collector 仅更新在线状态。客户端建议使用固定间隔和退避策略，不要用高频连接代替心跳。

### 8.11 WebSocket 资源上限和关闭码

当前 `RemoteBus` 默认值：

| 限制 | 默认值 |
|---|---:|
| 单消息 UTF-8 字节数 | `1,048,576`（1 MiB） |
| 全局认证会话数 | `500` |
| 单会话订阅设备数 | `500` |
| 单会话待发送异步任务数 | `100` |
| 单设备上传速率 | `60` 条/60 秒 |
| 单次订阅数据类型数 | `32` |

关闭码：

| 关闭码 | 意义 |
|---:|---|
| `4001` | Token 被禁用、撤销、删除或绑定设备删除 |
| `4002` | Consumer 发送过慢，待发送队列达到上限 |
| `4003` | 全局连接数达到上限 |

## 9. 数据模型和字段字典

### 9.1 `DeviceRegistration`

用于 WebSocket `auth.device`：

```json
{
  "name":"Example Collector",
  "device_type":"generic",
  "capabilities":["wifi","sensor"]
}
```

- `name`：必填字符串，1-128 字符；
- `device_type`：必填字符串，1-64 字符；
- `capabilities`：字符串数组，最多 64；每项去首尾空白、忽略空值、转小写、去重、排序；
- 不允许额外字段。

### 9.2 设备对象

设备查询对象字段：

| 字段 | 类型 | 意义 |
|---|---|---|
| `device_id` | string | 稳定设备 ID |
| `name` | string | 展示名称 |
| `device_type` | string | 设备类型 |
| `remote` | string | 最近一次连接的远端地址字符串 |
| `capabilities` | string[] | 设备能力 |
| `online` | boolean | 最近活动窗口推导的在线状态 |
| `last_seen` | integer/null | 最近连接/心跳活动时间，epoch 毫秒 |
| `last_data` | integer/null | 最近数据 Envelope 的采集时间戳 |
| `data_count` | integer | 当前最新数据类型数量，不是历史上传次数 |
| `last_data_by_type` | object | `data_type` 到最近采集时间戳的映射 |
| `role` | `collector`/`client` | 设备角色 |
| `client` | boolean | `role == "client"` 的兼容布尔字段 |

### 9.3 Environment Envelope

`data_type` 的正式协议值严格限定为 8 个：`wifi`、`bluetooth`、`cell`、`gps`、`gnss`、`sensor`、`environment`、`other`。新客户端不得创建同义类型名。服务端在上传入口接受下表历史别名并立即归一化；数据库历史行不改写，读取时通过 `data_type_normalized` 提供显示/路由类型。

| 历史上传值 | canonical 类型 | 新上传状态 |
|---|---|---|
| `ble`、`bluetooth_data` | `bluetooth` | 兼容接受，建议迁移 |
| `cellular` | `cell` | 兼容接受，建议迁移 |
| `gnss.route`、`gps.route` | `gnss`、`gps` | 兼容接受，建议迁移 |
| `sensor.<name>` | `sensor` | 兼容接受；具体类型放入 `sensor`/`sensor_type` |
| 历史 `sim`、`battery` 或其他未知历史值 | `other`（仅读取显示） | 新上传拒绝 |

最小合法 Envelope：

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-example",
  "data_type":"sensor",
  "timestamp":1760000000000,
  "sequence":1760000000000,
  "data":{"sensor_type":"temperature","unit":"degC","value":23.5}
}
```

| 字段 | JSON 类型 | 必填 | 格式/范围 | 说明 |
|---|---|---:|---|---|
| `type` | string | 是 | `environment_data` | WebSocket 上传消息类型 |
| `version` | integer | 否 | 当前只能为 `1` | v1 Envelope |
| `device_id` | string | 是 | 1-128 字符 | 必须与 Collector Token 绑定设备一致 |
| `data_type` | string | 是 | 8 个 canonical 值；兼容入口别名见上表 | 服务端保存/ACK 使用 canonical 值 |
| `timestamp` | integer | 是 | `>0`；Unix epoch milliseconds | 数据采集时间 |
| `sequence` | integer | 是 | `>=0`；同 `(device_id, canonical data_type)` 严格递增 | 消息版本/顺序；不得重启归零 |
| `data` | object | 是 | JSON object，可为空 | 条件 schema 验证，未知字段保留 |

`data_type` 合法的新值只有上述 8 个；`ble` 等别名只用于兼容旧客户端，不应写入新文档或新客户端代码。

### 9.4 `sequence` 序列号规则（强制接入约定）

`sequence` 用于拒绝重复、回退和乱序上传。推荐规则如下：

1. 使用发送时的 Unix epoch 毫秒整数，通常直接取 `now_ms()`；
2. 对同一 `device_id + data_type`，后发消息的 `sequence` 必须严格大于上一条已接受消息；
3. 同一毫秒内生成多条消息时使用 `max(unix_epoch_milliseconds(), last_sequence + 1)`；
4. Collector 必须持久化最后序列号，或维护跨进程、跨重连的单调计数器；进程重启、断线重连和重新上传都不能重置为 `0`；
5. 不同 `data_type` 可以分别维护序列号；
6. `timestamp` 是数据采集时间，`sequence` 是消息版本/上传顺序，二者语义不同；
7. 当前服务端只比较缓存中的同一 `device_id + data_type`，不提供跨类型全局序列号；服务端缓存删除后也不会保留历史序列号。

推荐生成逻辑：

```text
last = load_persisted_sequence(device_id, data_type) or 0
sequence = max(unix_epoch_milliseconds(), last + 1)
save_persisted_sequence(device_id, data_type, sequence)
send(environment_envelope(sequence=sequence, ...))
```

例如上一次 `wifi` 的 `sequence` 为 `1760000000000`，重启后即使系统时间仍返回该值，也必须发送 `1760000000001` 或更大值。发送 `0`、相同值或更小值会收到：

```json
{"type":"error","code":"sequence_rejected","message":"sequence is not newer","retryable":true}
```

### 9.5 `data` 对象总则

`data` 必须是 JSON object。服务端按 canonical `data_type` 选择条件 Pydantic schema：标准字段固定类型、格式、范围和单位；所有模型允许并保留未知扩展字段。标准字段同名时按标准定义验证，不能借助扩展字段规则绕过验证。

| 约定 | 格式 |
|---|---|
| 无值 | 使用 `null`；空集合使用 `[]` |
| 时间 | JSON integer，Unix epoch milliseconds |
| 数值 | JSON `integer` 或 `number`；禁止 `"-42"`、`"23.5"` 等字符串数字 |
| 二进制 Base64 | JSON string，标准 Base64 原始 bytes；不是 HEX、普通文本或 Data URI |
| 二进制 HEX | JSON string，只允许 `[0-9A-Fa-f]`，长度必须为偶数，不带 `0x` |
| MAC | `XX:XX:XX:XX:XX:XX` 冒号分隔格式 |
| 扩展 | 推荐小写 snake_case；扩展字段不得改变标准字段语义 |

### 9.6 WiFi：`data_type = "wifi"`

```json
{
  "scan_started_at":1760000000000,
  "scan_finished_at":1760000000123,
  "interface":"wlan0",
  "networks":[
    {
      "ssid":"test-network",
      "bssid":"02:00:00:00:00:01",
      "rssi":-42,
      "frequency_mhz":2412,
      "channel":1,
      "security":["WPA2-PSK"],
      "hidden":false,
      "timestamp":1760000000100
    }
  ]
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `scan_started_at`/`scan_finished_at` | integer | 扫描窗口起止时间，epoch 毫秒 |
| `interface` | string | 扫描接口名，如 `wlan0` |
| `is_connected` | boolean | 当前是否已连接到 Wi-Fi；`false` 时不要求连接详情 |
| `gateway` | string | 条件必填；`is_connected=true` 时为当前连接网络的默认网关，必须是 IPv4/IPv6 字符串 |
| `dns_servers` | string[] | 条件必填；`is_connected=true` 时至少包含一个 IPv4/IPv6 DNS 服务器地址 |
| `ip_address` | string | 条件必填；`is_connected=true` 时为当前 Wi-Fi 接口 IPv4/IPv6 地址 |
| `networks` | object[] | AP 列表；无结果传 `[]` |
| `ssid` | string/null | 网络名称；隐藏网络可为 `null` 或空字符串，项目内应统一 |
| `bssid` | string | AP MAC 地址，推荐冒号分隔十六进制 |
| `rssi` | number | 接收信号强度，dBm，如 `-42` |
| `frequency_mhz` | integer | 频率 MHz，如 `2412`、`5180` |
| `channel` | integer | WiFi 信道号 |
| `security` | string[] | 如 `OPEN`、`WPA2-PSK`、`WPA3-SAE` |
| `hidden` | boolean | 是否隐藏 SSID |
| `timestamp` | integer | 单条 AP 记录的采集时间，epoch 毫秒 |

当 `is_connected=true` 时，`gateway`、`dns_servers` 和 `ip_address` 必须同时提供；当 `is_connected=false` 或省略时，不应伪造连接详情。可扩展 `channel_width_mhz`、`standard`、`vendor_oui` 等字段。服务端不重新计算或验证 BSSID、频率和信号值。

已连接 Wi-Fi 示例：

```json
{
  "is_connected": true,
  "gateway": "192.168.1.1",
  "dns_servers": ["192.168.1.1", "1.1.1.1"],
  "ip_address": "192.168.1.20",
  "networks": []
}
```

以上地址字段均为 JSON string，内容必须是合法 IPv4 或 IPv6 地址；`dns_servers` 是 DNS 地址数组，不是逗号分隔字符串。

### 9.7 Bluetooth：`data_type = "bluetooth"`

```json
{
  "scan_started_at":1760000000000,
  "scan_finished_at":1760000000200,
  "technology":"ble",
  "devices":[
    {
      "address":"02:00:00:00:00:02",
      "address_type":"random",
      "name":"Beacon-01",
      "rssi":-61,
      "tx_power":-4,
      "manufacturer_id":76,
      "manufacturer_data":"<base64>",
      "service_uuids":["0000180f-0000-1000-8000-00805f9b34fb"],
      "service_data":{"0000180f-0000-1000-8000-00805f9b34fb":"<base64>"},
      "raw":"<base64>",
      "rawHex":"020000000002",
      "rawLength":6,
      "timestamp":1760000000150
    }
  ]
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `scan_started_at`/`scan_finished_at` | integer | 扫描窗口起止时间，epoch 毫秒 |
| `technology` | string | 推荐 `ble` 或 `bluetooth_classic` |
| `is_enabled` | boolean | 本机 Bluetooth 适配器是否已开启；不代表某个远端设备已连接 |
| `devices` | object[] | 发现设备列表；无结果传 `[]` |
| `address` | string/null | 设备 MAC 或稳定匿名地址 |
| `address_type` | string | BLE 地址类型，如 `public`、`random`、`static_random` |
| `name` | string/null | 广播名称/设备名称 |
| `is_connected` | boolean/null | 该具体 Bluetooth 设备当前是否已连接 |
| `is_paired` | boolean/null | 该具体 Bluetooth 设备当前是否已配对/绑定 |
| `rssi` | number | 接收信号强度，dBm |
| `tx_power` | number/null | 广播声明的发射功率，dBm |
| `manufacturer_id` | integer/null | Bluetooth SIG 公司标识 |
| `manufacturer_data` | string | 厂商数据，Base64 |
| `service_uuids` | string[] | 服务 UUID |
| `service_data` | object | UUID 到 Base64 数据的映射 |
| `raw`/`rawHex`/`rawLength` | string/string/integer | 原始字节、HEX 和解码长度 |
| `timestamp` | integer | 单条发现记录时间，epoch 毫秒 |

经典 Bluetooth 和 BLE 可共用上述结构；通过 `technology` 区分。`rssi`、`tx_power` 和 `manufacturer_id` 必须传数值而不是带单位的字符串。若同时传原始字节和解析字段，解析字段应与原始字节一致；服务端只透传，不负责二者一致性验证。

`is_enabled` 表示本机 Bluetooth 适配器状态；`devices[].is_connected` 和 `devices[].is_paired` 表示具体远端设备状态，三者语义不同。BLE 扫描结果通常只能可靠提供发现信息，无法据此推断已配对或已连接状态；不能获得状态时省略字段或传 `null`。

### 9.8 蜂窝基站：`data_type = "cell"`

```json
{
  "observed_at":1760000000000,
  "network_type":"LTE",
  "sim_slot":0,
  "registered":true,
  "serving":{
    "radio":"LTE","mcc":460,"mnc":"01","tac":12345,"cid":268435457,
    "pci":101,"arfcn":1650,"rssi":-82,"rsrp":-95,"rsrq":-12,"asu":35
  },
  "neighbors":[
    {"radio":"LTE","mcc":460,"mnc":"01","tac":12345,"cid":268435458,
     "pci":102,"arfcn":1650,"rssi":-90,"rsrp":-104,"rsrq":-15}
  ]
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `observed_at` | integer | 观测时间，epoch 毫秒 |
| `network_type` | string | `GSM`、`WCDMA`、`LTE` 或 `NR` |
| `sim_slot` | integer | SIM 卡槽，通常从 `0` 开始 |
| `is_connected` | boolean/null | 当前是否已连接/驻留蜂窝网络；无法判断时省略或传 `null` |
| `registered` | boolean | 是否注册到移动网络 |
| `serving` | object | 当前服务小区 |
| `neighbors` | object[] | 邻区列表；无结果传 `[]` |
| `radio` | string | 该小区无线制式 |
| `mcc` | integer/string | Mobile Country Code，通常 3 位；需保留前导零时用 string |
| `mnc` | integer/string | Mobile Network Code；需保留前导零时用 string |
| `lac` | integer | GSM/WCDMA 的 Location Area Code |
| `tac` | integer | LTE/NR 的 Tracking Area Code |
| `cid` | integer | Cell ID；LTE/NR 可能较大，不能截断 |
| `pci` | integer | LTE/NR Physical Cell ID |
| `arfcn` | integer | 频道号 |
| `rssi` | number | RSSI；项目内统一单位，推荐 dBm |
| `rsrp` | number | LTE/NR Reference Signal Received Power，通常 dBm |
| `rsrq` | number | LTE/NR Reference Signal Received Quality，通常 dB |
| `asu` | number | Android/平台 ASU 值，不等同于 dBm |

GSM/WCDMA 通常使用 `lac + cid`，LTE 使用 `tac + cid + pci + rsrp`，NR 可增加 `nci`、`nrarfcn`、`ss_rsrp`、`ss_rsrq`、`ss_sinr`。未知 MCC/MNC/LAC/TAC/CID 应使用 `null` 或省略，不要统一填 `0`，避免与真实标识混淆。

`registered` 保留原有是否注册到移动网络的语义；`is_connected` 表示当前是否存在可用的蜂窝连接/驻留状态，客户端无法区分时可以只提供 `registered`。

### 9.9 GNSS：`data_type = "gnss"`

GNSS 表示卫星级观测；已计算出的定位结果使用 [9.10 GPS](#910-gps-data_type--gps)。

```json
{"fix_at":1760000000000,"constellation":"gps","satellites":[{"type":"gps","svid":12,"azimuth_deg":123.4,"elevation_deg":45.6,"frequency_mhz":1575.42,"snr_db":35.5,"almanac":true,"ephemeris":true,"used":true}]}
```

| 字段 | JSON 类型 | 必填 | 单位/范围 | 说明 |
|---|---|---:|---|---|
| `fix_at` | integer | 否 | epoch milliseconds | 观测时间 |
| `constellation` | string | 否 | - | 汇总星座；卫星明细使用 `type` |
| `satellites` | object[] | 否 | 无结果使用 `[]` | 卫星级观测列表 |
| `satellites[].type` | string | 是 | `gps`/`glonass`/`galileo`/`beidou`/`qzss`/`navic`/`sbas`/`unknown` | 星座类型 |
| `satellites[].svid` | integer | 是 | `>=0` | 卫星编号 |
| `satellites[].azimuth_deg` | number | 否 | degree，`0..＜360` | 方位角 |
| `satellites[].elevation_deg` | number | 否 | degree，`0..90` | 高度角 |
| `satellites[].frequency_mhz` | number | 否 | MHz，`>0` | 载波频率 |
| `satellites[].snr_db` | number | 否 | dB | 信噪比 |
| `satellites[].almanac` | boolean | 否 | - | 是否有历书 |
| `satellites[].ephemeris` | boolean | 否 | - | 是否有星历 |
| `satellites[].used` | boolean | 否 | - | 是否参与当前定位解算 |

### 9.10 GPS：`data_type = "gps"`

GPS 表示已经计算出的 Location Fix 或轨迹点；GNSS 卫星状态另见 9.9。

```json
{"fix_at":1760000000000,"provider":"gps","latitude":39.9042,"longitude":116.4074,"altitude_m":43.2,"accuracy_m":5.8,"speed_mps":1.2,"bearing_deg":90.0,"satellites":18,"fix_quality":"3d","mocked":false}
```

| 字段 | JSON 类型 | 必填 | 单位/范围 | 说明 |
|---|---|---:|---|---|
| `fix_at` | integer | 否 | epoch milliseconds | 定位解时间 |
| `provider` | string | 否 | 平台 provider 名称 | 例如 `gps` |
| `latitude` | number | 否 | degree，`-90..90` | 纬度 |
| `longitude` | number | 否 | degree，`-180..180` | 经度 |
| `altitude_m` | number | 否 | m | 海拔 |
| `accuracy_m` | number | 否 | m，`>=0` | 水平精度 |
| `speed_mps` | number | 否 | m/s，`>=0` | 速度 |
| `bearing_deg` | number | 否 | degree，`0..＜360` | 航向 |
| `satellites` | integer | 否 | `>=0` | 使用/观测卫星数，具体含义由客户端说明 |
| `fix_quality` | string | 否 | 扩展枚举 | 定位质量 |
| `mocked` | boolean | 否 | - | 是否模拟位置 |
| `points` | object[] | 否 | GPSPoint | 轨迹点数组；无结果使用 `[]` |

### 9.11 传感器：`data_type = "sensor"`

三轴传感器：

```json
{"sensor":"accelerometer","unit":"m/s2","sampling_hz":50.0,"samples":[
  {"timestamp":1760000000000,"x":0.01,"y":9.80,"z":0.12}
]}
```

环境传感器：

```json
{"readings":[
  {"timestamp":1760000000000,"sensor":"temperature","value":23.5,"unit":"degC"},
  {"timestamp":1760000000000,"sensor":"humidity","value":45.2,"unit":"percent"}
]}
```

建议为每种传感器使用稳定类型，如 `sensor.accelerometer`、`sensor.gyroscope`、`sensor.temperature`。采样时间使用 epoch 毫秒；数值使用 JSON number；单位必须明确，例如 `m/s2`、`rad/s`、`degC`、`percent`、`hPa`、`lux`；同一字段不能无标识地切换单位。

### 9.12 Environment：`data_type = "environment"`

Environment 用于 IoT 环境监测，不是 Sensor 的别名。标准字段采用 `readings` 对象；每个 reading 的 `value` 是 JSON number，`unit` 必须使用固定枚举。

```json
{"timestamp":1760000000000,"readings":{"temperature":{"value":25.4,"unit":"degC"},"humidity":{"value":62.1,"unit":"percent"},"pressure":{"value":1013.25,"unit":"hPa"},"co2":{"value":650,"unit":"ppm"},"pm2_5":{"value":12.3,"unit":"ug/m3"},"illuminance":{"value":180,"unit":"lux"}}}
```

| reading key | unit | 说明 |
|---|---|---|
| `temperature` | `degC` | 温度 |
| `humidity` | `percent` | 相对湿度 |
| `pressure` | `hPa` | 气压 |
| `co2` | `ppm` | 二氧化碳 |
| `pm1`、`pm2_5`、`pm10` | `ug/m3` | 颗粒物 |
| `illuminance` | `lux` | 照度 |
| `noise` | `dBA` | A 计权噪声 |

允许使用 `custom_*`、`vendor_*` 扩展 reading，但标准 key 的单位不可替换。

### 9.13 Other：`data_type = "other"`

用于无法归入 Wi-Fi、Bluetooth、Cell、GPS、GNSS、Sensor 或 Environment 的数据。仍要求 `data` 是 JSON object，并允许扩展字段；例如图像元数据或厂商专有载荷可以放在这里。敏感内容和二进制内容仍必须遵循 Base64/HEX 规则。

### 9.14 历史数据与扩展字段

历史数据库行不会被迁移或删除。`GET /api/latest-data` 保留原始 `data_type`，并增加 `data_type_normalized` 供 Dashboard 和客户端路由；未知历史类型显示为 `other`。新客户端必须使用 canonical 类型，不能创建新的同义名称。

### 9.15 Token 对象

见 [6.3](#63-get-apitokens-查询-token)。`created_at` 和 `last_used_at` 为 epoch 毫秒；`last_used_at` 在成功 WebSocket 认证时更新。

### 9.16 分页对象

```json
{"page":1,"page_size":25,"total":100}
```

`page` 为最终使用的最小值 1；`page_size` 为最终使用的 1-100 范围值；`total` 为筛选条件下的总记录数，不是当前页长度。

## 10. 状态码、错误码和重试

### 10.1 常见 HTTP 状态码

| 状态码 | 含义 | 客户端处理 |
|---:|---|---|
| `200` | 成功 | 读取响应业务结果 |
| `307` | 目录无斜杠重定向 | 跟随到带 `/` 地址 |
| `400` | 请求体不是合法 JSON（当前 Token note 接口明确使用） | 修正 JSON |
| `401` | 未登录、密码错误或凭据无效 | 重新登录或修正凭据 |
| `404` | Token 资源不存在或更新设备不存在 | 重新查询资源状态 |
| `409` | 当前状态冲突，如重复初始化、已启用 TOTP | 修正状态后重试 |
| `422` | 字段格式或业务约束错误 | 根据 `detail` 修正请求，不要盲目重试 |
| `428` | 需要 TOTP 验证 | 补充六位验证码 |
| `429` | 登录/TOTP/速率限制 | 等待 Retry 冷却并退避 |
| `5xx` | 服务端或代理故障 | 记录请求并指数退避；不能当作业务拒绝 |

### 10.2 WebSocket 错误码

| 错误码 | `retryable` | 典型原因 |
|---|---:|---|
| `invalid_message` | `false`（认证/字段错误）或 `true`（未知消息类型） | JSON、字段或消息类型错误 |
| `unauthorized` | `false` | 角色无权执行上传/订阅，或角色非法 |
| `invalid_token` | `false` | Token 不存在、禁用、撤销、kind 不匹配或 Collector ID 不匹配 |
| `device_identity_conflict` | `false` | Consumer Token 已绑定其他 client ID |
| `payload_too_large` | `false` | Text Frame 大于 1 MiB |
| `connection_limit` | `false` | 全局会话已满；随后关闭 `4003` |
| `rate_limited` | `true` | Collector 上传超过 60/分钟 |
| `unknown_device` | `false` | 上传 Envelope 的 `device_id` 与认证会话不一致 |
| `sequence_rejected` | `true` | 序列号不大于当前缓存序列号 |
| `access_denied` | `false` | Consumer 未获目标 Collector 授权 |
| `subscription_limit` | `false` | 新增订阅超过 500 台设备 |
| `slow consumer` | - | 待发送任务达到上限，关闭码 `4002` |

### 10.3 重试原则

- 网络断开、明确的 `5xx`、`rate_limited`、`sequence_rejected` 可退避重试，但应先修正序列号或等待窗口；
- `401`、`403`、`404`、`409`、`422` 和 `access_denied` 不应原样循环重试；
- WebSocket 认证失败时先检查 Token kind、enabled/revoked、device ID 和 JSON 字段；
- 重连后必须重新发送 `auth`，再按新的 `device_list` 重新订阅；
- 服务器不会替客户端保存未确认的上传队列。

## 11. 完整接入流程

### 11.1 Collector

1. 管理员登录并创建 `kind=device` Token，绑定稳定 `device_id`；
2. Collector 连接 `/ws` 或公开目录下的 `/envser/ws`；
3. 第一帧发送 `role=collector` 的 `auth`，其中 `device_id` 必须等于 Token 绑定值，并附设备元数据；
4. 等待 `auth_result.success=true` 和 `device_list`；
5. 从持久化的下一序列号开始发送 `environment_data`（建议使用 Unix 毫秒时间戳，禁止每次启动从 `0` 重置）；
6. 收到 `data_result` 后视为服务端已保存；
7. 定期发送 `heartbeat` 或 `ping`；
8. 断线按退避策略重连并重新认证。

### 11.2 Consumer

1. 管理员创建 `kind=consumer` Token；
2. 管理员通过 `/api/tokens/{id}/access` 指定 Collector 或设置 `allow_all`；
3. Consumer 连接 WebSocket，发送 `role=consumer` 的 `auth`；
4. 第一次连接可建立 `device_id` 身份绑定；后续必须复用同一 ID；
5. 等待 `device_list`，只使用其中显示的授权 Collector；
6. 发送 `subscribe` 并接收最新缓存；
7. 持续接收 `cached=false` 的实时 Envelope；
8. 收到 `access_denied` 或新的 `device_list` 时停止使用已撤销设备；
9. 断线后重新认证并恢复订阅。

### 11.3 管理员初始化示例

```bash
# 1. 查询是否初始化
curl http://127.0.0.1:8000/admin/status

# 2. 首次设置密码
curl -c cookies.txt -H "Content-Type: application/json" \
  -d '{"password":"<at-least-12-characters>","password_confirm":"<at-least-12-characters>"}' \
  http://127.0.0.1:8000/admin/setup

# 3. 登录并保存 Cookie
curl -c cookies.txt -b cookies.txt -H "Content-Type: application/json" \
  -d '{"password":"<admin-password>"}' \
  http://127.0.0.1:8000/admin/login

# 4. 创建 Collector Token
curl -b cookies.txt -H "Content-Type: application/json" \
  -d '{"kind":"device","device_id":"collector-example","label":"Example Collector"}' \
  http://127.0.0.1:8000/api/tokens

# 5. 创建 Consumer Token
curl -b cookies.txt -H "Content-Type: application/json" \
  -d '{"kind":"consumer","label":"Example Consumer"}' \
  http://127.0.0.1:8000/api/tokens
```

## 12. 反向代理、部署和测试

### 12.1 启动参数

```bash
uv sync --extra test
uv run python main.py \
  --host 127.0.0.1 \
  --port 8000 \
  --db ./data/remote_env.sqlite3
```

| 参数 | 默认值 | 意义 |
|---|---|---|
| `--host` | `0.0.0.0` | Uvicorn 监听地址 |
| `--port` | `8000` | Uvicorn 监听端口 |
| `--db` | `./data/remote_env.sqlite3` | SQLite 文件路径，会自动创建父目录 |
| `--prefix` | `None` | 代理保留目录前缀时的公开路径，例如 `/envser` |

也可使用 `REMOTE_ENV_DB` 指定默认数据库，使用 `REMOTE_ENV_PREFIX` 指定前缀，使用 `REMOTE_ENV_COOKIE_SECURE=1` 强制 Cookie 的 Secure 属性。

### 12.2 Nginx 最小配置

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

location = /envser {
    return 301 /envser/;
}

location ^~ /envser/ {
    proxy_pass http://127.0.0.1:8000/;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Port $server_port;
    proxy_set_header X-Forwarded-Prefix /envser;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
}
```

### 12.3 验证顺序

先验证后端：

```bash
curl -i http://127.0.0.1:8000/healthz
curl -i http://127.0.0.1:8000/admin/status
```

再验证公开路径：

```bash
curl -i https://<host>/envser/healthz
curl -i https://<host>/envser/admin/status
```

最后用真实 WebSocket 客户端验证认证、设备列表、订阅、缓存、上传、ACK、广播和撤销。若公开路径出现网关 `501`，说明请求可能尚未到达 Nginx/FastAPI；若返回 FastAPI `{"detail":"Not Found"}`，检查代理是否剥离前缀及服务是否配置匹配的 `--prefix`。

### 12.4 测试命令

```bash
uv run pytest -q
```

推荐使用独立临时 SQLite 文件验证：健康、初始化、登录、注销、创建设备/Token、Consumer 默认拒绝、授权后多 Consumer 广播、缓存回放、完整扩展字段、统计、非法批量、越权订阅、Token 禁用/删除和设备删除后的 WebSocket 关闭。测试完成后通过正常 API 清理临时资源并确认无残留，不要提交数据库、Cookie、Token 或测试日志。

## 13. 安全检查清单

- 管理页面和 API 使用 HTTPS，实时通道使用 WSS；
- 使用至少 12 字符的管理员密码，并按需启用 TOTP；
- 不在日志中记录密码、Cookie、Token 原文或 TOTP 密钥；
- Consumer 授权必须由服务端执行，不能只依赖 Dashboard 过滤；
- 新 Consumer 默认无任何 Collector 权限；
- 反代必须保留 WebSocket Upgrade、Host 和转发协议头；
- 管理 API 的 Cookie 使用 HttpOnly、SameSite=Strict，并在 HTTPS 下设置 Secure；
- 限制消息大小、连接数、订阅数、待发送队列和上传速率；
- 事件表为追加数据，应按部署规模制定保留、归档和磁盘监控策略；
- 生产数据库和备份文件使用独立文件权限；
- 不要把真实网络标识、原始采集数据和生产凭据写入公开仓库；
- 删除/禁用设备或 Token 后验证现有 WebSocket 会话确实关闭；
- 只在已授权的设备、数据和网络范围内使用服务。

## 14. 许可证

许可证信息见仓库根目录 `LICENSE`。
