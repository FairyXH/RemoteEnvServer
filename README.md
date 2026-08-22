# RemoteEnvServer

RemoteEnvServer 是面向全平台、全设备的通用实时数据服务。

任意平台或设备都可以作为：

- **采集端 Collector**：通过 WebSocket 上传结构化数据；
- **客户端 Consumer**：订阅并接收一个或多个采集端的数据；
- **服务端部署节点**：运行认证、设备管理、缓存、广播和统计服务。

服务端不绑定 Android、ZhangVirtualEnv、ESP32 或某一种业务场景。数据类型采用可扩展的 JSON Envelope，现有示例包括 Bluetooth、WiFi、Cell，也可以扩展 GNSS、传感器、网络、工业设备等数据。

## 功能

- Collector / Consumer Token 认证
- 多采集端、多客户端、多对多授权
- 一个采集端向所有获授权客户端广播
- WebSocket 实时上传、订阅、缓存回放和刷新
- 设备在线状态、连接地址和最近数据管理
- SQLite 最新数据缓存、上传事件和访问事件统计
- 时间范围统计与设备趋势图（统计数据按分钟聚合；趋势图保留真实分钟桶，使用受约束的 Monotone Cubic 平滑曲线、设备图例和连续悬停指示线；悬停在非原始桶时明确标记估算值）
- Dashboard 管理页面
- 设备与 Token 列表支持服务端分页和按设备 ID、名称、备注、Token 搜索（忽略大小写）
- 数据统计 API 和数据面板的统计桶固定为 1 分钟，趋势图横轴与悬停时间使用同一实际数据域。
- 数据面板的 24 小时、7 天、30 天范围均保留分钟级数据；7 天和 30 天只减少横轴标签显示密度（分别约每 6 小时、每 24 小时显示一个标签）。
- Token 管理页客户端授权弹窗按每页 15 个采集设备分页，跨页勾选状态会保留
- 客户端授权设备以响应式小卡片网格展示，卡片突出设备名称、ID、在线状态和设备类型
- Token 支持批量删除、启用、禁用和客户端授权
- `/api/devices/batch` 支持批量创建设备及其 Token，可由客户端生成递增 ID 和名称后提交

### 管理 API 示例

设备与客户端列表支持 `q`、`page`、`page_size` 参数；Token 列表额外支持 `kind`。搜索会匹配设备 ID、名称、Token 标签、备注和 Token 文本。

```http
GET /api/devices?q=lab&page=1&page_size=25
GET /api/tokens?q=collector&kind=device&page=1&page_size=25
POST /api/tokens/batch
Content-Type: application/json

{"ids":[1,2],"action":"disable"}
```

批量创建设备时，每项会生成对应的 `device` 或 `consumer` Token，并返回创建结果；调用方应安全保存响应中的 Token 原文。

## 启动

```powershell
uv sync --extra test
uv run python main.py --host 0.0.0.0 --port 8000 --db .\data\remote_env.sqlite3
```

管理页面：

```text
http://127.0.0.1:8000/
```

WebSocket：

```text
ws://<host>:8000/ws
```

生产环境应通过 TLS 反向代理使用 `wss://`，不要直接暴露明文 `ws://`。

## 数据模型

所有上传数据都使用统一 Envelope：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-001",
  "data_type": "bluetooth",
  "timestamp": 1760000000000,
  "sequence": 123,
  "data": {}
}
```

`data` 是具体类型的 JSON 对象。服务端保存和转发其内容，不要求核心服务理解所有业务字段。二进制内容必须先按照 API 文档编码为 Base64 或 HEX 字符串，不能直接放入 JSON。

## 安全与权限

- `device` Token 只能作为 Collector 使用，并绑定固定 `device_id`。
- `consumer` Token 默认拒绝所有采集端，管理员显式授权后才能订阅。
- 禁用或删除 Token 会关闭该 Token 的现有 WebSocket 会话。
- Token 原文只在创建响应中返回；普通日志不记录 Token 原文。
- 管理 API 需要管理员会话。
- `/admin/settings` 返回 TOTP 启用状态与时间漂移容忍度。
- 设置页提供 Authenticator 扫码启用流程：服务端生成 `otpauth://` URI 与二维码，必须验证正确的 6 位验证码后才保存密钥并启用。
- 设置页保留已启用的 TOTP 勾选状态；再次点击会弹出关闭确认，确认按钮倒计时 5 秒后才可用。
- 设置页支持使用原密码、新密码和确认密码修改管理员登录密码。
- 管理员登录密码正确且 TOTP 启用时，仍需输入当前 Authenticator 6 位验证码；容忍度支持禁用、30 秒和 60 秒。
- TOTP 登录验证码错误后，服务端强制冷却 5 秒；冷却期内再次提交返回 429。
## 目录

```text
RemoteEnvServer/
├── main.py
├── remote_env_server/
│   ├── app.py       HTTP API 与 Dashboard
│   ├── bus.py       WebSocket 认证、上传、订阅和广播
│   ├── database.py  SQLite 持久化
│   └── models.py    协议模型与参数校验
├── tests/
├── docs/
│   └── api.md       完整 API 与数据格式说明
└── pyproject.toml
```

完整协议、字段类型和传输编码见 [`docs/api.md`](docs/api.md)。
