# RemoteEnvServer

RemoteEnvServer 是一个通用的物联网信息采集服务端，为 Android 测试框架、嵌入式采集设备和其他受控测试节点提供结构化数据接入、授权订阅、实时转发、缓存与统计能力。

服务端不绑定具体平台、设备品牌或业务场景。采集端通过 WebSocket 上传结构化信息，订阅客户端在获得授权后接收一个或多个采集端的数据。公开文档中的设备和数据仅作为协议示例，不代表真实部署对象。

## 定位与边界

- **采集端 Collector**：上传位置、无线网络、蜂窝网络、Bluetooth/BLE、传感器或其他物联网信息；
- **订阅端 Consumer**：订阅被授权的采集端，获取最新数据或实时数据流；
- **服务端**：负责认证、设备管理、权限关系、连接管理、广播、缓存和统计；
- **Android 测试集成**：向受控的 Android 测试环境提供可复现的结构化信息快照。

RemoteEnvServer 只负责信息采集与传输，不负责解释所有业务字段，也不替代 Android 端的 API 校验、设备权限管理或测试结论判断。

## 功能

- Collector / Consumer Token 认证；
- 一个采集端向多个已授权订阅端广播；
- 多采集端、多订阅端和多对多授权关系；
- WebSocket 实时上传、订阅、心跳、ACK、序号和断线恢复；
- 最新数据缓存与按设备、数据类型查询；
- 上传事件、访问事件、设备在线状态和数据新鲜度统计；
- 时间范围统计、分钟级聚合和多设备趋势展示；
- Dashboard 管理页面，支持浅色/深色主题；
- 设备与 Token 的分页、搜索、批量创建、启用、禁用、删除和授权管理；
- SQLite 持久化，便于本地开发、测试和小规模部署；
- 对输入字段、分页参数、设备标识和授权关系执行服务端校验。

## 系统架构

```text
┌──────────────────────────────┐
│ 物联网采集设备 / 测试节点      │
│ Collector                     │
└──────────────┬───────────────┘
               │ WebSocket + Token
┌──────────────▼───────────────┐
│ RemoteEnvServer               │
│ FastAPI / WebSocket           │
│ 认证、权限、广播、缓存、统计   │
└──────────────┬───────────────┘
               │ HTTPS / WebSocket
┌──────────────▼───────────────┐
│ 管理员控制台 / Consumer       │
│ 设备管理、订阅、数据与趋势      │
└──────────────────────────────┘
```

代码按职责分为：

- `remote_env_server/app.py`：HTTP API、管理页面、会话和管理操作；
- `remote_env_server/bus.py`：WebSocket 认证、上传、订阅、ACK、心跳和广播；
- `remote_env_server/database.py`：SQLite 初始化、设备、Token、缓存和统计持久化；
- `remote_env_server/models.py`：请求模型、协议字段和输入校验；
- `main.py`：命令行启动入口。

## 数据模型

上传数据使用可扩展的 JSON Envelope：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "sensor",
  "timestamp": 1760000000000,
  "sequence": 1,
  "data": {}
}
```

字段说明：

- `type`：消息类别；
- `version`：协议版本；
- `device_id`：采集端标识；
- `data_type`：数据类型，例如 `sensor`、`wifi`、`bluetooth` 或 `cell`；
- `timestamp`：采集时间，单位由协议约定；
- `sequence`：采集端递增序号，用于检测丢帧和重复帧；
- `data`：具体数据对象，服务端保存并转发其结构化内容。

二进制字段应在进入 JSON 前按协议编码为 Base64 或 HEX。设备标识、位置、网络标识和采集数据可能包含敏感信息，测试环境应使用脱敏样例并设置合理的数据保留策略。

## Token 与权限模型

- `device` Token 绑定采集端标识，只能用于上传；
- `consumer` Token 用于订阅，默认不授权任何采集端；
- 管理员显式授权后，Consumer 才能接收指定采集端数据；
- 禁用或删除 Token 会关闭其现有 WebSocket 会话；
- Token 原文只在创建操作的响应中返回，普通日志不记录原文；
- 管理 API 需要管理员会话；
- 管理员支持密码修改和可选的 TOTP 二次验证；
- TOTP 启用必须完成扫码配置和一次有效验证码确认，错误验证码会触发短暂冷却。

生产部署应使用 HTTPS/WSS、强管理员密码、独立数据库权限、最小网络暴露面和定期备份。不要把 Token、密码、TOTP 密钥或真实采集数据提交到公开仓库。

## 启动

需要 Python 3.12+ 和 `uv`：

```powershell
uv sync --extra test
uv run python main.py --host 127.0.0.1 --port 8000 --db .\data\remote_env.sqlite3
```

管理页面：

```text
http://127.0.0.1:8000/
```

WebSocket 接入地址：

```text
ws://<host>:8000/ws
```

### 反向代理与目录前缀

服务端支持部署在反向代理目录下，例如 `https://example.test/remote-env/`。代理应将
`/remote-env/` 转发到本服务的 `/`，并保留以下请求头：

```text
X-Forwarded-Prefix: /remote-env
X-Forwarded-Proto: https
```

如果反代将 `/envser` 前缀原样转发给后端，而不是先剥离前缀，启动服务时必须配置：

```powershell
$env:REMOTE_ENV_PREFIX = "/envser"
uv run python main.py --host 127.0.0.1 --port 8000 --db .\data\remote_env.sqlite3
```

也可以使用命令行参数 `--prefix /envser`。该配置同时支持 HTTP API 和 WebSocket。

HTTP 管理地址使用 `https://example.test/remote-env/`；WebSocket 地址使用
`wss://example.test/remote-env/ws`。模拟采集器也接受管理地址形式的
`http://example.test/remote-env/` 或 `https://example.test/remote-env/`，会自动转换为
对应的 WebSocket 地址。不要把 `/api` 或 `/ws` 拼到域名根部。

部署到非本机网络时，应在 TLS 反向代理后使用 `wss://`，并通过防火墙或网络策略限制管理接口和 WebSocket 接入范围。

## 管理 API

设备、客户端和 Token 列表支持服务端分页与大小写不敏感搜索：

```http
GET /api/devices?q=example&page=1&page_size=25
GET /api/collectors?q=example&page=1&page_size=15
GET /api/clients?q=example&page=1&page_size=15
GET /api/tokens?q=example&kind=device&page=1&page_size=15
```

常用管理操作包括：

- `POST /api/devices`、`POST /api/clients`：创建设备记录；
- `POST /api/devices/batch`：批量创建设备及对应 Token；
- `POST /api/tokens`：创建采集端或订阅端 Token；
- `POST /api/tokens/{id}/enabled`：启用或禁用 Token；
- `POST /api/tokens/{id}/access`：配置 Consumer 可访问的采集端；
- `POST /api/tokens/batch`：批量执行 Token 管理操作；
- `GET /api/latest-data`：读取最新数据摘要；
- `GET /api/statistics`：读取时间范围统计和趋势数据。

具体字段以当前版本的 OpenAPI 响应和测试契约为准。批量创建接口限制单次数量并拒绝重复设备标识。

## 采集端与订阅端流程

### 采集端

1. 管理员创建采集设备和 `device` Token；
2. 采集端使用 Token 建立 WebSocket；
3. 按 Envelope 上传带有时间戳和递增序号的数据帧；
4. 处理服务端 ACK、心跳、错误和重连；
5. 通过最新数据时间和序号确认数据链路持续更新。

### 订阅端

1. 管理员创建 `consumer` Token；
2. 为该 Token 授权一个或多个采集端；
3. 订阅端建立 WebSocket 并订阅授权数据；
4. 使用数据类型、时间戳和序号判断数据是否新鲜；
5. 服务端返回权限错误或连接关闭时停止使用旧快照，并记录原因。

## 测试流程

服务端测试覆盖协议、认证、输入校验、资源限制、数据库状态、WebSocket 生命周期和负载行为：

```powershell
uv sync --extra test
uv run pytest -q
```

推荐验证顺序：

1. 启动临时实例并使用独立测试数据库；
2. 验证管理员初始化、登录和 Token 生命周期；
3. 创建采集端与订阅端，确认默认拒绝和显式授权；
4. 上传多种数据类型，检查 ACK、序号、缓存和广播；
5. 断开并重连采集端、订阅端，确认在线状态与旧数据处理；
6. 验证分页、搜索、批量操作和统计聚合；
7. 执行安全与负载测试，确认输入边界、连接数和消息大小受控；
8. 检查日志不包含 Token、密码、TOTP 密钥和不必要的原始采集数据。

测试文件位于 `tests/`，包括服务行为、设备模拟、认证、API 输入、资源限制和负载测试。公开 README 直接展开上述架构与流程，不依赖内部分析文档才能理解基本使用。

## 兼容性与部署说明

- Python 3.12+；
- FastAPI、Uvicorn、WebSocket 和 SQLite；
- Collector 与 Consumer 只需实现公开 Envelope、认证、心跳、ACK、序号和订阅流程，不限定编程语言或硬件平台；
- 数据类型采用开放字段结构，新增数据类型不应破坏既有 Envelope；
- 长时间部署应监控数据库大小、连接数、消息速率、最新数据延迟、错误率和磁盘空间；
- 生产环境建议使用外部 TLS 终止、进程管理器、备份和访问控制；
- 服务端不保证采集数据本身的真实性，使用者应在采集端和 Android 测试端分别完成来源与格式校验。

## 目录

```text
RemoteEnvServer/
├── main.py
├── remote_env_server/
│   ├── app.py
│   ├── bus.py
│   ├── database.py
│   └── models.py
├── esp32/                 # 设备模拟与示例，不包含真实凭据
├── tests/                 # 功能、安全和负载测试
├── pyproject.toml
└── README.md
```

## 公开发布说明

本项目定位为物联网信息采集服务端，仅用于受控设备的数据采集、传输、调试、自动化测试和兼容性验证。公开材料不包含具体第三方应用、第三方服务名称、真实部署地址、真实设备标识、认证凭据或内部安全分析细节。使用者应确保采集设备、数据和订阅关系均处于合法授权范围内。

## 许可证

见仓库根目录 `LICENSE`。
