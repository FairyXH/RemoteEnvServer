# RemoteEnvServer 攻击面清单

审计范围：`http://127.0.0.1:8000` 及其 WebSocket `ws://127.0.0.1:8000/ws`。本清单只记录代码、`docs/api.md` 和运行中 `/openapi.json` 实际确认的接口；未发现的接口不作为测试目标。

## 运行时边界

- 服务为 FastAPI 应用；运行时 OpenAPI 版本为 3.1.0，服务版本为 0.1.0。
- `/healthz`、`/admin/status`、`/admin/setup`、`/admin/login`、`/admin/logout`、`/admin/me` 和 `/ws` 不要求管理员 Cookie；其余管理 API 由 `remote_admin_session` HttpOnly、SameSite=Strict Cookie 保护。
- 管理会话由进程内字典保存，生命周期 8 小时；Cookie 可按 `REMOTE_ENV_COOKIE_SECURE=1` 开启 Secure 属性。
- 管理密码使用 PBKDF2-HMAC-SHA256（240000 次迭代）；登录失败按客户端 IP 记录，5 次/300 秒拒绝。
- TOTP 可选；错误验证码按客户端 IP 设置 5 秒冷却，容忍度由 0..2 个 30 秒窗口控制。
- 数据面 WebSocket 首帧必须认证。Collector Token 绑定固定 `device_id`；Consumer 默认拒绝采集端，授权在订阅、缓存回放和广播时重复检查。
- WebSocket 单条消息上限为 1 MiB；Collector 上传按设备 60 条/60 秒限流。

## HTTP API

| 方法 | 路径 | 认证 | 输入/管理功能 | 主要测试点 |
|---|---|---|---|---|
| GET | `/` | 管理会话或未登录 | Dashboard/登录/首次设置 HTML | XSS、CSP、缓存、未授权信息 |
| GET | `/healthz` | 无 | 服务健康和基础统计 | 信息泄露、资源消耗 |
| GET | `/admin/status` | 无 | 是否已配置管理员 | 信息枚举 |
| POST | `/admin/setup` | 无（仅首次） | 设置管理员密码 | 竞态、重复设置、暴力/超长输入 |
| POST | `/admin/login` | 无 | 密码/TOTP 登录，设置 Cookie | 暴力、冷却绕过、会话属性、错误泄露 |
| GET | `/admin/settings` | 管理会话 | TOTP 设置读取 | 越权 |
| POST | `/admin/settings` | 管理会话 | TOTP 开关与容忍度 | 越权、参数边界、关闭保护是否仅前端 |
| POST | `/admin/settings/totp/setup` | 管理会话 | 生成 TOTP Secret/URI/二维码 | Secret 暴露、重复初始化 |
| POST | `/admin/settings/totp/enable` | 管理会话 | 验证并启用 TOTP | Secret 篡改、验证码绕过 |
| POST | `/admin/password` | 管理会话 | 修改管理员密码 | CSRF、原密码校验、会话失效策略 |
| POST | `/admin/logout` | 无（带 Cookie 才有效） | 注销当前会话 | 重放、注销后访问 |
| GET | `/admin/me` | 无 | 返回认证/配置状态 | 信息枚举 |
| GET | `/api/dashboard` | 管理会话 | 总览、设备、统计 | 全量读取、资源消耗 |
| GET/POST | `/api/devices` | 管理会话 | 设备列表/创建设备 | 分页上限、搜索、参数注入、覆盖设备 |
| GET | `/api/clients` | 管理会话 | 客户端分页搜索 | 分页/搜索资源消耗 |
| GET | `/api/collectors` | 管理会话 | 采集端分页搜索 | 分页/搜索资源消耗 |
| POST | `/api/devices/batch` | 管理会话 | 1..500 条设备及 Token | 批量上限、原子性、重复 ID、字段类型、事务耗时 |
| PUT/DELETE | `/api/devices/{device_id}` | 管理会话 | 修改/删除设备及关联数据 | IDOR、路径特殊字符、删除级联 |
| GET | `/api/statistics` | 管理会话 | 时间范围统计 | 范围上限、bucket 是否生效、扫描/聚合耗时 |
| GET | `/api/latest-data` | 管理会话 | 最新数据缓存 | 全量读取、device_id 过滤、数据泄露 |
| GET/POST | `/api/tokens` | 管理会话 | Token 列表/创建 | 原文泄露、搜索、kind、分页、重复绑定 |
| POST | `/api/tokens/batch` | 管理会话 | Token 批量启用/禁用/删除/授权 | 越权、混合类型、ID 转换、上限、部分成功 |
| POST | `/api/tokens/{token_id}/note` | 管理会话 | 修改备注 | XSS、超长/null/类型错误 |
| POST | `/api/tokens/{token_id}/enabled` | 管理会话 | 启用/禁用并关闭会话 | IDOR、失效竞态 |
| GET/POST | `/api/tokens/{token_id}/access` | 管理会话 | Consumer 白名单/allow_all | 越权、未知设备、上限、allow_all 冲突 |
| POST | `/api/tokens/{token_id}/revoke` | 管理会话 | 撤销 Token | 会话失效、重复/不存在 ID |
| DELETE | `/api/tokens/{token_id}` | 管理会话 | 删除 Token | 会话失效、级联清理、IDOR |

## WebSocket `/ws`

首帧：`type=auth`，`role` 为 `collector` 或 `consumer`，Token 长度 1..512；Collector 还必须提供设备 ID 和注册信息。之后支持：

- `environment_data`：仅 Collector；Envelope 有协议版本、ID、数据类型、正整数时间戳、非负序号和对象 `data`。数据类型正则为 `^[a-z][a-z0-9_.-]{0,63}$`，旧序号拒绝。
- `subscribe` / `unsubscribe` / `refresh`：仅 Consumer；目标设备和最多 32 个数据类型；每个目标重复检查授权。
- `heartbeat` / `ping`：更新在线状态；Consumer `ping` 触发已订阅缓存回放。
- 错误分支：无效 JSON、未知消息、超大消息、认证失败、身份不匹配、未授权订阅、序号回退、限流。

## 静态初步风险

1. `Database.list_devices_page()` 先加载并构造全部设备，再在 Python 中过滤分页；设备规模增长后会产生全表读取、N+1 查询（每设备读取最新数据类型），是压测重点。
2. `/api/devices/batch` 使用逐项 `create_token` 与 `upsert_device`，每项独立提交；500 项批量可能产生大量事务提交，且中途失败可能部分成功。
3. `/api/tokens` 管理响应包含 `token_value` 原文。虽然管理页面需要认证且文档声明只创建时返回，但这扩大了会话/CSRF/XSS 后的 Token 暴露面。
4. `/api/devices/batch` 使用裸 `dict[str, Any]`，没有对名称、ID、类型、能力列表的完整 Schema 约束；需要测试超长字符串、非字符串列表、null、嵌套对象和重复 ID。
5. `/api/tokens/{token_id}/note` 手工 `request.json()` 并把任意值转换为字符串；需要验证 null、数组/对象和 malformed JSON 的错误处理。
6. 管理写接口依赖 Cookie，但当前代码未见 CSRF Token；SameSite=Strict 降低跨站风险，但需确认请求头/Origin 策略与浏览器场景。
7. `main.py` 默认监听 `0.0.0.0`，而本次动态测试严格只访问 127.0.0.1；部署暴露面需在报告中单独保留。
8. 删除设备会影响其绑定 Token 和活跃 WebSocket；该删除级联与会话失效必须作为同一管理操作验证。

## 既有安全控制

- SQL 查询使用参数绑定；未见 `eval`、`exec`、Shell 调用或文件操作路由。
- HTTP 响应包含 `X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`、`Cache-Control` 和 CSP。
- Pydantic 对大多数管理请求设置长度、数量和额外字段限制；批量 Token 上限 500、授权设备上限 1000、批量设备上限 500。
- 前端输出主要经过 `esc()`；原始 Token 在管理 API/HTML 中仍需按敏感数据处理。