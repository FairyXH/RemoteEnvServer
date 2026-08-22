# RemoteEnvServer API 文档

版本：`v1`

RemoteEnvServer 是面向全平台、全设备的通用数据服务。任意设备可以通过 WebSocket 作为 Collector 上传数据，也可以作为 Consumer 订阅数据。服务端只负责认证、权限、传输、缓存和统计，不把数据生产者或消费者绑定到某个操作系统、硬件型号或具体业务项目。

## 1. 传输与通用规则

### 1.1 地址

HTTP 管理 API：

```text
http://<host>:8000
```

WebSocket 数据通道：

```text
ws://<host>:8000/ws
```

生产环境使用 TLS：

```text
wss://<host>/ws
```

### 1.2 编码

- HTTP 请求和响应：UTF-8 JSON。
- WebSocket 消息：JSON Text Frame，不是二进制 Frame。
- JSON 中不能直接传入任意二进制字节。
- 所有二进制字段必须先编码为字符串，本文明确规定为 Base64 或 HEX。
- 时间字段使用 Unix epoch 毫秒，类型为 JSON integer。
- JSON 对象字段名使用 snake_case；服务端当前会保留 `data` 中的扩展字段。
- 未知的数据类型可以直接使用新的 `data_type` 字符串，核心服务不需要修改。

### 1.3 Token

Token 原文只在创建时返回。Collector 和 Consumer 应在内存或安全凭据存储中保存 Token，不要写入普通日志。

## 2. 管理员 HTTP API

除 `/healthz`、`/admin/status`、登录/设置接口和 `/ws` 外，管理 API 都需要管理员 Cookie 会话。

### 2.1 管理员状态

```http
GET /admin/status
```

响应：

```json
{"configured": true}
```

### 2.2 首次设置密码

```http
POST /admin/setup
Content-Type: application/json
```

请求字段：

| 字段 | 类型 | 必填 | 用途 |
|---|---|---:|---|
| `password` | string | 是 | 管理员密码，至少 12 个字符 |
| `password_confirm` | string | 是 | 必须与 `password` 完全一致 |

### 2.3 登录

```http
POST /admin/login
Content-Type: application/json
```

```json
{"password":"<管理员密码>"}
```

成功后设置 HttpOnly、SameSite=Strict 管理会话 Cookie。

### 2.4 注销与当前用户

```http
POST /admin/logout
GET /admin/me
```

### 2.5 健康检查

```http
GET /healthz
```

响应中的 `stats` 用于服务存活和基础状态检查，不替代业务统计接口。

## 3. 设备管理 API

### 3.1 创建设备记录

```http
POST /api/devices
Content-Type: application/json
```

请求：

```json
{
  "device_id": "collector-001",
  "name": "实验室采集端",
  "device_type": "linux",
  "capabilities": ["bluetooth", "wifi"]
}
```

| 字段 | 类型 | 必填 | 用途 |
|---|---|---:|---|
| `device_id` | string | 是 | 设备逻辑身份，1-128 字符；必须唯一 |
| `name` | string | 是 | 展示名称 |
| `device_type` | string | 是 | 平台或硬件类型，例如 `linux`、`windows`、`android`、`sensor-gateway` |
| `capabilities` | string[] | 否 | 设备支持的数据类型；服务端会去空白、去重并排序 |

### 3.2 获取设备

```http
GET /api/devices
```

设备对象字段：

| 字段 | 类型 | 用途 |
|---|---|---|
| `device_id` | string | 设备逻辑 ID |
| `name` | string | 展示名称 |
| `device_type` | string | 设备类型 |
| `capabilities` | string[] | 能力列表 |
| `role` | string | `collector` 或 `client` |
| `online` | boolean | 当前在线状态 |
| `remote` | string | 最近 WebSocket 连接的远端地址，可能为空 |
| `last_seen` | integer/null | 最近心跳或连接活动时间，epoch 毫秒 |
| `last_data` | integer/null | 最近上传数据中的时间字段 |
| `data_count` | integer | 当前最新数据类型数量 |
| `last_data_by_type` | object | 每个数据类型最近时间 |

### 3.3 修改和删除设备

```http
PUT /api/devices/{device_id}
DELETE /api/devices/{device_id}
```

删除设备会删除其最新数据和绑定的设备 Token。删除前应确认影响范围。

### 3.4 最新数据

```http
GET /api/latest-data
GET /api/latest-data?device_id=collector-001
```

返回当前缓存中的每个设备/数据类型最新 Envelope，不代表历史数据全集。

## 4. Token API

### 4.1 创建 Token

```http
POST /api/tokens
Content-Type: application/json
```

Consumer Token：

```json
{
  "kind": "consumer",
  "label": "数据客户端"
}
```

Device Token：

```json
{
  "kind": "device",
  "device_id": "collector-001",
  "label": "采集端 Token"
}
```

字段：

| 字段 | 类型 | 必填 | 用途 |
|---|---|---:|---|
| `kind` | string | 是 | `consumer` 或 `device` |
| `device_id` | string/null | `device` 必填 | 绑定 Collector 的固定设备 ID |
| `label` | string | 否 | 管理展示名称 |

创建响应：

```json
{
  "id": 1,
  "kind": "device",
  "device_id": "collector-001",
  "token": "rev1_<secret>",
  "fingerprint": "<12-char-fingerprint>"
}
```

`token` 只在此响应返回。文档和日志中的 Token 使用 `<secret>` 或 `[REDACTED]`。

### 4.2 Token 列表

```http
GET /api/tokens
```

Token 元数据包括：

| 字段 | 类型 | 用途 |
|---|---|---|
| `id` | integer | Token 数据库 ID |
| `kind` | string | Token 类型 |
| `device_id` | string/null | 绑定设备或 Consumer 设备 ID |
| `label` | string | Token 名称 |
| `note` | string | 管理备注 |
| `enabled` | boolean | 是否允许认证 |
| `created_at` | integer | 创建时间 |
| `last_used_at` | integer/null | 最近认证使用时间 |
| `access_count` | integer | Consumer 实际接收数据事件数 |

### 4.3 启用/禁用

```http
POST /api/tokens/{token_id}/enabled
Content-Type: application/json
```

```json
{"enabled":false}
```

禁用会拒绝新的认证，并关闭该 Token 的现有 WebSocket 会话。启用后，设备或客户端必须重新连接。

### 4.4 编辑备注

```http
POST /api/tokens/{token_id}/note
Content-Type: application/json
```

```json
{"note":"办公室采集端"}
```

`note` 类型为 string，最多 500 个字符，只用于管理标记，不参与认证和授权。

### 4.5 删除和撤销

```http
POST   /api/tokens/{token_id}/revoke
DELETE /api/tokens/{token_id}
```

撤销和删除都会关闭现有会话。删除后 Token ID 和 Token 原文都不能恢复。

### 4.6 Consumer 授权

```http
GET  /api/tokens/{token_id}/access
POST /api/tokens/{token_id}/access
```

请求：

```json
{
  "allow_all": false,
  "device_ids": ["collector-001", "collector-002"]
}
```

| 字段 | 类型 | 用途 |
|---|---|---|
| `allow_all` | boolean | `true` 表示允许访问所有已知 Collector |
| `device_ids` | string[] | `allow_all=false` 时的设备白名单 |

`allow_all=true` 时 `device_ids` 必须为空。新 Consumer 默认拒绝所有设备。授权会在设备列表、订阅、缓存回放和实时广播时重复校验。

## 5. WebSocket 认证与生命周期

连接后第一条消息必须是认证消息。

### 5.1 Consumer

```json
{
  "type": "auth",
  "role": "consumer",
  "token": "rev1_<secret>"
}
```

Consumer 可选发送 `device_id` 和 `device` 元数据；服务端会为 Consumer 建立一个客户端设备记录。

### 5.2 Collector

```json
{
  "type": "auth",
  "role": "collector",
  "token": "rev1_<secret>",
  "device_id": "collector-001",
  "device": {
    "name": "通用采集端",
    "device_type": "linux",
    "capabilities": ["bluetooth", "wifi", "cell"]
  }
}
```

| 字段 | 类型 | 必填 | 用途 |
|---|---|---:|---|
| `type` | string | 是 | 固定 `auth` |
| `role` | string | 是 | `consumer` 或 `collector` |
| `token` | string | 是 | 对应 Token |
| `device_id` | string | Collector 必填 | 必须与 Device Token 绑定 ID 一致 |
| `device` | object | Collector 必填 | 设备名称、类型和能力 |
| `device.name` | string | 是 | 展示名称 |
| `device.device_type` | string | 是 | 平台/硬件类型 |
| `device.capabilities` | string[] | 否 | 能力列表 |

成功响应：

```json
{"type":"auth_result","success":true,"role":"collector","server_time":1760000000000}
```

随后发送 `device_list`。

认证失败：

```json
{
  "type":"error",
  "code":"invalid_token",
  "message":"authentication failed",
  "retryable":false
}
```

## 6. Consumer 订阅

订阅：

```json
{
  "type": "subscribe",
  "device_id": "collector-001",
  "data_types": ["bluetooth", "wifi", "cell"]
}
```

| 字段 | 类型 | 用途 |
|---|---|---|
| `type` | string | `subscribe`、`unsubscribe` 或 `refresh` |
| `device_id` | string | 目标 Collector |
| `data_types` | string[] | 要接收的数据类型 |

服务端响应：

```json
{
  "type":"subscription_result",
  "success":true,
  "device_id":"collector-001",
  "data_types":["bluetooth","cell","wifi"]
}
```

`subscribe` 和 `refresh` 可能立即返回缓存数据。实时上传会广播给所有通过授权且订阅了对应 `data_type` 的 Consumer。

## 7. 环境数据上传：通用 Envelope

只有认证成功的 Collector 可以发送 `environment_data`。

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-001",
  "data_type": "bluetooth",
  "timestamp": 1760000000123,
  "sequence": 42,
  "data": {}
}
```

字段说明：

| 字段 | JSON 类型 | 必填 | 约束与用途 |
|---|---|---:|---|
| `type` | string | 是 | 固定为 `environment_data` |
| `version` | integer | 是 | 当前协议版本为 `1` |
| `device_id` | string | 是 | 必须等于 Collector 认证时的设备 ID |
| `data_type` | string | 是 | 数据类型，例如 `bluetooth`、`wifi`、`cell`；可扩展 |
| `timestamp` | integer | 是 | 采集数据时间，Unix epoch 毫秒；不是字符串 |
| `sequence` | integer | 是 | 每个 `(device_id,data_type)` 单调递增；旧序号会被拒绝 |
| `data` | object | 是 | 类型专属 JSON 对象；空结果也应传空数组 |

服务端行为：

1. 校验 Envelope。
2. 校验 `device_id` 与认证身份一致。
3. 校验该设备/数据类型的 `sequence` 大于缓存序号。
4. 保存最新数据和上传事件。
5. 返回 `data_result`。
6. 广播给所有匹配授权和订阅条件的 Consumer。

成功确认：

```json
{
  "type":"data_result",
  "success":true,
  "device_id":"collector-001",
  "data_type":"bluetooth",
  "sequence":42
}
```

### 7.1 二进制字段的强制编码规则

JSON 不能直接表示任意二进制字节。本 API 对二进制字段采用以下规则：

- **完整原始字节**：使用 `raw` 字段，值为标准 Base64 字符串。
- **诊断或人工查看表示**：使用 `raw_hex` 或兼容字段 `rawHex`，值为偶数长度的十六进制字符串；每两个 HEX 字符表示一个字节，不带 `0x` 前缀。
- **长度**：使用 `raw_length` 或兼容字段 `rawLength`，值为原始二进制字节数，不是 Base64 字符串长度，也不是 HEX 字符数。
- `raw`、`raw_hex/rawHex`、`raw_length/rawLength` 必须描述同一份原始字节；若同时发送，长度必须一致。
- `manufacturer_data`、`service_data` 可以使用结构化对象；其中每个 value 若表示原始字节，必须明确使用 Base64 字符串，不能把二进制直接塞进 JSON。
- 本服务当前保留 `manufacturerData`/`serviceData` 与 `rawHex`/`rawLength` 兼容命名；跨平台新实现推荐使用文档中的 snake_case 命名，并由 Consumer 同时兼容两种命名。

## 8. Bluetooth 数据格式

`data_type` 必须为：

```text
bluetooth
```

推荐请求：

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-001",
  "data_type":"bluetooth",
  "timestamp":1760000000123,
  "sequence":42,
  "data":{
    "devices":[
      {
        "name":"Beacon-001",
        "address":"AA:BB:CC:DD:EE:FF",
        "rssi":-65,
        "mode":"dual",
        "classic_rssi":-68,
        "class_of_device":2360324,
        "tx_power":-4,
        "service_uuids":["0000180d-0000-1000-8000-00805f9b34fb"],
        "manufacturer_data":{
          "76":"EjQ="
        },
        "service_data":{
          "0000180d-0000-1000-8000-00805f9b34fb":"AQIDBA=="
        },
        "raw":"AgEGCv9MAAIVyRGrI7+gVP5VHmrmAAHF",
        "raw_hex":"0201060AFF4C0002151112131415161718190001C5",
        "raw_length":24
      }
    ]
  }
}
```

Bluetooth 字段：

| 字段 | JSON 类型 | 含义与传递方式 |
|---|---|---|
| `devices` | object[] | 本次扫描发现的设备列表 |
| `name` | string/null | 广播名称或平台解析出的名称；未知时可为 `null` |
| `address` | string | 蓝牙地址文本，通常为冒号分隔 MAC；隐私地址按采集端实际值传输 |
| `rssi` | integer | 当前接收信号强度，单位 dBm，通常为负数 |
| `mode` | string/null | `ble`、`classic` 或 `dual`；仅用于说明设备能力/来源 |
| `classic_rssi` | integer/null | 经典蓝牙链路 RSSI，单位 dBm；未知时为 `null` |
| `class_of_device` | integer/null | Bluetooth Class of Device 原始数值，不是字符串名称 |
| `tx_power` | integer/null | 广播或发射功率，单位 dBm |
| `uuid` | string/null | 单个服务或 Beacon UUID 的文本形式 |
| `service_uuids` | string[] | 服务 UUID 文本数组 |
| `manufacturer_data` | object | 厂商 ID 到厂商原始字节的映射；key 推荐为十进制厂商 ID 字符串，value 必须是 Base64 |
| `manufacturerData` | object | `manufacturer_data` 的兼容 camelCase 名称 |
| `service_data` | object | Service UUID 到原始 service data 字节的映射；value 必须是 Base64 |
| `serviceData` | object | `service_data` 的兼容 camelCase 名称 |
| `raw` | string | **完整 ScanRecord/广告记录字节的标准 Base64**，不是名称、不是 JSON、不是 Base64URL、不是截断的 manufacturer data |
| `raw_hex` / `rawHex` | string | 与 `raw` 相同字节的 HEX 诊断表示，不带 `0x` |
| `raw_length` / `rawLength` | integer | `raw` 解码后的字节数 |

### raw 到底是什么

`raw` 是采集端拿到的完整蓝牙扫描记录字节序列，例如 BLE Advertisement/Scan Response 中按 AD 结构排列的原始记录。上传时：

1. 取得原始 byte array；
2. 使用标准 Base64 编码；
3. 将编码结果作为 JSON string 放入 `devices[i].raw`。

Python：

```python
import base64
raw = base64.b64encode(raw_bytes).decode("ascii")
```

Java/Kotlin：

```kotlin
val raw = Base64.encodeToString(rawBytes, Base64.NO_WRAP)
```

不要上传：

```json
{"raw":[2,1,6]}
```

也不要把以下内容误当完整 RAW：

- 只有 Manufacturer Specific Data 的 payload；
- 只有 UUID 的结构化对象；
- 设备名称字符串；
- Base64URL（`-`、`_` 替代 `+`、`/`）但未明确约定；
- 已截断的 ScanRecord。

如果采集库只能得到 manufacturer data，仍可以上传 `manufacturer_data`，但不得声称它是完整 `raw`；此时应省略 `raw` 或明确标记原始记录不可用。

### manufacturer_data 是什么

`manufacturer_data` 是蓝牙 Manufacturer Specific Data AD 结构中的厂商自定义 payload，不等于完整广播。它是一个映射：

```json
"manufacturer_data": {
  "76": "EjQ="
}
```

- `76` 是厂商 ID 的十进制字符串示例；
- `EjQ=` 是原始 payload bytes 的标准 Base64；
- 不要把 Base64 解码后的二进制直接放入 JSON；
- 如果需要可读诊断，可以额外增加 `manufacturer_data_hex`，但它不能替代 Base64 规范字段。

### service_data 是什么

`service_data` 是按 Service UUID 组织的服务数据 AD payload：

```json
"service_data": {
  "0000180d-0000-1000-8000-00805f9b34fb": "AQIDBA=="
}
```

- key 是 Service UUID 文本；
- value 是该服务数据原始 bytes 的标准 Base64；
- 它不是完整 ScanRecord；
- 多个 Service UUID 可以同时存在。

### 空蓝牙结果

```json
"data": {"devices": []}
```

仍然必须递增 `sequence` 并发送完整 Envelope。

## 9. WiFi 数据格式

`data_type`：

```text
wifi
```

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-001",
  "data_type":"wifi",
  "timestamp":1760000000123,
  "sequence":8,
  "data":{
    "raw":"c2Nhbi1yZXN1bHQ=",
    "networks":[
      {
        "ssid":"ExampleWiFi",
        "bssid":"11:22:33:44:55:66",
        "rssi":-52,
        "frequency":2412,
        "capabilities":"[WPA2-PSK-CCMP]"
      }
    ]
  }
}
```

| 字段 | JSON 类型 | 用途 |
|---|---|---|
| `raw` | string/null | 若表示原始扫描结果，必须是原始 bytes 的标准 Base64；若只是文本摘要，应改用明确的 `raw_text`，不要伪装成二进制 raw |
| `networks` | object[] | 扫描到的 WiFi 网络 |
| `ssid` | string/null | 网络名称；不可见 SSID 可为空字符串 |
| `bssid` | string/null | AP MAC 文本 |
| `rssi` | integer/null | 信号强度 dBm |
| `frequency` | integer/null | 频率 MHz，例如 2412、5180 |
| `capabilities` | string/null | 平台返回的能力描述 |

空结果：`"networks": []`。

## 10. Cell 数据格式

`data_type`：

```text
cell
```

```json
{
  "type":"environment_data",
  "version":1,
  "device_id":"collector-001",
  "data_type":"cell",
  "timestamp":1760000000123,
  "sequence":5,
  "data":{
    "raw":"AQID",
    "entries":[
      {
        "type":"LTE",
        "mcc":460,
        "mnc":11,
        "tac":12345,
        "ci":240160428,
        "pci":428,
        "rsrp":-95
      }
    ]
  }
}
```

| 字段 | JSON 类型 | 用途 |
|---|---|---|
| `raw` | string/null | 若为二进制原始数据，必须是标准 Base64；不能直接传 byte array |
| `entries` | object[] | 小区条目；可以包含 LTE、NR、WCDMA、GSM 等不同类型 |
| `type` | string | 无线制式或平台类型 |
| `mcc` | integer/string | 移动国家码；跨平台保持同一类型，推荐 integer |
| `mnc` | integer/string | 移动网络码；推荐 integer |
| `tac` | integer/null | LTE/NR 跟踪区码 |
| `ci` | integer/null | LTE Cell Identity |
| `nci` | integer/null | NR Cell Identity，可能超过 32 位，JSON 中使用 integer |
| `pci` | integer/null | 物理小区 ID |
| `lac` | integer/null | GSM/WCDMA 位置区码 |
| `cid` | integer/null | GSM/WCDMA 小区 ID |
| `arfcn` | integer/null | 信道号 |
| `rsrp` | integer/null | 参考信号接收功率 dBm |
| `rsrq` | integer/null | 参考信号接收质量 dB |
| `rssi` | integer/null | 接收信号强度 |

未知字段可保留在 entry 中，服务端不会丢弃 `data` 内扩展字段。空结果：`"entries": []`。

## 11. 心跳与刷新

心跳：

```json
{"type":"heartbeat","timestamp":1760000000123}
```

或：

```json
{"type":"ping"}
```

服务端返回 `pong`，并更新连接活跃时间。Consumer 的 `ping` 还会触发已授权订阅的缓存回放。

刷新：

```json
{
  "type":"refresh",
  "device_id":"collector-001",
  "data_types":["bluetooth","wifi"]
}
```

## 12. 错误与重试

常见错误：

| code | 含义 | 是否可重试 |
|---|---|---:|
| `invalid_message` | JSON 或字段校验失败 | 否，修正数据后再发 |
| `invalid_token` | Token 无效、禁用或撤销 | 否，重新获取有效 Token |
| `access_denied` | Consumer 未获授权 | 否，等待管理员授权 |
| `sequence_rejected` | 序号不大于缓存序号 | 否，修正本地序号 |
| `rate_limited` | 上传频率超过限制 | 是，退避后重试 |
| `payload_too_large` | 消息超过服务端大小限制 | 否，应拆分或压缩业务数据 |
| `unknown_device` | 上传设备 ID 与认证身份不一致 | 否，修正身份绑定 |

## 13. 统计接口

```http
GET /api/statistics?start=<epoch_ms>&end=<epoch_ms>&bucket=<bucket_ms>
```

- `start`：包含起点；epoch 毫秒。
- `end`：不包含终点；epoch 毫秒。
- 最大查询范围 366 天。
- `bucket`：聚合桶大小，服务端限制在 1 小时到 24 小时；数据面板当前按小时查询，7 天和 30 天仅减少横轴标签密度，不降低统计精度。

响应：

```json
{
  "start": 1760000000000,
  "end": 1760086400000,
  "bucket_ms": 3600000,
  "uploads": {
    "collector-001": [
      {"bucket":1760000000000,"count":12}
    ]
  },
  "accesses": {
    "collector-001": [
      {"bucket":1760000000000,"count":24}
    ]
  }
}
```

`uploads` 统计成功接收的上传事件；`accesses` 统计服务端实际发送给 Consumer 的数据事件，包括实时广播和缓存回放。
