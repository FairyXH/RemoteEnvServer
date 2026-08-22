# RemoteEnvServer 管理面变更记录

## 结论

管理 API 已增加服务端分页、搜索、Token 批量操作以及设备批量创建。Android/LSPosed 项目本身不需要新增第三方应用作用域；本次改动仅涉及通用远程服务端管理面。

## 已验证行为

- `/api/devices`、`/api/collectors`、`/api/clients` 返回资源列表与 `pagination`。
- 设备搜索匹配 `device_id`、`name`、`device_type`。
- `/api/tokens` 返回分页元数据，搜索匹配 `token_value`、`label`、`note`、`device_id`，并对这些字段忽略大小写。
- Token 管理页客户端授权弹窗按每页 15 个采集设备分页，跨页选择会保留。
- `/api/tokens/batch` 支持 `delete`、`enable`、`disable`、`authorize`；禁用/删除会调用现有 WebSocket 会话失效逻辑。
- `/api/devices/batch` 为每一项创建设备记录和对应 Token，支持 `collector` / `client` 角色。

## 验证命令

```powershell
uv run pytest -q
python -m compileall -q remote_env_server
```

本次验证结果：25 passed；compileall 通过。真实 Android 设备 `adb devices` 当前无设备，因此没有执行安装、Hook 加载或重启验证。