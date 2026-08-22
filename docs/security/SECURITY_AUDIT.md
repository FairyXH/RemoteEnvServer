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

- 管理 API `/api/tokens` 会返回数据库保存的 Token 原文；这是 Token 管理页面“重新进入可查看、复制和客户端认证”的明确产品需求，不作为漏洞。已动态验证：未认证请求返回 401，Bearer/query session 不能替代 Cookie；响应包含 `Cache-Control: no-store`、`Referrer-Policy: no-referrer`，Token 不出现在 URL、Referer、日志或异常消息路径中。剩余前提是管理员会话本身必须受到保护。
- Cookie CSRF 主要依赖 SameSite=Strict；若要抵抗同站攻击或代理配置变化，增加 Origin 校验或 CSRF token。
- 管理会话仅存内存，重启即失效且多 worker 不共享；部署多进程时需要共享会话存储或明确单 worker 约束。
- Consumer Token 首次绑定客户端 `device_id` 后，后续不同客户端 ID 会返回 `device_identity_conflict`；相同 ID 的重复连接仍允许，这是当前并发客户端设计下的可接受行为。
- 批量逐条提交仍是主要性能瓶颈；设备分页已改为 SQL 过滤/排序/分页，并对当前页批量读取 `last_data_by_type`，消除了原有全量加载和逐设备 N+1 查询。
- 统计接口当前固定按 1 分钟桶返回，这是数据面板的明确产品行为，不作为漏洞；`bucket` 参数不会改变响应桶大小。事件表长期只增不减仍是容量/可用性风险，需制定保留周期或归档策略后再实施。
- WebSocket 已实现应用层最大连接数 500、单连接订阅数 500、慢消费者 pending send 上限 100；新增连接测试脚本已覆盖 10/50/100/200/500，但本机在 200 阶段先触发 OS 握手超时，未能动态打到应用层 500 上限。
- 默认启动参数监听 `0.0.0.0`；生产部署必须由防火墙/反向代理限制暴露并启用 TLS。