<div align="center">
  <h1>RemoteEnvServer</h1>
  <p>A real-time environment data bus on FastAPI + WebSocket + SQLite: collectors upload, consumers subscribe, admins authorize and inspect statistics</p>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"> <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white"> <img alt="SQLite" src="https://img.shields.io/badge/Storage-SQLite-003B57"> <img alt="uv" src="https://img.shields.io/badge/Package%20Manager-uv-DE5FE9">
</div>

<p align="center">
🇨🇳 <a href="./README.md">简体中文</a> | 🇺🇸 <a href="./README.en.md">English</a>
</p>

## Table of Contents

- [Introduction](#introduction)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Usage](#usage)
- [API Reference](#api-reference)
- [Configuration](#configuration)
- [Project Structure](#project-structure)
- [FAQ](#faq)
- [Contributing](#contributing)
- [License](#license)

## Introduction

RemoteEnvServer is a real-time environment data service for controlled devices and automation test nodes. FastAPI serves the admin console and HTTP API, WebSocket carries collection and subscription, and SQLite stores tokens, devices, latest snapshots, and statistics.

Three roles:

- **Collector**: holds a `device` token and uploads environment data over WebSocket.
- **Consumer**: holds a `consumer` token and, once authorized, subscribes to one or more collectors.
- **Administrator**: manages tokens, devices, authorization, and statistics through the console and protected HTTP API.

The server only handles authentication, authorization, connection lifecycle, broadcast, latest-data cache, and statistics. It does **not** interpret the business fields inside `data`, nor does it replace source/format/freshness validation on either client.

## Features

| Feature | Description |
|---|---|
| Dual token kinds | `device` and `consumer`, with enable/disable/revoke/delete |
| Deny by default | A new consumer has no device access until explicitly authorized |
| Scoped authorization | Specific collector list or `allow_all` |
| Independent fan-out | One collector broadcasts to multiple authorized consumers |
| WebSocket protocol | Auth, subscribe, unsubscribe, cache replay, heartbeat, ACK, reconnect |
| Latest snapshot | Stores the newest envelope per `device_id + data_type` |
| Statistics | Upload events, real consumer access events, range queries, minute buckets |
| Admin console | Devices, tokens, authorization, pagination, search, batch ops, trends |
| Security | Admin password (≥12 chars), optional TOTP, HttpOnly + SameSite=Strict cookie |
| Proxy prefix | `/envser` directory prefix, both strip and preserve modes |
| Data validation | Pydantic models validate `data` per `data_type`; extra fields preserved |

```mermaid
graph TD
  C[Collector<br/>device token] -->|WebSocket + env data| S[RemoteEnvServer]
  S --> AUTH[auth / authorization]
  S --> REG[device/session registry]
  S --> CACHE[latest-data cache]
  S --> STAT[upload/access stats]
  S -->|broadcast| K[Consumer<br/>consumer token]
  ADM[Administrator] -->|HTTPS console/API| S
  S --> DB[(SQLite)]
```

> [!NOTE]
> The diagram sketches the data flow (experimental); internal modules are not expanded.

## Requirements

- Python ≥ 3.11 (`requires-python`)
- `uv` (recommended; pip works too)
- Runtime deps: `fastapi>=0.115,<1`, `uvicorn[standard]>=0.30,<1`, `pydantic>=2.8,<3`, `websockets>=12,<18`, `qrcode[pil]>=7.4,<9`
- Test deps: `pytest>=8,<9`, `httpx>=0.27,<1`
- A writable SQLite data directory

> [!WARNING]
> The root `requirements.txt` is a full `pip freeze` (PyQt6, Twisted, Sphinx, and other unrelated packages) and is **not** the real dependency list. Trust `pyproject.toml`.

## Installation

```bash
uv sync --extra test
```

Or with pip:

```bash
pip install -e ".[test]"
```

## Quick Start

```bash
uv run python main.py \
  --host 127.0.0.1 \
  --port 8000 \
  --db ./data/remote_env.sqlite3
```

Then:

```text
Dashboard:   http://127.0.0.1:8000/
WebSocket:   ws://127.0.0.1:8000/ws
Health:      http://127.0.0.1:8000/healthz
```

The first page load asks you to set an admin password (at least 12 characters).

## Usage

### Upload Envelope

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

Constraints (from `models.py`):

- `version` must be `1`.
- `timestamp` is Unix epoch milliseconds and must be `> 0`.
- `sequence >= 0` and must be **strictly increasing** per `device_id + data_type`; restarts/reconnects must not reset it to 0. Multiple messages in one millisecond need `last_sequence + 1`.
- `data_type` is normalized and `data` is validated against the matching Pydantic model; models use `extra="allow"`, so extension fields survive.
- Binary content must be Base64 or HEX inside JSON.

### Collector Flow

1. Admin creates a `device` token.
2. Collector connects to `/ws` (or `/envser/ws` with a prefix).
3. The first message is `auth` with `role=collector`.
4. After auth, upload `environment_data`.
5. Use ACKs, sequence, heartbeats, and reconnect results to judge link health.

### Consumer Flow

1. Admin creates a `consumer` token.
2. Grant collectors via the access endpoint (or `allow_all`).
3. Consumer authenticates with `role=consumer`.
4. Confirm visibility via `device_list`.
5. Send `subscribe` and receive live data or cache replay.

Disabling/deleting a token or deleting a device closes affected sessions and blocks further access.

### Reverse Proxy

All three must hold:

1. Console, HTTP API, and WebSocket share one public directory.
2. Page requests must not resolve `/api` or `/admin` to the domain root.
3. WebSocket Upgrade, Host, and forwarding headers must be preserved.

<details>
<summary>Mode A: proxy strips the directory prefix (recommended)</summary>

External `/envser/admin/login` → backend `/admin/login`; external `/envser/ws` → backend `/ws`. Start **without** `--prefix`.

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
<summary>Mode B: proxy preserves the directory prefix (compatibility)</summary>

When the proxy forwards `/envser/admin/login` verbatim, tell the server to strip it:

```bash
uv run python main.py --host 127.0.0.1 --port 8000 --prefix /envser --db ./data/remote_env.sqlite3
# or
export REMOTE_ENV_PREFIX=/envser
```

</details>

Pages use document-relative paths (`./admin/login`, `./api/dashboard`), so always open the directory **with a trailing slash**: `https://example.test/envser/`, not `/envser`. The server redirects the slashless form.

Proxy verification:

```bash
curl -i http://127.0.0.1:8000/healthz
curl -i http://127.0.0.1:8000/admin/status
curl -i https://example.test/envser/healthz
```

A `501` means the request never reached Nginx/FastAPI; FastAPI's `{"detail":"Not Found"}` means prefix stripping and `--prefix` disagree.

### Testing

```bash
uv run pytest -q
```

Coverage includes admin sessions, input bounds, pagination/search, token lifecycle, authorization isolation, device deletion, WebSocket resource limits, cache replay, statistics, proxy prefix, and the device simulator.

## API Reference

The complete route table and WebSocket protocol live in the repo's existing [`docs/api.md`](docs/api.md) (2,000+ lines, Chinese, including the field dictionary); an English overview is in [`docs/API.en.md`](docs/API.en.md).

Main groups:

| Group | Prefix | Examples |
|---|---|---|
| Public | `/`, `/healthz`, `/admin/status` | Page, health, initialized flag |
| Admin session | `/admin/*` | `setup`, `login`, `logout`, `password`, TOTP |
| Admin API | `/api/*` | Devices, tokens, authorization, stats, latest data |
| WebSocket | `/ws` | Auth, subscribe, data, ACK, heartbeat |

Key HTTP routes:

| Method | Path | Description |
|---|---|---|
| GET | `/healthz` | `{"ok": true, "stats": {...}}` |
| GET | `/admin/status` | `{"configured": bool}` |
| POST | `/admin/setup` | First-time admin password |
| POST | `/admin/login` | Login (optionally with TOTP) |
| GET | `/api/dashboard` | Dashboard aggregate |
| GET | `/api/devices` | Device list |
| POST | `/api/tokens` | Create a token |
| POST | `/api/tokens/{token_id}/access` | Set authorization |
| GET | `/api/statistics` | Statistics query |
| GET | `/api/latest-data` | Latest data |
| WS | `/ws` | Collection and subscription |

## Configuration

### CLI Arguments

| Argument | Default | Description |
|---|---|---|
| `--host` | `0.0.0.0` | Bind address |
| `--port` | `8000` | Bind port |
| `--db` | `./data/remote_env.sqlite3` | SQLite file |
| `--prefix` | empty | External directory prefix preserved by the proxy, e.g. `/envser` |

### Environment Variables

| Variable | Type | Default | Description |
|---|---|---|---|
| `REMOTE_ENV_PREFIX` | string | empty | Equivalent to `--prefix` |
| `REMOTE_ENV_COOKIE_SECURE` | flag | unset | Set to `1` to add `Secure` to the admin cookie |

### Security Defaults

- Admin password ≥ 12 characters.
- Cookie: HttpOnly, SameSite=Strict, `Path=/`.
- New consumers have no access.
- TOTP optional, tolerance 0–2 time steps.

## Project Structure

```text
RemoteEnvServer/
├── main.py                      # CLI entry
├── remote_env_server/
│   ├── app.py                   # HTTP API, pages, admin sessions
│   ├── bus.py                   # WebSocket, auth, subscribe, broadcast, ACK
│   ├── database.py              # SQLite, devices, tokens, cache, statistics
│   └── models.py                # Request models and validation
├── demos/                       # Demo scripts
├── docs/                        # api.md / protocol.md / security, etc.
├── tests/                       # Functional, security, resource, load tests
├── data/                        # Runtime SQLite (not committed)
└── pyproject.toml
```

## FAQ

- **`502/501` while the backend is healthy**: the proxy is not forwarding, or its prefix disagrees with `--prefix`.
- **Page 404**: you opened the directory without a trailing slash; use `/envser/`.
- **Login rejects the password length**: the admin password minimum is 12 characters.
- **Consumer receives nothing**: access is deny-by-default; authorize devices via `/api/tokens/{id}/access`.
- **Data rejected**: check `version=1`, `timestamp>0`, strictly increasing `sequence`, and that `data` matches the `data_type` model.
- **`REMOTE_ENV_COOKIE_SECURE` breaks login**: the flag requires HTTPS; over plain HTTP the cookie is never sent back.
- **`requirements.txt` installs odd packages**: that file is a full `pip freeze`, not project dependencies; use `pyproject.toml`.

## Contributing

- Protocol changes must update `docs/api.md`, `docs/protocol.md`, and `models.py` together.
- Every new route needs a test under `tests/`.
- Never write real passwords, tokens, TOTP secrets, or collected data into the repo or logs.
- Run `uv run pytest -q` before submitting.

## License

The README states "license information is in the root `LICENSE`", but **no `LICENSE` file exists at the root**. The actual licensing terms are undeclared.
