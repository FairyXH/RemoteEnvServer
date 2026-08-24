# RemoteEnvServer API 与协议参考

版本：`v1`

本文是 RemoteEnvServer 当前实现的接口参考。HTTP API 用于管理员会话、设备和 Token 管理、授权、缓存与统计；WebSocket 用于 Collector 上传、Consumer 订阅、心跳、ACK 和实时广播。所有示例均使用合成标识和占位凭据。

## 1. 地址、认证与约定

### 1.1 地址

直连开发环境：

```text
HTTP:      http://<host>:<port>
WebSocket: ws://<host>:<port>/ws
```

生产环境：

```text
HTTPS:     https://<host>/
WebSocket: wss://<host>/ws
```

目录反代示例：

```text
HTTPS:     https://<host>/envser/
WebSocket: wss://<host>/envser/ws
```

页面中的管理请求使用相对路径，因此目录地址必须带结尾 `/`。反代有两种合法模式：

**代理剥离前缀**：

```text
/envser/api/devices -> /api/devices
/envser/ws          -> /ws
```

使用 `proxy_pass http://127.0.0.1:8000/;`，服务端不配置 `--prefix`。

**代理保留前缀**：

```text
/envser/api/devices -> /envser/api/devices
/envser/ws          -> /envser/ws
```

启动服务时配置 `--prefix /envser` 或 `REMOTE_ENV_PREFIX=/envser`。应用会在 HTTP 和 WebSocket 路由匹配前剥离前缀。

Nginx 最小配置：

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
}
```

### 1.2 编码与时间

- HTTP 请求和响应为 UTF-8 JSON；
- WebSocket 使用 JSON Text Frame；
- 时间为 Unix epoch 毫秒整数；
- 二进制内容必须使用 Base64 或 HEX；
- JSON 中的扩展字段由生产者和消费者约定，服务端负责保存和转发；
- `data_type` 必须匹配 `^[a-z][a-z0-9_.-]{0,63}$`；
- 当前 Envelope `version` 必须为 `1`。

错误通常为：

```json
{"detail":"错误说明"}
```

字段校验失败时，`detail` 可能是包含 `loc`、`msg` 和 `type` 的数组。

### 1.3 管理会话

除健康、配置状态、首次设置和登录接口外，管理 API 需要管理员 Cookie：

```text
remote_admin_session=<opaque-session>
```

Cookie 为 HttpOnly、SameSite=Strict，默认有效期 8 小时，路径为 `/`。生产环境必须使用 HTTPS，并可通过 `REMOTE_ENV_COOKIE_SECURE=1` 强制设置 Secure 属性。不要把 Cookie、密码、Token 或 TOTP 密钥写入日志。

## 2. 健康与管理员接口

### 2.1 健康检查

```http
GET /healthz
```

无需登录。响应：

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

### 2.2 配置状态

```http
GET /admin/status
```

响应：

```json
{"configured":true}
```

### 2.3 首次设置密码

```http
POST /admin/setup
Content-Type: application/json
```

```json
{
  "password": "<at-least-12-characters>",
  "password_confirm": "<same-password>"
}
```

成功返回 `{"ok":true}`。已配置时返回 `409`，密码不一致或字段不合法时返回 `422`。

### 2.4 登录

```http
POST /admin/login
Content-Type: application/json
```

```json
{
  "password": "<admin-password>",
  "totp_code": "<optional-six-digit-code>"
}
```

成功返回 `{"ok":true}` 并设置会话 Cookie。状态码：

| 状态码 | 含义 |
|---:|---|
| `401` | 密码或 TOTP 错误 |
| `409` | 尚未完成初始设置 |
| `428` | 已启用 TOTP 但缺少验证码 |
| `429` | 登录或 TOTP 冷却限制 |

### 2.5 当前会话与注销

```http
GET /admin/me
POST /admin/logout
```

`/admin/me`：

```json
{"authenticated":true,"configured":true}
```

注销返回：

```json
{"ok":true}
```

### 2.6 TOTP

读取设置：

```http
GET /admin/settings
```

```json
{"totp_enabled":false,"totp_tolerance":0}
```

生成配置：

```http
POST /admin/settings/totp/setup
```

响应包含 `secret`、`uri` 和二维码数据 URI。启用：

```http
POST /admin/settings/totp/enable
Content-Type: application/json

{"secret":"<secret>","code":"<six-digit-code>"}
```

修改开关和容忍窗口：

```http
POST /admin/settings
Content-Type: application/json

{"totp_enabled":true,"totp_tolerance":1}
```

容忍度只能是 `0`、`1` 或 `2`。未完成配置就启用返回 `409`；无效密钥或验证码返回 `422`。

### 2.7 修改密码

```http
POST /admin/password
Content-Type: application/json

{
  "current_password": "<current>",
  "new_password": "<new-at-least-12-characters>",
  "confirm_password": "<same-new-password>"
}
```

成功返回 `{"ok":true}`。当前密码错误返回 `401`；新密码不一致、未满足长度或与旧密码相同返回 `422`。

### 2.8 Dashboard 数据

```http
GET /api/dashboard
```

需要管理员会话。响应：

```json
{
  "stats": {},
  "devices": [],
  "data_summary": {}
}
```

该接口提供总览数据；分页列表使用设备和 Token 接口。

## 3. 设备接口

设备角色为 `collector` 或 `client`。Collector 由 `device` Token 上传，client 通常由 Consumer Token 订阅。

### 3.1 创建设备记录

```http
POST /api/devices
POST /api/clients
Content-Type: application/json
```

请求：

```json
{
  "device_id": "collector-example",
  "name": "Example Collector",
  "device_type": "generic",
  "capabilities": ["wifi", "sensor"]
}
```

`device_id` 为 1-128 字符，`name` 为 1-128 字符，`device_type` 为 1-64 字符，能力列表最多 64 项。成功返回：

```json
{"ok":true,"device_id":"collector-example"}
```

该接口只维护设备记录，不创建 Token。

### 3.2 查询设备

```http
GET /api/devices
GET /api/collectors
GET /api/clients
```

查询参数：

| 参数 | 默认值 | 说明 |
|---|---:|---|
| `q` | 空 | 匹配 ID、名称、类型和相关字段，不区分大小写 |
| `role` | 空 | `/api/devices` 的 `collector` 或 `client` |
| `page` | `1` | 页码，小于 1 按 1 处理 |
| `page_size` | `25` | 服务端限制为 1-100 |

路径对应的数组键分别为 `devices`、`collectors`、`clients`。响应：

```json
{
  "devices": [
    {
      "device_id": "collector-example",
      "name": "Example Collector",
      "device_type": "generic",
      "remote": "<remote-address>",
      "capabilities": ["sensor", "wifi"],
      "online": false,
      "last_seen": null,
      "last_data": null,
      "data_count": 0,
      "last_data_by_type": {},
      "role": "collector",
      "client": false
    }
  ],
  "pagination": {"page":1,"page_size":25,"total":1}
}
```

在线状态由最近活动窗口推导，不能视为设备自身健康证明。

### 3.3 批量创建设备和 Token

```http
POST /api/devices/batch
Content-Type: application/json
```

```json
{
  "items": [
    {
      "device_id": "collector-example-1",
      "name": "Example Collector 1",
      "device_type": "generic",
      "capabilities": ["wifi"],
      "role": "collector"
    }
  ]
}
```

一次请求最多 500 项。服务端在写入前校验角色、重复 ID、已有设备和已有 Token 绑定；冲突返回 `409`。成功响应中的每个 `token` 只显示本次，调用方应立即安全保存。

### 3.4 修改和删除设备

```http
PUT /api/devices/{device_id}
DELETE /api/devices/{device_id}
```

修改请求：

```json
{"name":"Updated Name","device_type":"generic","capabilities":["wifi"]}
```

删除设备会删除最新数据和绑定 Token，关闭相关 WebSocket 会话，并返回：

```json
{"ok":true,"device_id":"collector-example"}
```

不存在的设备返回 `404`。

### 3.5 最新数据

```http
GET /api/latest-data
GET /api/latest-data?device_id=collector-example
```

响应：

```json
{"data":[]}
```

返回每个设备和数据类型的最新 Envelope，不是历史记录全集。

## 4. Token 与授权接口

### 4.1 创建 Token

```http
POST /api/tokens
Content-Type: application/json
```

Collector：

```json
{"kind":"device","device_id":"collector-example","label":"Collector credential"}
```

Consumer：

```json
{"kind":"consumer","label":"Consumer credential"}
```

`kind` 只能是 `device` 或 `consumer`；device Token 必须提供 `device_id`。成功响应：

```json
{
  "id": 1,
  "kind": "device",
  "device_id": "collector-example",
  "token": "<shown-once-token>",
  "fingerprint": "<fingerprint>"
}
```

### 4.2 查询 Token

```http
GET /api/tokens?q=example&kind=consumer&page=1&page_size=25
```

响应包含 `tokens` 和 `pagination`。Token 列表只允许管理员会话读取；管理 UI 需要显示完整 Token 时，调用方必须自行保护响应和浏览器环境。

### 4.3 备注与启停

```http
POST /api/tokens/{token_id}/note
Content-Type: application/json

{"note":"controlled test"}
```

```http
POST /api/tokens/{token_id}/enabled
Content-Type: application/json

{"enabled":false}
```

禁用会关闭当前会话并阻止重新认证；成功响应包含 `closed_sessions`。

### 4.4 撤销、删除与批量操作

```http
POST /api/tokens/{token_id}/revoke
DELETE /api/tokens/{token_id}
POST /api/tokens/batch
```

批量请求示例：

```json
{"ids":[1,2],"action":"disable"}
```

`action` 支持启用、禁用、删除和授权操作。服务端会先完整校验 ID、Token 类型和授权约束，再执行批量变更。

### 4.5 Consumer 授权

读取：

```http
GET /api/tokens/{token_id}/access
```

更新：

```http
POST /api/tokens/{token_id}/access
Content-Type: application/json

{"allow_all":false,"device_ids":["collector-example"]}
```

授权规则：

- 新 Consumer 默认 `{ "allow_all": false, "device_ids": [] }`；
- `allow_all=true` 时 `device_ids` 必须为空；
- 指定列表中的 ID 必须是已知 Collector；
- device Token 不能使用 Consumer 授权接口；
- 设备列表、订阅、缓存回放和实时广播都会重新检查权限；
- 删除或禁用 Token 会使现有会话失效。

## 5. WebSocket 协议

连接地址：

```text
ws://<host>:8000/ws
wss://<host>/envser/ws
```

第一条消息必须是 `auth`。成功后先收到 `auth_result`，再收到当前会话可见的 `device_list`。

### 5.1 Collector 认证

```json
{
  "type":"auth",
  "role":"collector",
  "token":"<device-token>",
  "device_id":"collector-example",
  "device":{
    "name":"Example Collector",
    "device_type":"generic",
    "capabilities":["wifi"]
  }
}
```

`device_id` 必须与 Token 绑定值一致。

### 5.2 Consumer 认证

```json
{
  "type":"auth",
  "role":"consumer",
  "token":"<consumer-token>",
  "device_id":"client-example",
  "device":{
    "name":"Example Consumer",
    "device_type":"generic",
    "capabilities":["environment_data"]
  }
}
```

Consumer 可以省略客户端身份；一旦 Token 建立身份绑定，后续连接不能更换为其他 `device_id`。

### 5.3 认证结果和设备列表

成功：

```json
{"type":"auth_result","success":true,"role":"consumer","server_time":1760000000000}
```

设备列表：

```json
{
  "type":"device_list",
  "devices":[
    {"device_id":"collector-example","name":"Example Collector","online":true,"role":"collector"}
  ]
}
```

Consumer 只能看到其已授权的 Collector；Collector 会话可以看到服务允许展示的设备列表。

### 5.4 订阅、取消订阅和缓存

订阅：

```json
{"type":"subscribe","device_id":"collector-example","data_types":["wifi","bluetooth"]}
```

取消订阅：

```json
{"type":"unsubscribe","device_id":"collector-example","data_types":["wifi"]}
```

成功响应：

```json
{"type":"subscription_result","success":true,"device_id":"collector-example","data_types":["wifi"]}
```

如果存在最新数据，订阅或刷新可能收到带有 `cached=true` 的 Envelope；实时上传通常带有 `cached=false`。未授权订阅返回 `access_denied`，不得继续使用旧缓存作为授权依据。

### 5.5 上传与 ACK

Collector 发送：

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-example",
  "data_type":"wifi",
  "timestamp":1760000000000,
  "sequence":7,
  "data":{"networks":[]}
}
```

服务端接受后向 Collector 返回数据结果消息，并将消息转发给匹配订阅的 Consumer。Consumer 收到的 Envelope 保留 `device_id`、`data_type`、`timestamp`、`sequence` 和完整 `data`。

### 5.6 心跳、限制与错误

心跳：

```json
{"type":"ping"}
```

服务端会更新会话活动时间并返回对应结果。客户端应处理断开、认证失败、权限拒绝、消息过大、连接数超过限制和订阅数超过限制等错误。服务端对消息大小、连接总数、单会话订阅数和发送队列施加边界，客户端应使用退避重连，不要高频建立连接。

## 6. 统计接口

```http
GET /api/statistics?start=<epoch-ms>&end=<epoch-ms>&bucket=60000
```

需要管理员会话。服务端限制查询范围和聚合参数，并以分钟级 `bucket_ms` 返回结果：

```json
{
  "start":1760000000000,
  "end":1760086400000,
  "bucket_ms":60000,
  "uploads":{"collector-example":[{"bucket":1760000000000,"count":2}]},
  "accesses":{"collector-example":[{"bucket":1760000000000,"count":2}]}
}
```

`uploads` 记录服务接受的上传事件；`accesses` 记录实际发送给 Consumer 的访问事件。缺少的 bucket 不代表未知数据，客户端绘图时可按时间范围补零。无效范围返回 `422`。

## 7. 错误、状态码与重试

常见 HTTP 状态码：

| 状态码 | 含义 |
|---:|---|
| `200` | 请求成功 |
| `401` | 未登录或凭据无效 |
| `404` | 资源不存在 |
| `409` | 状态冲突或资源已存在 |
| `422` | 请求字段或业务约束无效 |
| `428` | 需要额外的 TOTP 验证 |
| `429` | 速率或冷却限制 |
| `5xx` | 服务或代理故障，不应当视为业务拒绝 |

客户端只应对网络失败、`5xx` 和明确可重试错误进行退避重试；`401`、`403`、`404`、`409` 和字段错误应先修正状态或请求。

## 8. 安全与部署检查清单

- 使用 HTTPS/WSS；
- 使用强管理员密码和可选 TOTP；
- 不在日志中记录密码、Cookie、Token 原文或 TOTP 密钥；
- Consumer 授权在服务端完成，不能只依赖页面筛选；
- 反代保留 WebSocket Upgrade；
- 反代目录地址使用结尾斜杠；
- 根据部署规模限制连接、消息、磁盘和事件保留；
- 生产数据库和备份文件使用独立权限；
- 定期用健康检查、API 回归和 WebSocket 端到端流程验证部署；
- 只在已授权的设备、数据和网络范围内使用服务。

## 9. 兼容性与测试

服务端要求 Python 3.12+，Collector 和 Consumer 不限定语言或硬件，只需实现本参考中的认证、Envelope、订阅、心跳和错误处理。运行仓库测试：

```bash
uv sync --extra test
uv run pytest -q
```

反向代理验证至少应分别检查：

```bash
curl -i https://<host>/envser/healthz
curl -i https://<host>/envser/admin/status
```

并使用真实 WebSocket 客户端连接 `wss://<host>/envser/ws`，确认认证、设备列表、订阅和上传转发均成功。

## 10. 许可证

许可证信息见仓库根目录 `LICENSE`。