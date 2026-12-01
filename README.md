<div align="center">
  <h1>RemoteEnvServer</h1>
  <p>基于 FastAPI + WebSocket + SQLite 的实时环境数据总线：采集端上传、消费端订阅、管理员授权与统计</p>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"> <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white"> <img alt="SQLite" src="https://img.shields.io/badge/Storage-SQLite-003B57"> <img alt="uv" src="https://img.shields.io/badge/Package%20Manager-uv-DE5FE9">
</div>

<p align="center">
🇨🇳 <a href="./README.md">简体中文</a> | 🇺🇸 <a href="./README.en.md">English</a>
</p>

## 目录

- [简介](#简介)
- [特性](#特性)
- [环境要求](#环境要求)
- [安装](#安装)
- [快速开始](#快速开始)
- [使用说明](#使用说明)
- [API 参考](#api-参考)
- [配置](#配置)
- [项目结构](#项目结构)
- [常见问题](#常见问题)
- [贡献](#贡献)
- [许可证](#许可证)

## 简介

RemoteEnvServer 是面向受控设备和自动化测试节点的实时环境数据服务端。它用 FastAPI 提供管理页面与 HTTP API，用 WebSocket 承载采集与订阅，用 SQLite 保存 Token、设备、最新快照与统计。

三类角色：

- **Collector**：持有 `device` Token，通过 WebSocket 上传环境数据。
- **Consumer**：持有 `consumer` Token，经管理员授权后订阅一个或多个 Collector。
- **Administrator**：通过管理页面和受保护 HTTP API 管理 Token、设备、授权与统计。

服务端只负责认证、授权、连接生命周期、广播、最新数据缓存与统计持久化；它**不解释** `data` 的业务字段，也不替代采集端/消费端对来源、格式与时效性的校验。

## 特性

| 特性 | 说明 |
|---|---|
| 双角色 Token | `device` 与 `consumer` 两类 Token，支持启用/禁用/吊销/删除 |
| 默认拒绝 | 新建 Consumer 无任何设备访问权，需显式授权 |
| 授权粒度 | 可授权指定 Collector 列表，或 `allow_all` |
| 独立广播 | 一个 Collector 同时向多个已授权 Consumer 推送 |
| WebSocket 协议 | 认证、订阅、取消订阅、缓存回放、心跳、ACK、断线恢复 |
| 最新快照 | 按 `device_id + data_type` 保存最新 Envelope |
| 统计 | 上传事件、Consumer 实际访问事件、按时间范围查询、分钟级聚合 |
| 管理页面 | 设备、Token、授权、分页、搜索、批量操作、趋势 |
| 安全 | 管理员密码（≥12 字符）、可选 TOTP、HttpOnly + SameSite=Strict Cookie |
| 反代前缀 | 支持 `/envser` 目录前缀（剥离或保留两种模式） |
| 数据校验 | Pydantic 模型按 `data_type` 校验 `data`，保留扩展字段 |

```mermaid
graph TD
  C[Collector<br/>device Token] -->|WebSocket + env data| S[RemoteEnvServer]
  S --> AUTH[认证/授权]
  S --> REG[设备/会话注册表]
  S --> CACHE[最新数据缓存]
  S --> STAT[上传/访问统计]
  S -->|broadcast| K[Consumer<br/>consumer Token]
  ADM[Administrator] -->|HTTPS 页面/API| S
  S --> DB[(SQLite)]
```

> [!NOTE]
> 上图为数据流示意（experimental），未展开每个内部模块。

## 环境要求

- Python ≥ 3.11（`requires-python`）
- `uv`（推荐；也可用 pip）
- 运行依赖：`fastapi>=0.115,<1`、`uvicorn[standard]>=0.30,<1`、`pydantic>=2.8,<3`、`websockets>=12,<18`、`qrcode[pil]>=7.4,<9`
- 测试依赖：`pytest>=8,<9`、`httpx>=0.27,<1`
- 可写的 SQLite 数据目录

> [!WARNING]
> 仓库根目录的 `requirements.txt` 是一份完整 `pip freeze`（含 PyQt6、Twisted、Sphinx 等与本项目无关的包），**不是真实依赖清单**。请以 `pyproject.toml` 为准。

## 安装

```bash
uv sync --extra test
```

或使用 pip：

```bash
pip install -e ".[test]"
```

## 快速开始

```bash
uv run python main.py \
  --host 127.0.0.1 \
  --port 8000 \
  --db ./data/remote_env.sqlite3
```

启动后：

```text
Dashboard: http://127.0.0.1:8000/
WebSocket: ws://127.0.0.1:8000/ws
健康检查:  http://127.0.0.1:8000/healthz
```

首次打开页面会要求设置管理员密码（至少 12 个字符）。

## 使用说明

### 上传数据格式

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

约束（来自 `models.py`）：

- `version` 必须为 `1`。
- `timestamp` 为 Unix epoch 毫秒且 `> 0`。
- `sequence >= 0`，对同一 `device_id + data_type` **严格递增**；重启/重连不得归零。同一毫秒多条消息须用 `last_sequence + 1`。
- `data_type` 会归一化，并按对应 Pydantic 模型校验 `data`；模型为 `extra="allow"`，扩展字段保留。
- 二进制内容必须在 JSON 中编码为 Base64 或 HEX。

### Collector 流程

1. 管理员创建 `device` Token。
2. Collector 连接 `/ws`（或带前缀的 `/envser/ws`）。
3. 首条消息发送 `role=collector` 的 `auth`。
4. 认证成功后上传 `environment_data`。
5. 用 ACK、序号、心跳与重连结果判断链路状态。

### Consumer 流程

1. 管理员创建 `consumer` Token。
2. 在授权接口中选择 Collector（或 `allow_all`）。
3. Consumer 以 `role=consumer` 认证。
4. 从 `device_list` 确认可见设备。
5. 发送 `subscribe`，接收实时数据或缓存回放。

禁用/删除 Token 或删除设备会关闭相关会话并阻止后续访问。

### 反向代理

必须同时满足：

1. 页面、HTTP API、WebSocket 使用同一个公开目录；
2. 页面请求不能把 `/api`、`/admin` 解析到域名根；
3. WebSocket Upgrade、Host 与转发协议头必须保留。

<details>
<summary>模式 A：代理剥离目录前缀（推荐）</summary>

外部 `/envser/admin/login` → 后端 `/admin/login`，外部 `/envser/ws` → 后端 `/ws`。启动时**不加** `--prefix`。

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 80;
    server_name example.test;

    location = /envser { return 301 /envser/; }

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

</details>

<details>
<summary>模式 B：代理保留目录前缀（兼容）</summary>

代理把 `/envser/admin/login` 原样发给后端时，必须让服务端剥离前缀：

```bash
uv run python main.py --host 127.0.0.1 --port 8000 --prefix /envser --db ./data/remote_env.sqlite3
# 或
export REMOTE_ENV_PREFIX=/envser
```

</details>

页面使用文档相对路径（`./admin/login`、`./api/dashboard`），因此必须从**带结尾斜杠**的目录打开：`https://example.test/envser/`，不要用 `/envser`。无斜杠目录会被重定向。

反代验证：

```bash
curl -i http://127.0.0.1:8000/healthz
curl -i http://127.0.0.1:8000/admin/status
curl -i https://example.test/envser/healthz
```

`501` 说明请求没到 Nginx/FastAPI；FastAPI 的 `{"detail":"Not Found"}` 说明前缀剥离与服务端 `--prefix` 不匹配。

### 测试

```bash
uv run pytest -q
```

覆盖管理员会话、输入边界、分页搜索、Token 生命周期、授权隔离、设备删除、WebSocket 资源限制、缓存回放、统计、反代前缀与设备模拟器。

## API 参考

完整路由与 WebSocket 协议见仓库已有的 [`docs/api.md`](docs/api.md)（2000+ 行，含字段字典），英文摘要见 [`docs/API.en.md`](docs/API.en.md)。

主要分组：

| 分组 | 前缀 | 示例 |
|---|---|---|
| 公开 | `/`、`/healthz`、`/admin/status` | 页面、健康检查、是否已初始化 |
| 管理员会话 | `/admin/*` | `setup`、`login`、`logout`、`password`、TOTP |
| 管理 API | `/api/*` | 设备、Token、授权、统计、最新数据 |
| WebSocket | `/ws` | 认证、订阅、数据、ACK、心跳 |

关键 HTTP 路由：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | `{"ok": true, "stats": {...}}` |
| GET | `/admin/status` | `{"configured": bool}` |
| POST | `/admin/setup` | 首次设置管理员密码 |
| POST | `/admin/login` | 登录（可带 TOTP） |
| GET | `/api/dashboard` | 仪表盘聚合 |
| GET | `/api/devices` | 设备列表 |
| POST | `/api/tokens` | 创建 Token |
| POST | `/api/tokens/{token_id}/access` | 设置授权 |
| GET | `/api/statistics` | 统计查询 |
| GET | `/api/latest-data` | 最新数据 |
| WS | `/ws` | 采集与订阅 |

## 配置

### 启动参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--host` | `0.0.0.0` | 监听地址 |
| `--port` | `8000` | 监听端口 |
| `--db` | `./data/remote_env.sqlite3` | SQLite 文件路径 |
| `--prefix` | 空 | 反代保留的外部目录前缀，如 `/envser` |

### 环境变量

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `REMOTE_ENV_PREFIX` | string | 空 | 等价于 `--prefix` |
| `REMOTE_ENV_COOKIE_SECURE` | flag | 未设置 | 设为 `1` 时管理员 Cookie 加 `Secure` |

### 安全默认值

- 管理员密码 ≥ 12 字符。
- Cookie：HttpOnly、SameSite=Strict、`Path=/`。
- 新 Consumer 默认无权限。
- TOTP 可选，容差 0–2 个时间步。

## 项目结构

```text
RemoteEnvServer/
├── main.py                      # CLI 启动入口
├── remote_env_server/
│   ├── app.py                   # HTTP API、页面、管理员会话
│   ├── bus.py                   # WebSocket、认证、订阅、广播、ACK
│   ├── database.py              # SQLite、设备、Token、缓存、统计
│   └── models.py                # 请求模型与字段校验
├── demos/                       # 演示脚本
├── docs/                        # api.md / protocol.md / security 等
├── tests/                       # 功能、安全、资源、负载测试
├── data/                        # 运行期 SQLite（不入库）
└── pyproject.toml
```

## 常见问题

- **`502/501` 且后端正常**：反代没把请求转发到后端，或目录前缀与 `--prefix` 不一致。
- **页面 404**：访问了不带结尾斜杠的目录；应使用 `/envser/`。
- **登录提示密码长度不足**：管理员密码最少 12 字符。
- **Consumer 收不到数据**：默认拒绝，需要在 `/api/tokens/{id}/access` 授权对应设备。
- **数据被拒**：检查 `version=1`、`timestamp>0`、`sequence` 是否严格递增，以及 `data` 是否符合对应 `data_type` 模型。
- **`REMOTE_ENV_COOKIE_SECURE` 开了但登录不上**：该选项要求 HTTPS，纯 HTTP 下 Cookie 不会回传。
- **`requirements.txt` 装了奇怪的包**：那是完整的 `pip freeze`，不是项目依赖，请用 `pyproject.toml`。

## 贡献

- 协议变更同步更新 `docs/api.md`、`docs/protocol.md` 与 `models.py`。
- 新增路由必须有对应测试（`tests/`）。
- 不要把真实密码、Token、TOTP 密钥或采集数据写入仓库与日志。
- 提交前运行 `uv run pytest -q`。

## 许可证

README 声称「许可证信息见仓库根目录 `LICENSE`」，但**根目录不存在 `LICENSE` 文件**。实际授权范围未声明。
