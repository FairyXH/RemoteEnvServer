from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import DATA_TYPE_ALIASES, canonical_data_type, normalize_data_type

TOKEN_PREFIX = "rev1_"
ADMIN_PASSWORD_KEY = "admin_password_hash"


def now_ms() -> int:
    return int(time.time() * 1000)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_fingerprint(token: str) -> str:
    return hash_token(token)[:12]


@dataclass(frozen=True)
class TokenRecord:
    token_id: int
    token_hash: str
    token_value: str | None
    token_kind: str
    device_id: str | None
    enabled: bool
    label: str
    created_at: int
    last_used_at: int | None
    note: str = ""


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._initialize()

    def _initialize(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    device_type TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'collector',
                    online INTEGER NOT NULL DEFAULT 0,
                    last_seen INTEGER,
                    last_data INTEGER,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    remote TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_hash TEXT NOT NULL UNIQUE,
                    token_value TEXT,
                    kind TEXT NOT NULL,
                    device_id TEXT,
                    label TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    last_used_at INTEGER,
                    revoked_at INTEGER,
                    note TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_tokens_device ON tokens(device_id);
                CREATE TABLE IF NOT EXISTS connections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    device_id TEXT,
                    connected_at INTEGER NOT NULL,
                    disconnected_at INTEGER,
                    remote TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS latest_data (
                    device_id TEXT NOT NULL,
                    data_type TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    timestamp INTEGER NOT NULL,
                    sequence INTEGER NOT NULL,
                    envelope_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY(device_id, data_type)
                );
                CREATE TABLE IF NOT EXISTS data_totals (
                    device_id TEXT PRIMARY KEY,
                    upload_count INTEGER NOT NULL DEFAULT 0,
                    total_bytes INTEGER NOT NULL DEFAULT 0,
                    last_data_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS server_config (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS consumer_access (
                    token_id INTEGER PRIMARY KEY,
                    allow_all INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(token_id) REFERENCES tokens(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS consumer_access_devices (
                    token_id INTEGER NOT NULL,
                    device_id TEXT NOT NULL,
                    PRIMARY KEY(token_id, device_id),
                    FOREIGN KEY(token_id) REFERENCES tokens(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_consumer_access_device ON consumer_access_devices(device_id);
                CREATE TABLE IF NOT EXISTS access_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_id INTEGER NOT NULL,
                    device_id TEXT NOT NULL,
                    data_type TEXT NOT NULL,
                    occurred_at INTEGER NOT NULL,
                    payload_bytes INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS upload_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    data_type TEXT NOT NULL,
                    occurred_at INTEGER NOT NULL,
                    payload_bytes INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_access_events_time ON access_events(occurred_at);
                CREATE INDEX IF NOT EXISTS idx_access_events_time_device ON access_events(occurred_at, device_id);
                CREATE INDEX IF NOT EXISTS idx_access_events_token ON access_events(token_id, occurred_at);
                CREATE INDEX IF NOT EXISTS idx_upload_events_time ON upload_events(occurred_at);
                CREATE INDEX IF NOT EXISTS idx_upload_events_time_device ON upload_events(occurred_at, device_id);
                """
            )
            device_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(devices)").fetchall()}
            if "role" not in device_columns:
                self._conn.execute("ALTER TABLE devices ADD COLUMN role TEXT NOT NULL DEFAULT 'collector'")
            if "remote" not in device_columns:
                self._conn.execute("ALTER TABLE devices ADD COLUMN remote TEXT NOT NULL DEFAULT ''")
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(tokens)").fetchall()}
            if "token_value" not in columns:
                self._conn.execute("ALTER TABLE tokens ADD COLUMN token_value TEXT")
            if "note" not in columns:
                self._conn.execute("ALTER TABLE tokens ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            self._conn.execute(
                "UPDATE devices SET role='client' WHERE device_id IN (SELECT device_id FROM tokens WHERE kind='consumer' AND device_id IS NOT NULL)"
            )
            self._conn.execute(
                """
                INSERT INTO data_totals(device_id,upload_count,total_bytes,last_data_at)
                SELECT device_id, COUNT(*), COALESCE(SUM(LENGTH(envelope_json)),0), MAX(updated_at)
                FROM latest_data GROUP BY device_id
                ON CONFLICT(device_id) DO NOTHING
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def has_admin_password(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM server_config WHERE key=?", (ADMIN_PASSWORD_KEY,)).fetchone()
        return row is not None

    def set_admin_password(self, password: str) -> None:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 240_000)
        value = base64.urlsafe_b64encode(salt + digest).decode("ascii")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO server_config(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (ADMIN_PASSWORD_KEY, value),
            )

    def verify_admin_password(self, password: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT value FROM server_config WHERE key=?", (ADMIN_PASSWORD_KEY,)).fetchone()
        if row is None:
            return False
        try:
            encoded = base64.urlsafe_b64decode(row["value"].encode("ascii"))
            salt, expected = encoded[:16], encoded[16:]
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 240_000)
            return hmac.compare_digest(actual, expected)
        except (ValueError, TypeError):
            return False

    def get_server_config(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM server_config WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row is not None else default

    def set_server_config(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO server_config(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def create_token(self, *, kind: str, device_id: str | None, label: str) -> tuple[TokenRecord, str]:
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        created = now_ms()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO tokens(token_hash, token_value, kind, device_id, label, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (hash_token(raw), raw, kind, device_id, label, created),
            )
            token_id = int(cur.lastrowid)
            if kind == "consumer":
                self._conn.execute(
                    "INSERT INTO consumer_access(token_id, allow_all) VALUES (?, 0)",
                    (token_id,),
                )
        return self.get_token(token_id), raw

    def get_token(self, token_id: int) -> TokenRecord:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tokens WHERE id=?", (token_id,)).fetchone()
        if row is None:
            raise KeyError(token_id)
        return self._token_from_row(row)

    def list_tokens(self) -> list[TokenRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM tokens ORDER BY id DESC").fetchall()
        return [self._token_from_row(row) for row in rows]

    def list_tokens_page(self, *, query: str = "", kind: str | None = None, page: int = 1, page_size: int = 25) -> tuple[list[TokenRecord], int]:
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        # SQLite LIKE is ASCII case-insensitive by default; lower() keeps search behavior explicit for names/notes.
        needle = f"%{query.strip().lower()}%"
        clauses = ["(LOWER(COALESCE(t.token_value, '')) LIKE ? OR LOWER(t.label) LIKE ? OR LOWER(t.note) LIKE ? OR LOWER(t.device_id) LIKE ? OR LOWER(COALESCE(d.name, '')) LIKE ?)"]
        params: list[Any] = [needle, needle, needle, needle, needle]
        if kind in {"device", "consumer"}:
            clauses.append("t.kind=?")
            params.append(kind)
        where = " AND ".join(clauses)
        with self._lock:
            total = int(self._conn.execute(f"SELECT COUNT(*) FROM tokens t LEFT JOIN devices d ON d.device_id=t.device_id WHERE {where}", params).fetchone()[0])
            rows = self._conn.execute(
                f"SELECT t.* FROM tokens t LEFT JOIN devices d ON d.device_id=t.device_id WHERE {where} "
                "ORDER BY COALESCE(d.online, 0) DESC, COALESCE(d.last_seen, 0) DESC, t.id DESC LIMIT ? OFFSET ?",
                [*params, page_size, (page - 1) * page_size],
            ).fetchall()
        return [self._token_from_row(row) for row in rows], total

    def list_devices_page(self, *, query: str = "", role: str | None = None, page: int = 1, page_size: int = 25) -> tuple[list[dict[str, Any]], int]:
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        start = (page - 1) * page_size
        query = query.strip().lower()
        needle = f"%{query}%"
        clauses = ["(LOWER(d.device_id) LIKE ? OR LOWER(d.name) LIKE ? OR LOWER(d.device_type) LIKE ?)"]
        params: list[Any] = [needle, needle, needle]
        if role:
            clauses.append("d.role=?")
            params.append(role)
        where = " AND ".join(clauses)
        import json
        self.mark_stale_devices_offline(20_000)
        with self._lock:
            total = int(self._conn.execute(f"SELECT COUNT(*) FROM devices d WHERE {where}", params).fetchone()[0])
            rows = self._conn.execute(
                f"""
                SELECT d.*,
                       (SELECT COUNT(*) FROM latest_data ld WHERE ld.device_id=d.device_id) AS data_count
                FROM devices d WHERE {where}
                ORDER BY d.online DESC, COALESCE(d.last_seen, 0) DESC, d.device_id
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, start],
            ).fetchall()
            device_ids = [row["device_id"] for row in rows]
            last_data: dict[str, dict[str, int]] = {device_id: {} for device_id in device_ids}
            if device_ids:
                placeholders = ",".join("?" for _ in device_ids)
                data_rows = self._conn.execute(
                    f"SELECT device_id, data_type, timestamp FROM latest_data WHERE device_id IN ({placeholders})",
                    device_ids,
                ).fetchall()
                for data_row in data_rows:
                    canonical = canonical_data_type(data_row["data_type"])
                    last_data[data_row["device_id"]][canonical] = max(
                        last_data[data_row["device_id"]].get(canonical, 0),
                        int(data_row["timestamp"]),
                    )
        result = []
        for row in rows:
            result.append({
                "device_id": row["device_id"], "name": row["name"], "device_type": row["device_type"],
                "remote": row["remote"], "capabilities": json.loads(row["capabilities_json"]),
                "online": bool(row["online"]), "last_seen": row["last_seen"], "last_data": row["last_data"],
                "data_count": int(row["data_count"] or 0), "last_data_by_type": last_data[row["device_id"]],
                "role": row["role"], "client": row["role"] == "client",
            })
        return result, total

    def set_token_note(self, token_id: int, note: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE tokens SET note=? WHERE id=?", (note[:500], token_id))

    def set_token_enabled(self, token_id: int, enabled: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE tokens SET enabled=? WHERE id=?", (int(enabled), token_id))

    def revoke_token(self, token_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE tokens SET enabled=0, revoked_at=? WHERE id=?", (now_ms(), token_id)
            )

    def delete_token(self, token_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM consumer_access_devices WHERE token_id=?", (token_id,))
            self._conn.execute("DELETE FROM consumer_access WHERE token_id=?", (token_id,))
            self._conn.execute("DELETE FROM tokens WHERE id=?", (token_id,))

    def set_consumer_access(self, token_id: int, *, allow_all: bool, device_ids: list[str]) -> None:
        if self.get_token(token_id).token_kind != "consumer":
            raise ValueError("access rules apply only to consumer tokens")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO consumer_access(token_id, allow_all) VALUES (?, ?) "
                "ON CONFLICT(token_id) DO UPDATE SET allow_all=excluded.allow_all",
                (token_id, int(allow_all)),
            )
            self._conn.execute("DELETE FROM consumer_access_devices WHERE token_id=?", (token_id,))
            if not allow_all:
                self._conn.executemany(
                    "INSERT INTO consumer_access_devices(token_id, device_id) VALUES (?, ?)",
                    [(token_id, device_id) for device_id in device_ids],
                )

    def get_consumer_access(self, token_id: int) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT allow_all FROM consumer_access WHERE token_id=?", (token_id,)
            ).fetchone()
            devices = self._conn.execute(
                "SELECT device_id FROM consumer_access_devices WHERE token_id=? ORDER BY device_id",
                (token_id,),
            ).fetchall()
        return {
            "allow_all": bool(row["allow_all"]) if row else False,
            "device_ids": [str(item["device_id"]) for item in devices],
        }

    def consumer_can_access(self, token_id: int, device_id: str) -> bool:
        access = self.get_consumer_access(token_id)
        return access["allow_all"] or device_id in access["device_ids"]

    def authenticate(self, token: str, *, kind: str, device_id: str | None = None) -> TokenRecord | None:
        token_hash = hash_token(token)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM tokens WHERE token_hash=? AND kind=? AND enabled=1 AND revoked_at IS NULL",
                (token_hash, kind),
            ).fetchone()
            if row is None:
                return None
            if kind == "device" and row["device_id"] != device_id:
                return None
            used = now_ms()
            self._conn.execute("UPDATE tokens SET last_used_at=? WHERE id=?", (used, row["id"]))
            return self._token_from_row(dict(row) | {"last_used_at": used})

    def bind_consumer_device(self, token_id: int, device_id: str) -> None:
        """Persist the concrete client identity used by a consumer connection."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE tokens SET device_id=? WHERE id=? AND kind='consumer'",
                (device_id, token_id),
            )

    def upsert_device(self, *, device_id: str, name: str, device_type: str, capabilities: list[str], online: bool, role: str = "collector", remote: str = "") -> None:
        import json

        stamp = now_ms()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO devices(device_id,name,device_type,capabilities_json,role,online,last_seen,created_at,updated_at,remote)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                  name=excluded.name, device_type=excluded.device_type,
                  capabilities_json=excluded.capabilities_json, role=excluded.role, online=excluded.online,
                  last_seen=excluded.last_seen, updated_at=excluded.updated_at, remote=excluded.remote
                """,
                (device_id, name, device_type, json.dumps(capabilities), role, int(online), stamp, stamp, stamp, remote),
            )

    def update_device_remote(self, device_id: str, remote: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE devices SET remote=?, updated_at=? WHERE device_id=?", (remote, now_ms(), device_id))

    def set_device_online(self, device_id: str, online: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE devices SET online=?, last_seen=?, updated_at=? WHERE device_id=?",
                (int(online), now_ms(), now_ms(), device_id),
            )

    def mark_stale_devices_offline(self, timeout_ms: int) -> None:
        cutoff = now_ms() - timeout_ms
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE devices SET online=0, updated_at=? WHERE online=1 AND (last_seen IS NULL OR last_seen<?)",
                (now_ms(), cutoff),
            )

    def mark_device_data(self, device_id: str, timestamp: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE devices SET online=1, last_seen=?, last_data=?, updated_at=? WHERE device_id=?",
                (now_ms(), timestamp, now_ms(), device_id),
            )

    def record_access_event(self, token_id: int, device_id: str, data_type: str, occurred_at: int, payload_bytes: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO access_events(token_id,device_id,data_type,occurred_at,payload_bytes) VALUES (?,?,?,?,?)",
                (token_id, device_id, data_type, occurred_at, payload_bytes),
            )

    def record_upload_event(self, device_id: str, data_type: str, occurred_at: int, payload_bytes: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO upload_events(device_id,data_type,occurred_at,payload_bytes) VALUES (?,?,?,?)",
                (device_id, data_type, occurred_at, payload_bytes),
            )

    def access_counts(self, start_ms: int, end_ms: int) -> dict[int, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT token_id, COUNT(*) AS count FROM access_events WHERE occurred_at>=? AND occurred_at<? GROUP BY token_id",
                (start_ms, end_ms),
            ).fetchall()
        return {int(row["token_id"]): int(row["count"]) for row in rows}

    def statistics(self, start_ms: int, end_ms: int, bucket_ms: int = 3600000) -> dict[str, Any]:
        # Keep a single statistics response bounded for long-running installations.
        bucket_ms = max(60000, int(bucket_ms or 60000))
        span = max(1, end_ms - start_ms)
        bucket_ms = max(bucket_ms, (span + 9999) // 10000)
        bucket_ms = ((bucket_ms + 59999) // 60000) * 60000
        with self._lock:
            uploads = self._conn.execute(
                """
                SELECT u.device_id, (u.occurred_at / ?) * ? AS bucket, COUNT(*) AS count
                FROM upload_events u
                INNER JOIN devices d ON d.device_id=u.device_id
                WHERE EXISTS (SELECT 1 FROM tokens t WHERE t.device_id=u.device_id AND t.kind='device')
                AND u.occurred_at>=? AND u.occurred_at<?
                GROUP BY u.device_id,bucket ORDER BY bucket
                """,
                (bucket_ms, bucket_ms, start_ms, end_ms),
            ).fetchall()
            accesses = self._conn.execute(
                """
                SELECT a.device_id, (a.occurred_at / ?) * ? AS bucket, COUNT(*) AS count
                FROM access_events a
                INNER JOIN tokens t ON t.id=a.token_id
                WHERE a.occurred_at>=? AND a.occurred_at<?
                GROUP BY a.device_id,bucket ORDER BY bucket
                """,
                (bucket_ms, bucket_ms, start_ms, end_ms),
            ).fetchall()
        def series(rows):
            out: dict[str, list[dict[str, int]]] = {}
            for row in rows:
                out.setdefault(str(row["device_id"]), []).append({"bucket": int(row["bucket"]), "count": int(row["count"])})
            return out
        return {"start": start_ms, "end": end_ms, "bucket_ms": bucket_ms, "uploads": series(uploads), "accesses": series(accesses)}

    def list_devices(self) -> list[dict[str, Any]]:
        import json

        self.mark_stale_devices_offline(20_000)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT d.*, (SELECT COUNT(*) FROM latest_data ld WHERE ld.device_id=d.device_id) AS data_count
                FROM devices d ORDER BY d.device_id
                """
            ).fetchall()
        return [
            {
                "device_id": row["device_id"],
                "name": row["name"],
                "device_type": row["device_type"],
                "remote": row["remote"],
                "capabilities": json.loads(row["capabilities_json"]),
                "online": bool(row["online"]),
                "last_seen": row["last_seen"],
                "last_data": row["last_data"],
                "data_count": int(row["data_count"] or 0),
                "last_data_by_type": self._last_data_by_type(row["device_id"]),
                "role": row["role"],
                "client": row["role"] == "client",
            }
            for row in rows
        ]

    def _last_data_by_type(self, device_id: str) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_type, timestamp FROM latest_data WHERE device_id=?",
                (device_id,),
            ).fetchall()
        result: dict[str, int] = {}
        for row in rows:
            canonical = canonical_data_type(row["data_type"])
            result[canonical] = max(result.get(canonical, 0), int(row["timestamp"]))
        return result

    def save_latest(self, envelope: dict[str, Any]) -> None:
        import json

        encoded = json.dumps(envelope, separators=(",", ":"))
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO latest_data(device_id,data_type,version,timestamp,sequence,envelope_json,updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id,data_type) DO UPDATE SET
                  version=excluded.version, timestamp=excluded.timestamp,
                  sequence=excluded.sequence, envelope_json=excluded.envelope_json,
                  updated_at=excluded.updated_at
                """,
                (
                    envelope["device_id"],
                    envelope["data_type"],
                    envelope["version"],
                    envelope["timestamp"],
                    envelope["sequence"],
                    encoded,
                    now_ms(),
                ),
            )
            self._conn.execute(
                "INSERT INTO upload_events(device_id,data_type,occurred_at,payload_bytes) VALUES (?,?,?,?)",
                (envelope["device_id"], envelope["data_type"], now_ms(), len(encoded.encode("utf-8"))),
            )
            self._conn.execute(
                """
                INSERT INTO data_totals(device_id,upload_count,total_bytes,last_data_at)
                VALUES (?,1,?,?)
                ON CONFLICT(device_id) DO UPDATE SET
                  upload_count=upload_count+1,
                  total_bytes=total_bytes+excluded.total_bytes,
                  last_data_at=excluded.last_data_at
                """,
                (envelope["device_id"], len(encoded.encode("utf-8")), now_ms()),
            )

    def latest_sequence(self, device_id: str, data_type: str) -> int | None:
        """Return the newest sequence across canonical and historical type keys."""
        canonical = canonical_data_type(data_type)
        aliases = [canonical]
        aliases.extend(historical for historical, target in DATA_TYPE_ALIASES.items() if target == canonical)
        placeholders = ",".join("?" for _ in aliases)
        with self._lock:
            row = self._conn.execute(
                f"SELECT MAX(sequence) AS sequence FROM latest_data WHERE device_id=? AND data_type IN ({placeholders})",
                [device_id, *aliases],
            ).fetchone()
        return int(row["sequence"]) if row and row["sequence"] is not None else None

    def latest_for(self, device_id: str, data_types: set[str] | None = None) -> list[dict[str, Any]]:
        import json

        with self._lock:
            rows = self._conn.execute(
                "SELECT envelope_json FROM latest_data WHERE device_id=? ORDER BY data_type", (device_id,)
            ).fetchall()
        result = [json.loads(row["envelope_json"]) for row in rows]
        if data_types is None:
            return result
        canonical_types = {normalize_data_type(value) for value in data_types}
        return [
            row for row in result
            if normalize_data_type(row.get("data_type", "other")) in canonical_types
        ]

    def record_connection(self, role: str, device_id: str | None, remote: str) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO connections(role,device_id,connected_at,remote) VALUES (?, ?, ?, ?)",
                (role, device_id, now_ms(), remote),
            )
            return int(cur.lastrowid)

    def close_connection(self, connection_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE connections SET disconnected_at=? WHERE id=?", (now_ms(), connection_id)
            )

    def delete_device(self, device_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM devices WHERE device_id=?", (device_id,))
            self._conn.execute("DELETE FROM latest_data WHERE device_id=?", (device_id,))
            self._conn.execute("DELETE FROM tokens WHERE device_id=?", (device_id,))

    def update_device(self, device_id: str, *, name: str, device_type: str, capabilities: list[str]) -> None:
        import json

        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE devices SET name=?, device_type=?, capabilities_json=?, updated_at=? WHERE device_id=?",
                (name, device_type, json.dumps(capabilities), now_ms(), device_id),
            )

    def list_latest_data(self, device_id: str | None = None) -> list[dict[str, Any]]:
        import json

        with self._lock:
            if device_id:
                rows = self._conn.execute(
                    "SELECT envelope_json FROM latest_data WHERE device_id=? ORDER BY device_id, data_type",
                    (device_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT envelope_json FROM latest_data ORDER BY device_id, data_type"
                ).fetchall()
        result = []
        for row in rows:
            payload = json.loads(row["envelope_json"])
            payload["data_type_normalized"] = canonical_data_type(payload["data_type"])
            result.append(payload)
        return result

    def data_summary(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id,upload_count,total_bytes,last_data_at FROM data_totals ORDER BY device_id"
            ).fetchall()
        return {
            row["device_id"]: {
                "upload_count": int(row["upload_count"] or 0),
                "total_bytes": int(row["total_bytes"] or 0),
                "last_data_at": row["last_data_at"],
            }
            for row in rows
        }

    def stats(self) -> dict[str, int]:
        self.mark_stale_devices_offline(20_000)
        with self._lock:
            online = self._conn.execute("SELECT COUNT(*) FROM devices WHERE online=1").fetchone()[0]
            total = self._conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            latest = self._conn.execute("SELECT COUNT(*) FROM latest_data").fetchone()[0]
            uploads = self._conn.execute("SELECT COUNT(*) FROM upload_events").fetchone()[0]
            accesses = self._conn.execute("SELECT COUNT(*) FROM access_events").fetchone()[0]
        return {"devices": total, "online_devices": online, "latest_data": latest, "upload_events": uploads, "access_events": accesses}

    @staticmethod
    def _token_from_row(row: sqlite3.Row | dict[str, Any]) -> TokenRecord:
        return TokenRecord(
            token_id=int(row["id"]),
            token_hash=str(row["token_hash"]),
            token_value=row["token_value"],
            token_kind=str(row["kind"]),
            device_id=row["device_id"],
            enabled=bool(row["enabled"]),
            label=str(row["label"]),
            created_at=int(row["created_at"]),
            last_used_at=row["last_used_at"],
            note=str(row["note"] or ""),
        )


def safe_compare_token_hash(token: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_token(token), expected_hash)
