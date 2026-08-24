# RemoteEnvServer API 参考

版本：`v1`

RemoteEnvServer 是通用的物联网信息采集服务端。采集端通过 WebSocket 上传结构化信息，订阅端在获得授权后接收一个或多个采集端的数据。服务端负责认证、权限、连接管理、最新数据缓存、实时转发和统计，不绑定具体平台、设备品牌或业务场景。

本文描述当前代码实现的公开 HTTP API 和 WebSocket 协议。示例中的设备标识、名称、数据和时间均为脱敏示例，不代表真实部署对象。

## 1. 通用约定

### 1.1 地址

HTTP API：

```text
http://<host>:<port>
```

WebSocket：

```text
ws://<host>:<port>/ws
```

生产环境应由 TLS 反向代理提供 HTTPS/WSS，并限制管理 API 的网络访问范围：

```text
https://<host>/
wss://<host>/ws
```

反向代理部署在目录前缀下时，所有地址都必须保留该前缀。例如代理公开
`https://<host>/remote-env/`，则管理 API 为 `https://<host>/remote-env/api/...`，
WebSocket 为 `wss://<host>/remote-env/ws`。代理转发到应用根路径时，应向后端传递
`X-Forwarded-Prefix: /remote-env`；嵌入式管理页会据此生成带前缀的 API/Admin URL。
如果代理不剥离该前缀而是将 `/remote-env/...` 原样转发给后端，则启动服务时配置
`REMOTE_ENV_PREFIX=/remote-env` 或命令行参数 `--prefix /remote-env`，由应用在路由匹配前剥离它。

### 1.2 编码与时间

- HTTP 请求和响应使用 UTF-8 JSON；
- WebSocket 使用 JSON Text Frame，不使用二进制 Frame；
- JSON 对象字段通常使用 `snake_case`；`data` 内的扩展字段由采集端和订阅端共同约定；
- 时间字段使用 Unix epoch 毫秒，JSON 类型为 integer；
- JSON 不能直接表示任意二进制字节。二进制内容必须编码为 Base64 或 HEX 字符串；
- 未知的 `data_type` 可以直接使用符合规则的新字符串，核心服务不会解释 `data` 内部字段；
- `data_type` 必须匹配 `^[a-z][a-z0-9_.-]{0,63}$`，服务端会转为小写；
- 当前协议版本为 `1`，`environment_data.version` 必须为 `1`；
- HTTP 错误通常返回：

```json
{"detail":"错误说明"}
```

字段校验失败时，`detail` 可能是包含 `loc`、`msg` 和 `type` 的数组。

### 1.3 管理会话

除公开状态接口、登录/设置接口外，管理 API 需要管理员 Cookie 会话。登录成功后服务端设置 HttpOnly、SameSite=Strict 的 `remote_admin_session` Cookie；默认会话有效期为 8 小时。是否设置 Secure 属性由部署配置决定，因此生产环境必须通过 HTTPS 使用管理页面。

Token 只应通过安全凭据存储或受控内存保存，不要写入普通日志、公开文档或错误报告。设备标识、位置、网络标识和采集数据也可能包含敏感信息，应使用测试数据并配置合理的数据保留策略。

## 2. 管理员与健康接口

### 2.1 健康检查

```http
GET /healthz
```

无需管理员会话。响应示例：

```json
{
  "ok": true,
  "stats": {}
}
```

`stats` 用于服务存活和基础运行状态，不替代 `/api/statistics`。

### 2.2 管理员配置状态

```http
GET /admin/status
```

无需管理员会话。响应：

```json
{"configured":true}
```

`configured=false` 表示尚未设置管理员密码。

### 2.3 首次设置密码

```http
POST /admin/setup
Content-Type: application/json
```

请求：

```json
{
  "password": "<至少 12 个字符>",
  "password_confirm": "<与 password 相同>"
}
```

字段：

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | ---: | --- |
| `password` | string | 是 | 12-256 个字符 |
| `password_confirm` | string | 是 | 必须与 `password` 相同 |

成功响应：

```json
{"ok":true}
```

密码已配置后再次调用返回 `409`。密码不一致返回 `422`。

### 2.4 登录

```http
POST /admin/login
Content-Type: application/json
```

请求：

```json
{
  "password": "<管理员密码>",
  "totp_code": "<可选的 6 位验证码>"
}
```

`totp_code` 必须是 6 位数字；TOTP 未启用时可以省略。成功响应：

```json
{"ok":true}
```

成功后设置管理会话 Cookie。常见状态码：

| 状态码 | 含义 |
| ---: | --- |
| `401` | 密码或 TOTP 验证失败 |
| `409` | 尚未完成管理员初始设置 |
| `428` | 已启用 TOTP，但请求缺少验证码 |
| `429` | 登录尝试或 TOTP 重试处于冷却限制 |

短时间内多次密码失败会触发登录限制；TOTP 验证失败后会触发短暂冷却。

### 2.5 当前会话与注销

```http
GET /admin/me
POST /admin/logout
```

`GET /admin/me` 响应：

```json
{"authenticated":true,"configured":true}
```

注销响应：

```json
{"ok":true}
```

### 2.6 管理员 TOTP 设置

读取设置：

```http
GET /admin/settings
```

需要管理员会话。响应：

```json
{"totp_enabled":false,"totp_tolerance":0}
```

`totp_tolerance` 为时间窗口档位：`0`、`1` 或 `2`，分别表示当前时间窗口、前后一个窗口或前后两个窗口。

生成 TOTP 配置：

```http
POST /admin/settings/totp/setup
```

需要管理员会话。响应包含用于本地 Authenticator 配置的 `secret`、`uri` 和二维码数据 URI：

```json
{
  "secret": "<脱敏密钥>",
  "uri": "<脱敏 otpauth URI>",
  "qr": "data:image/png;base64,<脱敏二维码数据>"
}
```

启用 TOTP：

```http
POST /admin/settings/totp/enable
Content-Type: application/json
```

```json
{"secret":"<TOTP 密钥>","code":"<6 位验证码>"}
```

成功响应：

```json
{"ok":true,"totp_enabled":true}
```

TOTP 已启用时不能重复生成配置，返回 `409`。密钥或验证码无效返回 `422`。

更新 TOTP 开关和时间容忍度：

```http
POST /admin/settings
Content-Type: application/json
```

```json
{"totp_enabled":true,"totp_tolerance":1}
```

成功响应：

```json
{"ok":true,"totp_enabled":true,"totp_tolerance":1}
```

启用前必须先完成 TOTP 配置，否则返回 `409`。

### 2.7 修改管理员密码

```http
POST /admin/password
Content-Type: application/json
```

```json
{
  "current_password": "<当前密码>",
  "new_password": "<新密码，至少 12 个字符>",
  "confirm_password": "<与新密码相同>"
}
```

成功响应：

```json
{"ok":true}
```

新密码必须满足长度要求、与确认值一致并且不能与旧密码相同。

### 2.8 管理面板数据

```http
GET /api/dashboard
```

需要管理员会话。响应包含：

```json
{
  "stats": {},
  "devices": [],
  "data_summary": {}
}
```

该接口供管理面板使用，返回设备总览、服务指标和设备数据摘要；详细分页数据应使用设备和 Token API。

## 3. 设备 API

设备有两种角色：

- `collector`：通过 `device` Token 上传数据；
- `client`：通过 `consumer` Token 订阅数据。

### 3.1 创建设备记录

采集端设备：

```http
POST /api/devices
Content-Type: application/json
```

客户端设备：

```http
POST /api/clients
Content-Type: application/json
```

请求格式相同：

```json
{
  "device_id": "collector-example",
  "name": "测试采集端",
  "device_type": "generic",
  "capabilities": ["wifi", "sensor"]
}
```

字段：

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | ---: | --- |
| `device_id` | string | 是 | 1-128 个字符，需唯一 |
| `name` | string | 是 | 1-128 个字符 |
| `device_type` | string | 是 | 1-64 个字符 |
| `capabilities` | string[] | 否 | 最多 64 项；服务端去空白、去重并转小写 |

成功响应：

```json
{"ok":true,"device_id":"collector-example"}
```

这两个接口只创建或更新设备记录，不自动创建 Token。首次 WebSocket 认证时，设备元数据也会创建或更新对应记录。

### 3.2 查询设备

```http
GET /api/devices
GET /api/collectors
GET /api/clients
```

查询参数：

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | ---: | --- |
| `q` | string | 空 | 匹配设备 ID、名称或设备类型；不区分大小写 |
| `role` | string | 空 | `/api/devices` 可选 `collector` 或 `client` |
| `page` | integer | `1` | 小于 1 时按第 1 页处理 |
| `page_size` | integer | `25` | 服务端限制为 1-100 |

响应键名取决于路径：

- `/api/devices` 返回 `devices`；
- `/api/collectors` 返回 `collectors`；
- `/api/clients` 返回 `clients`。

示例：

```json
{
  "devices": [
    {
      "device_id": "collector-example",
      "name": "测试采集端",
      "device_type": "generic",
      "remote": "<脱敏连接地址>",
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

设备字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `device_id` | string | 设备逻辑标识 |
| `name` | string | 展示名称 |
| `device_type` | string | 平台或设备类型 |
| `remote` | string | 最近连接的远端地址；公开日志和文档中应脱敏 |
| `capabilities` | string[] | 能力列表 |
| `online` | boolean | 最近活动是否仍在在线窗口内 |
| `last_seen` | integer/null | 最近连接或心跳时间，epoch 毫秒 |
| `last_data` | integer/null | 最近上传数据的采集时间，epoch 毫秒 |
| `data_count` | integer | 当前缓存的数据类型数量 |
| `last_data_by_type` | object | 数据类型到最近采集时间的映射 |
| `role` | string | `collector` 或 `client` |
| `client` | boolean | `role == "client"` 时为 `true` |

服务端查询设备列表时会将超过约 20 秒没有活动的设备标记为离线。该状态是服务端连接状态判断，不是设备自身健康证明。

### 3.3 批量创建设备和 Token

```http
POST /api/devices/batch
Content-Type: application/json
```

请求：

```json
{
  "items": [
    {
      "device_id": "collector-example-1",
      "name": "测试采集端 1",
      "device_type": "generic",
      "capabilities": ["wifi"],
      "role": "collector"
    }
  ]
}
```

约束：

- `items` 必须是 1-500 项的数组；
- `role` 必须为 `collector` 或 `client`；
- `device_id` 必须为 1-128 个字符且不能重复；
- `name` 最多 128 个字符，空字符串会回退为 `device_id`；
- `device_type` 必须为 1-64 个字符；
- `capabilities` 最多 64 个字符串；
- 已存在的设备标识返回 `409`。

每项会创建对应的设备或 Consumer Token。成功响应：

```json
{
  "created": [
    {
      "id": 1,
      "device_id": "collector-example-1",
      "role": "collector",
      "token": "<仅本次返回的 Token>"
    }
  ],
  "count": 1
}
```

响应中的 Token 必须立即安全保存；不要把响应原文写入日志或公开工单。

### 3.4 修改设备

```http
PUT /api/devices/{device_id}
Content-Type: application/json
```

请求只包含可修改字段：

```json
{
  "name": "更新后的测试设备",
  "device_type": "generic",
  "capabilities": ["sensor"]
}
```

成功响应：

```json
{"ok":true,"device_id":"collector-example"}
```

设备不存在返回 `404`。

### 3.5 删除设备

```http
DELETE /api/devices/{device_id}
```

删除设备会删除其最新数据和绑定 Token，并关闭相关 WebSocket 会话。成功响应：

```json
{"ok":true,"device_id":"collector-example"}
```

删除是不可逆管理操作，调用方应先确认设备标识和影响范围。

### 3.6 查询最新数据

```http
GET /api/latest-data
GET /api/latest-data?device_id=collector-example
```

响应：

```json
{"data":[]}
```

`data` 是每个设备和数据类型各一份的最新 Envelope，不是历史数据全集。指定不存在的设备时返回空数组。

## 4. Token API

Token 类型：

- `device`：绑定一个采集端设备，只能用于 Collector WebSocket 认证；
- `consumer`：用于 Consumer WebSocket 认证，默认不允许访问任何采集端。

### 4.1 创建 Token

```http
POST /api/tokens
Content-Type: application/json
```

采集端 Token：

```json
{
  "kind": "device",
  "device_id": "collector-example",
  "label": "测试采集凭据"
}
```

订阅端 Token：

```json
{
  "kind": "consumer",
  "label": "测试订阅凭据"
}
```

字段：

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | ---: | --- |
| `kind` | string | 是 | `device` 或 `consumer` |
| `device_id` | string/null | `device` 必填 | 最多 128 个字符 |
| `label` | string | 否 | 最多 128 个字符 |

成功响应：

```json
{
  "id": 1,
  "kind": "device",
  "device_id": "collector-example",
  "token": "<仅本次返回的 Token>",
  "fingerprint": "<脱敏指纹>"
}
```

`token` 只应在创建响应中显示给执行创建操作的管理员。当前管理列表接口会返回 Token 元数据中的 `token_value`，因此管理 API 响应必须限制在管理员会话内，不得直接转发给普通客户端或写入日志。

### 4.2 查询 Token

```http
GET /api/tokens
```

查询参数：

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | ---: | --- |
| `q` | string | 空 | 匹配 Token 文本、标签、备注、设备 ID 或设备名称；不区分大小写 |
| `kind` | string | 空 | `device` 或 `consumer` |
| `page` | integer | `1` | 小于 1 时按第 1 页处理 |
| `page_size` | integer | `25` | 服务端限制为 1-100 |

响应：

```json
{
  "tokens": [
    {
      "id": 1,
      "kind": "device",
      "device_id": "collector-example",
      "label": "测试采集凭据",
      "note": "",
      "token_value": "<仅管理员可见的 Token>",
      "enabled": true,
      "created_at": 1760000000000,
      "last_used_at": null,
      "client": false,
      "access": null,
      "access_count": 0
    }
  ],
  "pagination": {"page":1,"page_size":25,"total":1}
}
```

Consumer Token 的 `access` 为授权对象；Device Token 的 `access` 为 `null`。`access_count` 是当前统计范围内 Consumer 实际接收数据事件的数量，服务端列表查询使用从时间起点到当前时刻的统计范围。

### 4.3 Token 备注

```http
POST /api/tokens/{token_id}/note
Content-Type: application/json
```

```json
{"note":"测试用途备注"}
```

`note` 必须是字符串，服务端最多保存 500 个字符。成功响应：

```json
{"ok":true,"token_id":1,"note":"测试用途备注"}
```

### 4.4 启用或禁用 Token

```http
POST /api/tokens/{token_id}/enabled
Content-Type: application/json
```

```json
{"enabled":false}
```

成功响应：

```json
{"ok":true,"enabled":false,"closed_sessions":1}
```

禁用会拒绝后续认证并关闭当前 Token 的 WebSocket 会话；启用后客户端需要重新连接。

### 4.5 撤销或删除 Token

撤销：

```http
POST /api/tokens/{token_id}/revoke
```

删除：

```http
DELETE /api/tokens/{token_id}
```

成功响应均为：

```json
{"ok":true}
```

撤销会将 Token 标记为禁用并记录撤销状态；删除会移除 Token 记录和 Consumer 授权关系。两者都会关闭现有会话。

### 4.6 Consumer 授权

读取授权：

```http
GET /api/tokens/{token_id}/access
```

更新授权：

```http
POST /api/tokens/{token_id}/access
Content-Type: application/json
```

请求：

```json
{
  "allow_all": false,
  "device_ids": ["collector-example-1", "collector-example-2"]
}
```

规则：

- `allow_all=true` 时 `device_ids` 必须为空；
- `allow_all=false` 时只允许访问 `device_ids` 中列出的已知采集端；
- 新建 Consumer 默认 `{ "allow_all": false, "device_ids": [] }`；
- 只能为 `consumer` Token 设置授权；
- 未知采集端标识返回 `422`；
- 授权会在设备列表、订阅、缓存回放和实时广播路径分别校验。

成功响应：

```json
{
  "ok": true,
  "token_id": 2,
  "access": {"allow_all":false,"device_ids":["collector-example-1"]}
}
```

## 5. WebSocket 协议

连接：

```text
<scheme>://<host>:<port>/ws
```

连接建立后，第一条消息必须是 `auth`。认证成功后服务端先发送 `auth_result`，随后发送当前会话可见的 `device_list`。

### 5.1 Collector 认证

```json
{
  "type": "auth",
  "role": "collector",
  "token": "<device Token>",
  "device_id": "collector-example",
  "device": {
    "name": "测试采集端",
    "device_type": "generic",
    "capabilities": ["wifi", "sensor"]
  }
}
```

Collector 必须提供 `device_id` 和 `device`。`device_id` 必须与 Device Token 绑定的标识完全一致。

### 5.2 Consumer 认证

最小 Consumer 认证：

```json
{
  "type": "auth",
  "role": "consumer",
  "token": "<consumer Token>"
}
```

也可以提供客户端身份信息：

```json
{
  "type": "auth",
  "role": "consumer",
  "token": "<consumer Token>",
  "device_id": "client-example",
  "device": {
    "name": "测试订阅端",
    "device_type": "generic",
    "capabilities": ["environment_data"]
  }
}
```

Consumer 未提供 `device_id` 时，服务端会生成与 Token 关联的客户端标识。一个 Consumer Token 一旦绑定了客户端标识，后续连接必须使用相同标识。

### 5.3 认证结果

成功：

```json
{
  "type": "auth_result",
  "success": true,
  "role": "collector",
  "server_time": 1760000000000
}
```

认证失败或消息不符合模型时返回：

```json
{
  "type": "error",
  "code": "invalid_token",
  "message": "authentication failed",
  "retryable": false
}
```

认证失败后连接处理结束。常见认证错误包括 `invalid_message`、`invalid_token`、`unauthorized` 和 `device_identity_conflict`。

### 5.4 设备列表

认证成功后服务端发送：

```json
{
  "type": "device_list",
  "devices": []
}
```

Collector 可看到服务端当前设备列表；Consumer 只看到已授权的 Collector。设备列表也会在设备上线、离线或心跳更新后推送给在线 Consumer。

### 5.5 连接和资源限制

当前实现包含以下保护边界：

- 单条 WebSocket 文本消息最大约 1 MiB；
- 同时连接数默认上限为 500；
- 每个 Consumer 默认最多 500 个订阅；
- 每个会话等待发送队列默认最多 100 条，慢速订阅端可能被关闭；
- 每个 Collector 默认每 60 秒最多上传 60 条数据消息；
- 服务端对无效消息返回错误，不应无限重试原始内容。

具体限制可能由部署版本调整，客户端应根据 `connection_limit`、`subscription_limit`、`payload_too_large` 和 `rate_limited` 处理。

## 6. Consumer 订阅、刷新和缓存回放

订阅或更新订阅：

```json
{
  "type": "subscribe",
  "device_id": "collector-example",
  "data_types": ["wifi", "sensor"]
}
```

取消订阅：

```json
{
  "type": "unsubscribe",
  "device_id": "collector-example",
  "data_types": []
}
```

刷新：

```json
{
  "type": "refresh",
  "device_id": "collector-example",
  "data_types": ["wifi"]
}
```

字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `type` | string | `subscribe`、`unsubscribe` 或 `refresh` |
| `device_id` | string | 目标 Collector |
| `data_types` | string[] | 最多 32 项；服务端去重、转小写并校验格式 |

行为：

- 只有 Consumer 可以订阅；
- 未授权订阅返回 `access_denied`；
- `subscribe` 会保存订阅关系，并立即发送匹配的最新缓存数据；
- `refresh` 会保留订阅关系，并立即发送匹配的最新缓存数据；
- 缓存数据是原始 Envelope 的副本，并附加 `cached: true` 或 `refresh: true`；
- `unsubscribe` 删除该设备的订阅关系，不要求 `data_types` 非空；
- 操作完成后返回：

```json
{
  "type": "subscription_result",
  "success": true,
  "device_id": "collector-example",
  "data_types": ["sensor", "wifi"]
}
```

实时推送的 Envelope 会附加 `cached: false`。缓存回放和实时推送都会计入访问事件统计。

## 7. 通用数据上传 Envelope

只有认证成功的 Collector 可以发送 `environment_data`：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "sensor",
  "timestamp": 1760000000123,
  "sequence": 1,
  "data": {
    "samples": []
  }
}
```

字段：

| 字段 | JSON 类型 | 必填 | 约束 |
| --- | --- | ---: | --- |
| `type` | string | 是 | `environment_data` |
| `version` | integer | 是 | 当前为 `1` |
| `device_id` | string | 是 | 必须与认证会话的 Collector ID 一致 |
| `data_type` | string | 是 | 1-64 个字符，匹配小写数据类型规则 |
| `timestamp` | integer | 是 | 必须大于 0，Unix epoch 毫秒 |
| `sequence` | integer | 是 | 大于等于 0；同一设备和数据类型必须严格递增 |
| `data` | object | 是 | 类型专属对象，缺省时按空对象处理 |

服务端处理顺序：

1. 校验消息大小、JSON 和 Envelope 字段；
2. 确认会话角色为 Collector；
3. 确认 `device_id` 与会话身份一致；
4. 确认该设备和数据类型的序号大于已缓存序号；
5. 保存最新 Envelope 并更新设备数据时间；
6. 返回 `data_result`；
7. 异步广播给匹配授权和订阅条件的 Consumer。

成功确认：

```json
{
  "type": "data_result",
  "success": true,
  "device_id": "collector-example",
  "data_type": "sensor",
  "sequence": 1
}
```

服务端不会根据 `timestamp` 判断新旧，只根据每个设备/数据类型的 `sequence` 判断是否接受新消息。服务端会保留 `data` 内允许的扩展字段。

### 7.1 二进制字段

通用规则：

- 原始字节使用标准 Base64 字符串；
- HEX 仅用于诊断展示，不带 `0x` 前缀，长度必须为偶数；
- 长度字段表示 Base64 解码后的原始字节数；
- 不要把 byte array 直接作为 JSON 数组，除非数据类型另有明确协议；
- 不要把文本摘要命名为 `raw`，文本应使用 `raw_text` 等明确字段。

例如：

```json
{
  "data": {
    "raw": "AQIDBA==",
    "raw_hex": "01020304",
    "raw_length": 4
  }
}
```

`data` 内的字段名由具体数据类型约定，服务端不会验证所有内部字段的语义。采集端和订阅端必须对字段含义、编码和脱敏规则达成一致。

## 8. 数据类型示例

以下示例只展示脱敏的字段结构，不规定服务端必须支持固定业务字段。

### 8.1 Bluetooth/BLE

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "bluetooth",
  "timestamp": 1760000000123,
  "sequence": 2,
  "data": {
    "devices": [
      {
        "name": "test-device",
        "address": "<redacted-address>",
        "rssi": -60,
        "mode": "ble",
        "service_uuids": [],
        "manufacturer_data": {
          "0": "AQID"
        },
        "service_data": {},
        "raw": "AQIDBA==",
        "raw_hex": "01020304",
        "raw_length": 4
      }
    ]
  }
}
```

约定：

- `devices` 是本次扫描结果数组；
- `mode` 可使用 `ble`、`classic` 或 `dual`；
- `manufacturer_data` 的 value 是原始字节 Base64，key 是厂商 ID 文本；
- `service_data` 的 value 是原始字节 Base64，key 是 Service UUID 文本；
- `raw` 如果存在，应表示完整扫描记录的原始字节，不应只放厂商数据片段；
- 地址、设备名称、服务 UUID 和广播内容可能是敏感信息，公开测试数据必须使用脱敏值。

兼容实现中也可能出现 `manufacturerData`、`serviceData`、`rawHex` 和 `rawLength` 字段。跨平台新实现建议使用 `snake_case`，接收端可按版本兼容旧字段名。

### 8.2 Wi-Fi

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "wifi",
  "timestamp": 1760000000123,
  "sequence": 3,
  "data": {
    "networks": [
      {
        "ssid": "<redacted-network>",
        "bssid": "<redacted-address>",
        "rssi": -50,
        "frequency": 2412,
        "capabilities": "<redacted-capabilities>"
      }
    ]
  }
}
```

`networks` 为空时使用 `"networks": []`。SSID、BSSID 和能力字符串不应直接使用真实环境数据发布到公开仓库。

### 8.3 蜂窝网络

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "cell",
  "timestamp": 1760000000123,
  "sequence": 4,
  "data": {
    "entries": [
      {
        "type": "LTE",
        "mcc": 0,
        "mnc": 0,
        "tac": 0,
        "ci": 0,
        "pci": 0,
        "rsrp": -90
      }
    ]
  }
}
```

可按实际数据类型扩展 `NR`、`WCDMA`、`GSM` 等条目。真实运营商、基站标识和位置关联信息属于敏感采集数据，公开示例应使用占位值或合成值。

## 9. 心跳与连接状态

心跳：

```json
{
  "type": "heartbeat",
  "timestamp": 1760000000123
}
```

服务端返回：

```json
{
  "type": "pong",
  "timestamp": 1760000000123,
  "server_time": 1760000000124
}
```

`timestamp` 是客户端发送的时间，`server_time` 是服务端响应时间。心跳会更新设备在线状态并向 Consumer 推送新的 `device_list`。

轻量 ping：

```json
{"type":"ping"}
```

服务端返回：

```json
{"type":"pong","server_time":1760000000124}
```

Consumer 的 `ping` 还会重新发送当前订阅的最新缓存数据。Collector 的 `ping` 只更新连接状态，不触发订阅回放。

设备在连接关闭、超过在线窗口或服务端检测到没有活动后会标记为离线。离线不会删除缓存数据。

## 10. 错误与重试

WebSocket 错误格式：

```json
{
  "type": "error",
  "code": "invalid_message",
  "message": "<错误说明>",
  "retryable": false
}
```

常见错误：

| code | 含义 | 建议 |
| --- | --- | --- |
| `invalid_message` | JSON、字段或消息类型不合法 | 修正请求后再发送 |
| `invalid_token` | Token 无效、禁用或撤销 | 获取有效 Token 后重新认证 |
| `unauthorized` | 当前角色不能执行该操作 | 使用正确角色或权限 |
| `device_identity_conflict` | Consumer 使用了已绑定的其他客户端标识 | 使用原绑定标识或重新创建 Token |
| `access_denied` | Consumer 未被授权访问目标 Collector | 由管理员更新授权 |
| `unknown_device` | 上传设备标识与认证身份不一致 | 修正设备绑定 |
| `sequence_rejected` | 序号没有大于缓存序号 | 修正本地序号后再发送 |
| `rate_limited` | Collector 上传频率超过限制 | 退避后按限制发送 |
| `payload_too_large` | 消息超过大小限制 | 减少单帧数据或拆分消息 |
| `connection_limit` | 服务端连接数达到上限 | 退避并等待资源释放 |
| `subscription_limit` | Consumer 订阅数量达到上限 | 减少订阅数量 |

`retryable=true` 表示可以在退避后重试，但不表示原始消息无需修正。认证失败、权限失败、身份冲突和序号错误通常不应原样重试。

## 11. 统计接口

```http
GET /api/statistics
```

查询参数：

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | ---: | --- |
| `start` | integer | `0` | 包含起点，epoch 毫秒；必须不小于 0 |
| `end` | integer | 当前时间之后的极短窗口 | 不包含终点，必须大于 `start` |
| `bucket` | integer | `60000` | 当前服务端实现会固定归一为 60000 毫秒，即 1 分钟 |

服务端拒绝空范围、倒序范围和超过 366 天的查询，返回 `422`。目前无论请求的 `bucket` 值是什么，响应中的 `bucket_ms` 都是 `60000`。

示例：

```http
GET /api/statistics?start=1760000000000&end=1760086400000&bucket=60000
```

响应：

```json
{
  "start": 1760000000000,
  "end": 1760086400000,
  "bucket_ms": 60000,
  "uploads": {
    "collector-example": [
      {"bucket":1760000000000,"count":2}
    ]
  },
  "accesses": {
    "collector-example": [
      {"bucket":1760000000000,"count":3}
    ]
  }
}
```

含义：

- `uploads`：服务端成功接受的 Collector 上传事件，按采集设备和分钟桶统计；
- `accesses`：服务端实际向 Consumer 发送的数据事件，包括实时广播和缓存回放；
- `bucket`：分钟桶起始时间，epoch 毫秒；
- `count`：该分钟桶中的事件数量；
- 没有事件的分钟不会出现在响应中，客户端绘图时可自行补零。

统计时间按事件发生时间计算，不代表设备采集时间的完整历史。统计接口只保留服务端事件记录，不提供完整原始数据检索。

## 12. 兼容性、限制与公开发布要求

- Python 运行时要求为 3.11 或更高版本；
- API 依赖 FastAPI、Pydantic、WebSocket 和 SQLite；
- Collector 和 Consumer 可以使用任意编程语言，只需遵循公开 Envelope、认证、心跳、序号和订阅约定；
- 服务端不验证所有 `data` 内部字段的业务语义，数据类型协议应由上下游另行版本化；
- Token、密码、TOTP 密钥、Cookie、真实设备标识、真实地址、位置和无线环境数据不得写入公开文档；
- 公开文档不描述具体第三方应用、第三方服务、内部系统分析记录或规避安全机制的用途；
- 生产部署应使用 HTTPS/WSS、管理员访问控制、最小网络暴露、数据库备份和日志脱敏；
- API 行为以当前运行版本为准，升级后应重新执行认证、授权、上传、缓存、广播、重连、分页、统计和资源限制测试。

## 许可证

见仓库根目录 `LICENSE`。
