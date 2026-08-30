from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from .database import Database, TokenRecord, now_ms, token_fingerprint
from .models import AuthMessage, DeviceRegistration, EnvironmentEnvelope, HeartbeatMessage, SubscriptionMessage, canonical_data_type, normalize_data_type

LOGGER = logging.getLogger("remote_env.server")


@dataclass(eq=False)
class Session:
    websocket: WebSocket
    role: str
    device_id: str | None
    token_id: int
    connection_id: int
    subscriptions: dict[str, set[str]] = field(default_factory=dict)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_sends: int = 0


class RateLimiter:
    def __init__(self, max_events: int = 60, window_seconds: float = 60.0):
        self.max_events = max_events
        self.window_seconds = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        current = time.monotonic()
        for stale_key, stale_events in list(self._events.items()):
            while stale_events and current - stale_events[0] > self.window_seconds:
                stale_events.popleft()
            if not stale_events:
                self._events.pop(stale_key, None)
        events = self._events[key]
        if len(events) >= self.max_events:
            return False
        events.append(current)
        return True


class RemoteBus:
    def __init__(self, database: Database, *, max_message_bytes: int = 1 << 20, max_connections: int = 500, max_subscriptions: int = 500, max_pending_sends: int = 100):
        self.database = database
        self.max_message_bytes = max_message_bytes
        self.max_connections = max_connections
        self.max_subscriptions = max_subscriptions
        self.max_pending_sends = max_pending_sends
        self.sessions: set[Session] = set()
        self._lock = asyncio.Lock()
        self.rate_limiter = RateLimiter()
        self.metrics = {"messages": 0, "data_messages": 0, "bytes": 0, "errors": 0}

    async def invalidate_token(self, token_id: int, *, reason: str = "token disabled") -> int:
        async with self._lock:
            sessions = [session for session in self.sessions if session.token_id == token_id]
        closed = 0
        for session in sessions:
            try:
                await session.websocket.close(code=4001, reason=reason)
                closed += 1
            except Exception:
                LOGGER.debug("failed to close invalidated token session token_id=%s", token_id, exc_info=True)
        return closed

    async def handle(self, websocket: WebSocket) -> None:
        await websocket.accept()
        session: Session | None = None
        try:
            raw = await websocket.receive_text()
            if len(raw.encode("utf-8")) > self.max_message_bytes:
                await self.send_error(websocket, "payload_too_large", "message exceeds limit", False)
                return
            async with self._lock:
                at_capacity = len(self.sessions) >= self.max_connections
            if at_capacity:
                await self.send_error(websocket, "connection_limit", "connection limit exceeded", False)
                await websocket.close(code=4003, reason="connection limit")
                return
            session = await self.authenticate(websocket, raw)
            if session is None:
                return
            async with self._lock:
                if len(self.sessions) >= self.max_connections:
                    await self.send_error(websocket, "connection_limit", "connection limit exceeded", False)
                    await websocket.close(code=4003, reason="connection limit")
                    return
                self.sessions.add(session)
            await self.send_device_list(session)
            await self.receive_loop(session)
        except WebSocketDisconnect:
            pass
        except Exception:
            LOGGER.exception("websocket handler failed")
        finally:
            if session is not None:
                async with self._lock:
                    self.sessions.discard(session)
                self.database.close_connection(session.connection_id)
                if session.device_id:
                    async with self._lock:
                        same_device_active = any(
                            other.device_id == session.device_id for other in self.sessions
                        )
                    if not same_device_active:
                        self.database.set_device_online(session.device_id, False)
                if session.role in {"collector", "consumer"} and session.device_id:
                    asyncio.create_task(self.broadcast_device_list())

    async def authenticate(self, websocket: WebSocket, raw: str) -> Session | None:
        try:
            message = AuthMessage.model_validate_json(raw)
        except ValidationError:
            await self.send_error(websocket, "invalid_message", "invalid auth message", False)
            return None
        if message.type != "auth" or message.role not in {"consumer", "collector"}:
            await self.send_error(websocket, "unauthorized", "invalid role", False)
            return None
        kind = "device" if message.role == "collector" else "consumer"
        record = self.database.authenticate(message.token, kind=kind, device_id=message.device_id)
        if record is None:
            LOGGER.warning("authentication failed role=%s fingerprint=%s", message.role, token_fingerprint(message.token))
            await self.send_error(websocket, "invalid_token", "authentication failed", False)
            return None
        if message.role == "collector":
            if message.device is None or message.device_id is None:
                await self.send_error(websocket, "invalid_message", "collector device metadata required", False)
                return None
            device_id = message.device_id
            device = message.device
            role = "collector"
        else:
            device_id = message.device_id or f"consumer-{record.token_id}"
            if record.device_id is not None and record.device_id != device_id:
                await self.send_error(websocket, "device_identity_conflict", "consumer token is bound to another client", False)
                return None
            device = message.device or DeviceRegistration(name=f"Consumer {record.token_id}", device_type="consumer", capabilities=[])
            role = "client"
            if record.device_id is None:
                self.database.bind_consumer_device(record.token_id, device_id)
        self.database.upsert_device(
            device_id=device_id,
            name=device.name,
            device_type=device.device_type,
            capabilities=device.capabilities,
            online=True,
            role=role,
            remote=str(websocket.client),
        )
        connection_id = self.database.record_connection(message.role, device_id, str(websocket.client))
        session = Session(websocket, message.role, device_id, record.token_id, connection_id)
        await websocket.send_json(
            {"type": "auth_result", "success": True, "role": message.role, "server_time": now_ms()}
        )
        return session

    async def handle_ping(self, session: Session) -> None:
        await self.send_json(session, {"type": "pong", "server_time": now_ms()})
        if session.role == "consumer":
            await self.send_latest_subscriptions(session)
        if session.device_id:
            self.database.set_device_online(session.device_id, True)
            asyncio.create_task(self.broadcast_device_list())

    async def receive_loop(self, session: Session) -> None:
        while True:
            raw = await session.websocket.receive_text()
            self.metrics["messages"] += 1
            self.metrics["bytes"] += len(raw.encode("utf-8"))
            if len(raw.encode("utf-8")) > self.max_message_bytes:
                await self.send_error(session.websocket, "payload_too_large", "message exceeds limit", False)
                return
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                await self.send_error(session.websocket, "invalid_message", "invalid JSON", False)
                continue
            message_type = message.get("type")
            if message_type == "environment_data":
                await self.handle_environment_data(session, message)
            elif message_type in {"subscribe", "unsubscribe", "refresh"}:
                await self.handle_subscription(session, message)
            elif message_type == "heartbeat":
                await self.handle_heartbeat(session, message)
            elif message_type == "ping":
                await self.handle_ping(session)
            else:
                await self.send_error(session.websocket, "invalid_message", "unsupported message type", True)

    async def handle_environment_data(self, session: Session, message: dict[str, Any]) -> None:
        if session.role != "collector" or not session.device_id:
            await self.send_error(session.websocket, "unauthorized", "only collectors may upload", False)
            return
        if not self.rate_limiter.allow(session.device_id):
            await self.send_error(session.websocket, "rate_limited", "device upload rate exceeded", True)
            return
        try:
            envelope = EnvironmentEnvelope.model_validate(message)
        except ValidationError as error:
            await self.send_error(session.websocket, "invalid_message", str(error), False)
            return
        if envelope.device_id != session.device_id:
            await self.send_error(session.websocket, "unknown_device", "device identity mismatch", False)
            return
        latest_sequence = self.database.latest_sequence(envelope.device_id, envelope.data_type)
        if latest_sequence is not None and envelope.sequence <= latest_sequence:
            await self.send_error(session.websocket, "sequence_rejected", "sequence is not newer", True)
            return
        payload = envelope.model_dump()
        self.database.save_latest(payload)
        self.database.mark_device_data(envelope.device_id, envelope.timestamp)
        self.metrics["data_messages"] += 1
        await self.send_json(session, {
            "type": "data_result", "success": True, "device_id": envelope.device_id,
            "data_type": envelope.data_type, "sequence": envelope.sequence,
        })
        asyncio.create_task(self.broadcast_environment(payload))

    async def send_json(self, session: Session, payload: dict[str, Any]) -> bool:
        try:
            async with session.send_lock:
                await asyncio.wait_for(session.websocket.send_json(payload), timeout=2.0)
            return True
        except Exception:
            LOGGER.debug("session send failed role=%s device=%s", session.role, session.device_id, exc_info=True)
            async with self._lock:
                self.sessions.discard(session)
            return False

    def schedule_send(self, session: Session, payload: dict[str, Any]) -> bool:
        if session.pending_sends >= self.max_pending_sends:
            asyncio.create_task(session.websocket.close(code=4002, reason="slow consumer"))
            return False
        session.pending_sends += 1

        async def deliver() -> None:
            try:
                await self.send_json(session, payload)
            finally:
                session.pending_sends = max(0, session.pending_sends - 1)

        asyncio.create_task(deliver())
        return True

    async def send_latest_subscriptions(self, session: Session) -> None:
        for device_id, data_types in list(session.subscriptions.items()):
            if not self.consumer_can_access(session, device_id):
                session.subscriptions.pop(device_id, None)
                continue
            for payload in self.database.latest_for(device_id, data_types):
                self.database.record_access_event(
                    session.token_id,
                    device_id,
                    payload["data_type"],
                    now_ms(),
                    len(json.dumps(payload, separators=(",", ":")).encode("utf-8")),
                )
                await self.send_json(session, {**payload, "cached": True})

    async def handle_subscription(self, session: Session, message: dict[str, Any]) -> None:
        if session.role != "consumer":
            await self.send_error(session.websocket, "unauthorized", "only consumers may subscribe", False)
            return
        try:
            subscription = SubscriptionMessage.model_validate(message)
        except ValidationError as error:
            await self.send_error(session.websocket, "invalid_message", str(error), False)
            return
        if not self.consumer_can_access(session, subscription.device_id):
            session.subscriptions.pop(subscription.device_id, None)
            await self.send_error(session.websocket, "access_denied", "client is not authorized for this collector", False)
            return
        data_types = set(subscription.data_types)
        if subscription.type in {"subscribe", "refresh"}:
            if subscription.device_id not in session.subscriptions and len(session.subscriptions) >= self.max_subscriptions:
                await self.send_error(session.websocket, "subscription_limit", "subscription limit exceeded", False)
                return
            session.subscriptions[subscription.device_id] = data_types
            for payload in self.database.latest_for(subscription.device_id, data_types):
                payload = dict(payload)
                payload["cached"] = subscription.type != "refresh"
                payload["refresh"] = subscription.type == "refresh"
                self.database.record_access_event(
                    session.token_id,
                    subscription.device_id,
                    payload["data_type"],
                    now_ms(),
                    len(json.dumps(payload, separators=(",", ":")).encode("utf-8")),
                )
                await self.send_json(session, payload)
        else:
            session.subscriptions.pop(subscription.device_id, None)
        await self.send_json(
            session,
            {
                "type": "subscription_result",
                "success": True,
                "device_id": subscription.device_id,
                "data_types": sorted(data_types),
            }
        )

    async def handle_heartbeat(self, session: Session, message: dict[str, Any]) -> None:
        try:
            heartbeat = HeartbeatMessage.model_validate(message)
        except ValidationError:
            await self.send_error(session.websocket, "invalid_message", "invalid heartbeat", True)
            return
        await self.send_json(session, {
            "type": "pong", "timestamp": heartbeat.timestamp, "server_time": now_ms()
        })
        if session.device_id:
            self.database.set_device_online(session.device_id, True)
            asyncio.create_task(self.broadcast_device_list())

    async def broadcast_environment(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            sessions = [
                session for session in self.sessions
                if session.role == "consumer"
                and self.consumer_can_access(session, payload["device_id"])
                and canonical_data_type(payload["data_type"]) in session.subscriptions.get(payload["device_id"], set())
            ]
        for session in sessions:
            self.database.record_access_event(
                session.token_id,
                payload["device_id"],
                payload["data_type"],
                now_ms(),
                len(json.dumps(payload, separators=(",", ":")).encode("utf-8")),
            )
            self.schedule_send(session, {**payload, "cached": False})

    def consumer_can_access(self, session: Session, device_id: str) -> bool:
        return session.role == "consumer" and self.database.consumer_can_access(session.token_id, device_id)

    def visible_devices(self, session: Session) -> list[dict[str, Any]]:
        devices = self.database.list_devices()
        if session.role != "consumer":
            return devices
        return [
            device for device in devices
            if device["role"] == "collector" and self.consumer_can_access(session, device["device_id"])
        ]

    async def send_device_list(self, session: Session) -> None:
        await self.send_json(session, {"type": "device_list", "devices": self.visible_devices(session)})

    async def broadcast_device_list(self) -> None:
        async with self._lock:
            consumers = [session for session in self.sessions if session.role == "consumer"]
        for session in consumers:
            self.schedule_send(session, {
                "type": "device_list",
                "devices": self.visible_devices(session),
            })

    async def send_error(self, websocket: WebSocket, code: str, message: str, retryable: bool) -> None:
        self.metrics["errors"] += 1
        await websocket.send_json({"type": "error", "code": code, "message": message, "retryable": retryable})
