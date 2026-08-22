from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


DATA_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
MAX_DATA_TYPES = 32


class AuthMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = "auth"
    role: str
    token: str = Field(min_length=1, max_length=512)
    device_id: str | None = Field(default=None, min_length=1, max_length=128)
    device: "DeviceRegistration | None" = None


class DeviceRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    device_type: str = Field(min_length=1, max_length=64)
    capabilities: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("capabilities")
    @classmethod
    def normalize_capabilities(cls, values: list[str]) -> list[str]:
        return sorted({value.strip().lower() for value in values if value.strip()})


class EnvironmentEnvelope(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str = "environment_data"
    version: int = Field(default=1, ge=1, le=1)
    device_id: str = Field(min_length=1, max_length=128)
    data_type: str = Field(min_length=1, max_length=64)
    timestamp: int = Field(gt=0)
    sequence: int = Field(ge=0)
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("data_type")
    @classmethod
    def validate_data_type(cls, value: str) -> str:
        value = value.strip().lower()
        if not DATA_TYPE_RE.fullmatch(value):
            raise ValueError("data_type must match ^[a-z][a-z0-9_.-]{0,63}$")
        return value


class SubscriptionMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    device_id: str = Field(min_length=1, max_length=128)
    data_types: list[str] = Field(default_factory=list, max_length=MAX_DATA_TYPES)

    @field_validator("data_types")
    @classmethod
    def normalize_data_types(cls, values: list[str]) -> list[str]:
        result = []
        for value in values:
            value = value.strip().lower()
            if not DATA_TYPE_RE.fullmatch(value):
                raise ValueError(f"invalid data type: {value}")
            if value not in result:
                result.append(value)
        return result


class HeartbeatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    timestamp: int = Field(gt=0)


class TokenCreateRequest(BaseModel):
    kind: str = Field(pattern="^(consumer|device)$")
    device_id: str | None = Field(default=None, max_length=128)
    label: str = Field(default="", max_length=128)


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
    current_password: str = Field(min_length=12, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)
    confirm_password: str = Field(min_length=12, max_length=256)


class AdminSetupRequest(BaseModel):
    password: str = Field(min_length=12, max_length=256)
    password_confirm: str = Field(min_length=12, max_length=256)


class DeviceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    device_type: str = Field(min_length=1, max_length=64)
    capabilities: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("capabilities")
    @classmethod
    def normalize_capabilities(cls, values: list[str]) -> list[str]:
        return sorted({value.strip().lower() for value in values if value.strip()})


class DeviceCreateRequest(DeviceUpdateRequest):
    device_id: str = Field(min_length=1, max_length=128)


class TokenToggleRequest(BaseModel):
    enabled: bool


class TokenAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_all: bool = False
    device_ids: list[str] = Field(default_factory=list, max_length=1000)

    @field_validator("device_ids")
    @classmethod
    def normalize_device_ids(cls, values: list[str]) -> list[str]:
        return sorted({value.strip() for value in values if value.strip()})


class BatchActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int | str] = Field(min_length=1, max_length=500)
    action: str = Field(pattern="^(delete|enable|disable|authorize)$")
    allow_all: bool = False
    device_ids: list[str] = Field(default_factory=list, max_length=1000)


AuthMessage.model_rebuild()
