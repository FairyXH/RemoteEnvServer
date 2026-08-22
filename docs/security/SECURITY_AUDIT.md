# RemoteEnvServer 安全审计

## 范围与方法

审计了 README、`docs/api.md`、运行中 `/openapi.json`、FastAPI 路由、认证/会话/TOTP、SQLite 数据层、WebSocket 总线、前端 API 调用和既有测试。动态请求严格限制于 `127.0.0.1:8000`，密码只从 `REMOTE_ENV_TEST_PASSWORD` 读取。

运行时 OpenAPI 实际记录 31 个 HTTP 路由组合（含不同方法共 43 个 operation），另有 1 个 WebSocket `/ws`；完整逐项清单见 `docs/security/ATTACK_SURFACE.md`。

## 发现与修复

### 高危/中危

本轮未确认高危认证绕过、Token 越权、SQL 注入、命令注入、路径遍历或 WebSocket 访问控制绕过。

### 低/中风险输入错误处理（已修复）

1. **Token note 对不存在 ID 和 malformed JSON 产生 500**：手写 JSON 解析和异常顺序导致错误输入穿透到 `KeyError`/解析异常。现改为明确 400/422，并保留不存在资源 404。
2. **批量设备接受 null 并字符串化为 `None`**：裸 dict 输入把任意值转换为字符串。现增加批量预验证，约束 ID/名称/类型/能力列表类型、长度及同批重复 ID，重复返回 409。
3. **批量 Token 非整数 ID 产生 500**：`int()` 转换异常未捕获。现返回 422。
4. **删除设备后旧 Collector 会话仍可保持连接**：删除设备原先只删除数据库记录，没有关闭 Bus 中的活跃 Token 会话。现删除设备前收集绑定 Token，并在删除后调用 `bus.invalidate_token()`，活跃连接以 4001 关闭。
5. **批量操作存在部分成功风险**：Token 批量操作和批量设备创建原先边校验边写入，遇到后续不存在/冲突 ID 可能出现 500 或部分变更。现先完整校验 Token ID、类型和数据库已有设备/Token ID，冲突返回 404/409 且不产生前置副作用。

每个问题均先对运行服务复现，再写回归测试，修复后重新执行安全测试和完整 pytest。

## 已验证控制

- 管理 API Cookie 会话检查有效；无 Cookie、Bearer、query session 均不能访问。
- 密码 PBKDF2-HMAC-SHA256；登录失败按客户端地址限制 5 次/300 秒。
- TOTP 错误冷却逻辑和既有测试通过；管理员写 API 均要求会话。
- Collector Token 固定设备身份，Consumer 默认拒绝，授权在订阅/缓存/广播重复校验。
- SQL 使用参数绑定；未见 Shell、eval/exec 或文件路径输入面。
- HTTP 安全响应头已启用；前端显示字段主要经过 HTML escaping。
- WebSocket 消息 1 MiB 上限，上传 60/分钟/设备，Environment Envelope 和序号校验有效。
- 删除设备会使其绑定 Token 的活跃 WebSocket 会话立即失效。

## 剩余风险与建议

- 管理 API `/api/tokens` 会返回数据库保存的 Token 原文；建议改为默认仅返回 fingerprint，仅在创建响应返回原文。
- Cookie CSRF 主要依赖 SameSite=Strict；若要抵抗同站攻击或代理配置变化，增加 Origin 校验或 CSRF token。
- 管理会话仅存内存，重启即失效且多 worker 不共享；部署多进程时需要共享会话存储或明确单 worker 约束。
- 同一 Consumer Token 允许多个连接分别提交客户端 `device_id`，后绑定身份会覆盖前绑定身份；建议 Token 与客户端实例建立明确的一对一绑定或禁止已绑定 Token 改绑。
- `list_devices_page()` 的 Python 全量过滤和 N+1 查询，以及批量逐条提交，是主要性能瓶颈。
- 默认启动参数监听 `0.0.0.0`；生产部署必须由防火墙/反向代理限制暴露并启用 TLS。