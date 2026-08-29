# RemoteEnvServer

RemoteEnvServer 是一个面向受控设备和自动化测试节点的实时环境数据服务端。它以 FastAPI、WebSocket 和 SQLite 为基础，为采集端提供认证与上传通道，为订阅端提供授权后的实时数据流，同时保存最新快照并生成上传、访问和设备状态统计。

本文从使用者和维护者的角度说明服务的边界、架构、部署方式、反向代理配置、数据流程和验证方法。示例中的域名、设备标识、Token 和数据均为占位值，不应替换为真实凭据后直接公开。

## 1. 服务定位

服务由三类角色组成：

- **Collector**：持有 `device` Token，通过 WebSocket 上传环境数据；
- **Consumer**：持有 `consumer` Token，在管理员授权后订阅一个或多个 Collector；
- **Administrator**：通过管理页面和受保护 HTTP API 管理 Token、设备、授权和统计。

服务端负责认证、权限判断、连接生命周期、数据广播、最新数据缓存和统计持久化；它不解释 `data` 对象中的业务字段，也不替代采集端或消费端对数据来源、格式和时效性的校验。

## 2. 能力概览

- Collector / Consumer Token 认证与启停控制；
- Consumer 默认拒绝访问，支持指定 Collector 或全部 Collector 授权；
- 一个 Collector 向多个已授权 Consumer 独立广播；
- WebSocket 认证、订阅、取消订阅、缓存回放、心跳、ACK 和断线恢复；
- 保存每个设备和数据类型的最新 Envelope；
- 记录上传事件与 Consumer 实际访问事件；
- 按时间范围查询统计并进行分钟级聚合；
- 管理页面支持设备、Token、授权、分页、搜索、批量操作和趋势查看；
- SQLite 持久化，适合本地开发、集成测试和小规模受控部署；
- 反向代理目录前缀兼容，包括 HTTP API、页面、Cookie 和 WebSocket。

## 3. 架构与数据流

```text
Collector
    |  WebSocket + device Token
    v
RemoteEnvServer
    |-- authentication and authorization
    |-- device/session registry
    |-- latest-data cache
    |-- upload/access statistics
    |
    +--> Consumer WebSocket sessions
    +--> Administrator HTTPS console/API
```

主要代码职责：

```text
main.py                         CLI 启动入口
remote_env_server/app.py        HTTP API、页面、管理员会话
remote_env_server/bus.py        WebSocket、认证、订阅、广播、ACK
remote_env_server/database.py   SQLite、设备、Token、缓存、统计
remote_env_server/models.py     请求模型和字段校验
esp32/                          模拟 Collector 与设备示例
tests/                          功能、安全、资源和负载测试
docs/api.md                     HTTP API 与 WebSocket 协议参考
```

## 4. 数据格式

上传消息使用可扩展的 JSON Envelope：

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "wifi",
  "timestamp": 1760000000000,
  "sequence": 1,
  "data": {
    "networks": [
      {"ssid": "test-network", "bssid": "02:00:00:00:00:01"}
    ]
  }
}
```

`timestamp` 使用 Unix epoch 毫秒；`sequence` 建议使用发送时的 Unix epoch 毫秒值，并且对同一 `device_id + data_type` 必须严格递增，进程重启、断线重连和重新上传不得重置为 `0`。服务端用它识别重复或乱序消息；同一毫秒发送多条消息时必须使用 `last_sequence + 1`。二进制内容必须在 JSON 中编码为 Base64 或 HEX。服务端保存和转发 `data` 的扩展字段，不应依赖固定字段白名单。WiFi、Bluetooth/BLE、蜂窝基站、GNSS/GPS、传感器和 SIM 数据的推荐字段格式见 `docs/api.md` 的“数据模型和字段字典”。

## 5. 安装与启动

要求：

- Python 3.12 或更高版本；
- `uv`；
- 可写的 SQLite 数据目录；
- 生产部署时使用反向代理、HTTPS/WSS 和进程管理器。

安装依赖并运行：

```bash
uv sync --extra test
uv run python main.py \
  --host 127.0.0.1 \
  --port 8000 \
  --db ./data/remote_env.sqlite3
```

启动参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--host` | `0.0.0.0` | 监听地址 |
| `--port` | `8000` | 监听端口 |
| `--db` | `./data/remote_env.sqlite3` | SQLite 文件 |
| `--prefix` | 空 | 后端保留外部反代目录时的前缀，例如 `/envser` |

开发环境地址：

```text
Dashboard: http://127.0.0.1:8000/
WebSocket: ws://127.0.0.1:8000/ws
```

首次打开页面时设置管理员密码。密码至少 12 个字符。生产环境应使用独立密码、HTTPS、受限网络暴露和定期备份。

## 6. 反向代理部署

反向代理必须同时满足三件事：

1. 页面、HTTP API 和 WebSocket 使用同一个公开目录；
2. 页面请求不能把 `/api` 或 `/admin` 解析到域名根部；
3. WebSocket Upgrade、Host 和转发协议头必须保留。

### 6.1 推荐模式：代理剥离目录前缀

这是最简单的部署方式。公开地址为 `/envser/`，代理将请求转换为后端根路径：

```text
外部 /envser/admin/login  ->  后端 /admin/login
外部 /envser/ws           ->  后端 /ws
```

Nginx 配置：

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 80;
    server_name example.test;

    location = /envser {
        return 301 /envser/;
    }

    location ^~ /envser/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_http_version 1.1;

        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Forwarded-Port $server_port;
        proxy_set_header X-Forwarded-Prefix /envser;

        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
```

此模式下启动服务时不需要 `--prefix`：

```bash
uv run python main.py --host 127.0.0.1 --port 8000 --db ./data/remote_env.sqlite3
```

### 6.2 兼容模式：代理保留目录前缀

如果代理把 `/envser/admin/login` 原样发送给后端，必须告诉服务端在路由匹配前剥离目录：

```bash
uv run python main.py \
  --host 127.0.0.1 \
  --port 8000 \
  --prefix /envser \
  --db ./data/remote_env.sqlite3
```

也可以设置环境变量：

```bash
export REMOTE_ENV_PREFIX=/envser
```

该模式同时支持 `/envser/api/...`、`/envser/admin/...` 和 `/envser/ws`。不要在同一链路中一部分请求剥离前缀、另一部分请求保留前缀，除非明确使用兼容模式并验证所有路径。

### 6.3 页面与 Cookie 规则

管理页面使用文档相对路径，例如 `./admin/login`、`./api/dashboard`，因此必须从带结尾斜杠的目录打开：

```text
正确: https://example.test/envser/
避免: https://example.test/envser
```

服务端会把无斜杠目录重定向到带斜杠目录。管理员 Cookie 使用 HttpOnly、SameSite=Strict 和根路径 `Path=/`；生产环境应通过 HTTPS 使用管理页面，并设置 `REMOTE_ENV_COOKIE_SECURE=1`。

### 6.4 反代验证

先验证后端：

```bash
curl -i http://127.0.0.1:8000/healthz
curl -i http://127.0.0.1:8000/admin/status
```

再验证公开路径：

```bash
curl -i https://example.test/envser/healthz
curl -i https://example.test/envser/admin/status
```

如果公开请求出现网关或隧道服务的 `501`，说明请求尚未到达 Nginx/FastAPI；如果返回 FastAPI 的 `{"detail":"Not Found"}`，检查代理是否剥离了前缀以及服务是否使用了匹配的 `--prefix`。

## 7. 使用流程

### Collector

1. 管理员创建 `device` Token；
2. Collector 以 `/ws` 或 `/envser/ws` 建立 WebSocket；
3. 第一条消息发送 `role=collector` 的 `auth`；
4. 认证成功后上传 `environment_data`；
5. 根据 ACK、序号、心跳和重连结果判断链路状态。

### Consumer

1. 管理员创建 `consumer` Token；
2. 在授权接口中选择 Collector；
3. Consumer 以 `role=consumer` 认证；
4. 从 `device_list` 确认可见设备；
5. 发送 `subscribe`，接收实时数据或缓存回放。

新 Consumer 默认没有权限。禁用或删除 Token、删除设备会关闭相关会话并阻止后续访问。

## 8. 测试与验证

运行本地完整测试：

```bash
uv run pytest -q
```

测试覆盖管理员会话、输入边界、分页搜索、Token 生命周期、授权隔离、设备删除、WebSocket 资源限制、缓存回放、统计、反向代理前缀和设备模拟器。

推荐端到端顺序：

1. 使用独立 SQLite 文件启动临时实例；
2. 检查健康、初始化、登录和注销；
3. 创建 Collector / Consumer 并验证默认拒绝；
4. 授权后建立两个 WebSocket，上传并确认实时转发；
5. 查询最新数据与统计，检查扩展字段保留；
6. 验证无效 Token、无效设备、非法批量和越权订阅；
7. 通过管理 API 删除测试数据并确认没有残留。

## 9. 目录与维护建议

生产部署应监控 SQLite 大小、磁盘空间、连接数、消息速率、错误数、最后数据时间和 WebSocket 延迟。事件表是追加数据，应根据部署规模制定保留、归档或清理策略。不要把密码、Token、TOTP 密钥、真实网络标识或原始采集数据写入公开仓库和普通日志。

## 10. 公开发布边界

本项目面向受控设备的数据采集、传输、调试、自动化测试和兼容性验证。使用者必须确保设备、数据、凭据和订阅关系处于合法授权范围。公开文档不包含真实部署地址、真实凭据或内部环境标识。

## 11. 许可证

许可证信息见仓库根目录 `LICENSE`。