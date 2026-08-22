# 安全回归记录

## 本轮新增回归

- `tests/security/test_api_input_security.py`
  - 不存在 Token 的 note 更新返回 404，不再 500。
  - malformed JSON 返回 4xx，不再 500/Traceback。
  - batch 设备拒绝 null、超长/错误类型字段和同批重复 `device_id`。
  - batch Token 的非整数 ID 返回 422，不再 500。
  - 删除设备后，活跃 Collector WebSocket 以 4001 关闭，不能继续上传。
  - Token 批量请求包含不存在 ID 时整体返回 404，已有 Token 不被部分禁用。
  - 批量设备包含已存在 ID 时整体返回 409，前置设备不被部分创建。
- `tests/security/test_auth_security.py`
  - `X-Forwarded-For` 不能绕过本地登录失败计数。
  - Bearer 和 query 参数不能替代管理员 Cookie。

## 执行结果

- 原有测试：40 passed，1 个依赖弃用 warning。
- 安全测试：6 passed，1 个依赖弃用 warning。
- `compileall remote_env_server tests`：通过。
- `git diff --check`：通过。

## 动态攻击结果

- 未授权管理 API：返回 401。
- 运行时 Cookie：HttpOnly=True、Path=/；SameSite 由当前客户端未显示，但代码明确设置 `samesite="strict"`。
- 登录错误 5 次后第 6 次返回 429；Forwarded header 不能换 IP 绕过。
- `/api/tokens/{missing}/note`、malformed JSON、batch null/duplicate/non-int 输入均已建立最小复现并修复。
- 删除设备后旧 Collector 会话失效的攻击已复现、修复并回归验证。
- Token 原文业务需求已保留；未认证访问、伪造认证、query session、Referer/cache 泄露检查已通过，分类为 Accepted Risk。
- Consumer Token 不允许跨客户端 `device_id` 重绑定；冲突返回 `device_identity_conflict`。
- RateLimiter 在新 key 到来时回收窗口外的过期 key，新增测试已通过。
- 已测试受控批量和 20 并发；未出现 5xx、timeout 或 SQLite locked。

## 尚未完全覆盖

- 连接专项脚本已实际执行 10/50/100/200/500 阶段；100 连接成功，200 阶段发生 OS 握手超时，500 阶段主要为连接拒绝，未能动态验证应用层 500 连接上限。
- 单连接订阅 501 项测试已通过，第 501 项返回 `subscription_limit`。
- 慢消费者 pending send 上限代码已加入，但本机尚未完成真实慢客户端长时间消息堆积测试。
- CPU、内存、SQLite 文件大小和锁等待未采集系统级时间序列。
- 统计事件保留、慢消费者背压仍未完成真实长连接压测，暂不标记为已修复。
- WebSocket 连接、订阅和 pending send 上限代码与回归测试已加入；真实连接测试在本机 200 并发阶段被 OS 握手能力限制，未能确认 500 个应用层连接的行为。
- CSRF 依赖 SameSite=Strict，尚未增加 Origin/CSRF token 防御；这是剩余风险。
- 管理 API `/api/tokens` 返回完整 Token 是已确认的 Accepted Risk（业务需求），不是待修复漏洞；风险边界是管理员会话、浏览器和部署链路保护。
