# Remote Environment Protocol v1 - Server Notes

服务端实现遵循 Android 工程中的
`ZhangVirtualEnv/docs/remote-environment/protocol.md`。核心约定：

- WebSocket `/ws`，JSON text frame。
- `consumer` Token 只允许订阅设备数据。
- `device` Token 必须绑定 `device_id`，只允许该设备上传。
- `environment_data` 是通用 envelope；服务器不解析 `data` 内部业务字段。
- `latest_data` 保存每个设备和数据类型的最近一份 envelope。
- 消费者订阅后先收到缓存，再收到实时推送。
- 设备 Token 轮换不改变 `device_id`。
- 未认证、超大消息、错误序列和超过频率限制的消息被拒绝。
