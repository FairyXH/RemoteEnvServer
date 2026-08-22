# Collector 重连后的序号与错误反馈

日期：2026-08-21

## 复现

使用现有 8000 端口服务、Device ID `esp32-sim-001` 和用户提供的 Device Token 运行 `esp32/simulated_collector.py`。认证成功后每次上传都显示 `Upload failed ()`，随后重新认证。

服务端 `latest_data` 中该设备三个数据类型的最新序号均为 1474。旧脚本每次进程启动都把 `bluetooth`、`wifi`、`cell` 序号重置为 0，首帧变为 1。服务端按 `(device_id, data_type)` 要求序号严格递增，因此返回 `sequence_rejected` / `sequence is not newer`。

脚本的 `send_payload()` 只等待 `data_result`，没有处理服务端 `error` 消息，于是继续等待 5 秒超时；外层异常打印为空，掩盖了真正的协议错误。

## 修复

- 模拟 Collector 启动时使用当前毫秒时间戳作为三个数据类型的序号种子，重连时继续递增。
- `send_payload()` 遇到 `type=error` 立即抛出包含数据类型、序号、错误码和服务端消息的 `RuntimeError`。
- README 明确记录序号持久化与重连约束。
- 新增回归测试，确保服务端错误不会被等待超时吞掉。

## 验证

- 使用相同 URL、设备 ID、Token 和 5 秒间隔实际运行脚本，输出连续三轮：`uploaded bluetooth=... wifi=... cell=...`。
- RemoteEnvServer 测试：14 passed。