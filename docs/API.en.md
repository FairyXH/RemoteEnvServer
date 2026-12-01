# RemoteEnvServer — API Reference (English)

- Version: `0.1.0`, Python ≥ 3.11
- HTTP framework: FastAPI; `app = create_app()` is created at module level
- Routes come from `remote_env_server/app.py`; WebSocket handling lives in `remote_env_server/bus.py`
- Every admin API requires an admin session (`require_admin`); `401` means not logged in

> The authoritative, much longer reference (including the data field dictionary) is the Chinese [`api.md`](api.md). This file is an English overview of the same surface.

---

## 1. Pages and Public Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/` | none | HTML: setup page if uninitialized, login page if logged out, dashboard otherwise |
| GET | `/healthz` | none | `{"ok": true, "stats": {...}}` |
| GET | `/admin/status` | none | `{"configured": bool}`, for proxy and bootstrap probes |
| GET | `/admin/me` | none | `{"authenticated": bool, "configured": bool}` |

---

## 2. Admin Session

| Method | Path | Body | Description |
|---|---|---|---|
| POST | `/admin/setup` | `AdminSetupRequest` | First-time password; `409` if already set; `422` on mismatch |
| POST | `/admin/login` | `AdminLoginRequest` | Login; sets the HttpOnly `remote_admin_session` cookie |
| POST | `/admin/logout` | — | Clears the session and deletes the cookie |
| POST | `/admin/password` | `AdminPasswordChangeRequest` | Change password; wrong current password → `401` |
| GET | `/admin/settings` | — | Returns `totp_enabled`, `totp_tolerance` |
| POST | `/admin/settings` | `AdminSettingsRequest` | Save TOTP switch and tolerance |
| POST | `/admin/settings/totp/setup` | — | Returns `secret`, `uri`, `qr` (data URI); `409` if already enabled |
| POST | `/admin/settings/totp/enable` | `AdminTotpEnableRequest` | Verify a 6-digit code, then enable |

Request models (`models.py`):

```python
class AdminSetupRequest(BaseModel):
    password: str = Field(min_length=12, max_length=256)
    password_confirm: str = Field(min_length=12, max_length=256)

class AdminLoginRequest(BaseModel):
    password: str = Field(min_length=12, max_length=256)
    totp_code: str | None = Field(default=None, pattern=r"^\d{6}$")

class AdminTotpEnableRequest(BaseModel):
    secret: str = Field(min_length=16, max_length=64)
    code: str = Field(pattern=r"^\d{6}$")

class AdminSettingsRequest(BaseModel):
    totp_enabled: bool
    totp_tolerance: int = Field(ge=0, le=2)

class AdminPasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str   # all three 12..256
```

---

## 3. Admin API

### 3.1 Overview

| Method | Path | Query | Description |
|---|---|---|---|
| GET | `/api/dashboard` | — | `{stats, devices, data_summary}`, merged with bus metrics |
| GET | `/api/statistics` | `start=0`, `end=None`, `bucket=60000` | Range stats; range capped at 366 days |
| GET | `/api/latest-data` | `device_id=None` | Latest snapshots, optionally per device |

### 3.2 Devices

| Method | Path | Body/Query | Description |
|---|---|---|---|
| GET | `/api/devices` | `q=""`, `role=None`, `page=1`, `page_size=25` | Paged list; `page_size` capped at 100 |
| POST | `/api/devices` | `DeviceCreateRequest` | Create a device with `role="collector"` |
| POST | `/api/clients` | `DeviceCreateRequest` | Create a device with `role="client"` |
| PUT | `/api/devices/{device_id}` | `DeviceUpdateRequest` | Update; `404` if missing |
| DELETE | `/api/devices/{device_id}` | — | Delete and invalidate its token sessions |
| POST | `/api/devices/batch` | `{"items": [...]}` | Batch create, 1..500 entries |
| GET | `/api/clients` | `q`, `page`, `page_size` | `role="client"` only |
| GET | `/api/collectors` | `q`, `page`, `page_size` | `role="collector"` only |

```python
class DeviceUpdateRequest(BaseModel):
    name: str
    device_type: str
    capabilities: list[str] = []

class DeviceCreateRequest(DeviceUpdateRequest):
    device_id: str
```

### 3.3 Tokens

| Method | Path | Body | Description |
|---|---|---|---|
| GET | `/api/tokens` | `q`, `kind`, `page`, `page_size` | Paged list with access counts |
| POST | `/api/tokens` | `TokenCreateRequest` | Create; the **raw token is returned once** |
| POST | `/api/tokens/{token_id}/note` | `{"note": "..."}` | Note, truncated to 500 chars |
| POST | `/api/tokens/{token_id}/enabled` | `TokenToggleRequest` | Enable/disable; disabling closes sessions |
| POST | `/api/tokens/{token_id}/revoke` | — | Revoke |
| DELETE | `/api/tokens/{token_id}` | — | Delete |
| GET | `/api/tokens/{token_id}/access` | — | Read access rules (consumer only) |
| POST | `/api/tokens/{token_id}/access` | `TokenAccessRequest` | Set access rules (consumer only) |
| POST | `/api/tokens/batch` | `BatchActionRequest` | Batch `delete/enable/disable/authorize` |

```python
class TokenCreateRequest(BaseModel):
    kind: str                    # "consumer" | "device"
    device_id: str | None = None
    label: str = ""

class TokenToggleRequest(BaseModel):
    enabled: bool

class TokenAccessRequest(BaseModel):
    allow_all: bool = False
    device_ids: list[str] = []   # max 1000, deduped and sorted

class BatchActionRequest(BaseModel):
    ids: list[int | str]         # 1..500
    action: str                  # delete|enable|disable|authorize
    allow_all: bool = False
    device_ids: list[str] = []
```

> [!WARNING]
> The `POST /api/tokens` response contains the plaintext `token` field (exactly once). Never log it or commit it.

---

## 4. WebSocket `/ws`

Entry: `@app.websocket("/ws")` → `bus.handle(websocket)`.

### 4.1 Authentication

The first message must be `auth`:

```json
{
  "type": "auth",
  "role": "collector",
  "token": "<YOUR_TOKEN>",
  "device_id": "collector-example",
  "device": {
    "name": "collector-example",
    "device_type": "python",
    "capabilities": ["environment_data"]
  }
}
```

```python
class AuthMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = "auth"
    role: str
    token: str               # 1..512
    device_id: str | None    # 1..128
    device: DeviceRegistration | None

class DeviceRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    device_type: str
    capabilities: list[str] = []   # lowercased, deduped, sorted
```

### 4.2 Upload

```json
{
  "type": "environment_data",
  "version": 1,
  "device_id": "collector-example",
  "data_type": "wifi",
  "timestamp": 1760000000000,
  "sequence": 1,
  "data": {"networks": [{"ssid": "test-network", "bssid": "02:00:00:00:00:01"}]}
}
```

```python
class EnvironmentEnvelope(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str = "environment_data"
    version: StrictInt = 1          # ge=1, le=1
    device_id: str                  # 1..128
    data_type: str                  # 1..64, normalized
    timestamp: StrictInt            # > 0
    sequence: StrictInt             # >= 0
    data: dict[str, Any]
```

`data` is validated against the model selected by `data_type`: `WiFiData`, `BluetoothData`, `CellData`, `GPSData`, `GNSSData`, `SensorData`, `EnvironmentData`, `OtherData`. All inherit `ExtraModel` (`extra="allow"`).

### 4.3 Subscription

```python
class SubscriptionMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str
    device_id: str            # 1..128
    data_types: list[str] = []   # max MAX_DATA_TYPES, deduped
```

`type` is `subscribe` or `unsubscribe` (dispatched by the bus).

### 4.4 Heartbeat

```python
class HeartbeatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str
    timestamp: int            # > 0
```

### 4.5 Server Messages

| Kind | Description |
|---|---|
| Auth result | Success or failure |
| `device_list` | Devices visible to the consumer |
| ACK | Upload confirmation |
| Data frame | Live data or cache replay |
| Error | Protocol or permission error |
| pong | Heartbeat response |

---

## 5. Status Codes

| Code | Scenario |
|---|---|
| `400` | Body is not valid JSON |
| `401` | Admin not logged in / wrong current password |
| `404` | Device or token not found |
| `409` | Admin password already set, TOTP already enabled |
| `422` | Field validation failure, password mismatch, wrong authorization kind |

---

## 6. Configuration

| Item | Source | Description |
|---|---|---|
| `--host` / `--port` / `--db` | CLI | Bind address, port, SQLite path |
| `--prefix` / `REMOTE_ENV_PREFIX` | CLI / env | Directory prefix preserved by the proxy |
| `REMOTE_ENV_COOKIE_SECURE` | env | `1` adds `Secure` to the admin cookie |
| `totp_enabled` / `totp_tolerance` | `/admin/settings` | Server config table |
