from __future__ import annotations

import base64
import ipaddress
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, field_validator, model_validator


DataType = Literal["wifi", "bluetooth", "cell", "gps", "gnss", "sensor", "environment", "other"]
STANDARD_DATA_TYPES = frozenset({"wifi", "bluetooth", "cell", "gps", "gnss", "sensor", "environment", "other"})
DATA_TYPE_ALIASES = {
    "ble": "bluetooth",
    "bluetooth_data": "bluetooth",
    "cellular": "cell",
    "gnss.route": "gnss",
    "gps.route": "gps",
    "sensor.temperature": "sensor",
    "sensor.accelerometer": "sensor",
}
MAX_DATA_TYPES = 32
HEX_RE = re.compile(r"^[0-9A-Fa-f]*$")
UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def normalize_data_type(value: str, *, allow_alias: bool = True) -> str:
    if not isinstance(value, str):
        raise ValueError("data_type must be a string")
    value = value.strip().lower()
    if allow_alias:
        value = DATA_TYPE_ALIASES.get(value, value)
        if value.startswith("sensor."):
            value = "sensor"
        elif value.startswith("gnss."):
            value = "gnss"
    if value not in STANDARD_DATA_TYPES:
        raise ValueError(f"unsupported data_type: {value}")
    return value


def canonical_data_type(value: str) -> str:
    """Return a safe display/routing type for persisted legacy rows."""
    try:
        return normalize_data_type(value)
    except ValueError:
        return "other"


class ExtraModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class WiFiNetwork(ExtraModel):
    ssid: str | None = None
    bssid: str | None = Field(default=None, pattern=r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
    signal_dbm: StrictFloat | None = Field(default=None, ge=-150, le=0)
    rssi: StrictFloat | None = Field(default=None, ge=-150, le=0)
    frequency_mhz: StrictFloat | None = Field(default=None, gt=0)
    channel: StrictInt | None = Field(default=None, ge=0)
    band: Literal["2_4ghz", "5ghz", "6ghz", "unknown"] | None = None
    security: list[str] | None = None
    hidden: bool | None = None
    timestamp: StrictInt | None = Field(default=None, gt=0)


class WiFiData(ExtraModel):
    scan_started_at: StrictInt | None = Field(default=None, gt=0)
    scan_finished_at: StrictInt | None = Field(default=None, gt=0)
    interface: str | None = None
    is_connected: bool = False
    gateway: str | None = None
    dns_servers: list[str] = Field(default_factory=list)
    ip_address: str | None = None
    networks: list[WiFiNetwork] = Field(default_factory=list)

    @field_validator("gateway", "ip_address")
    @classmethod
    def validate_ip_address(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ipaddress.ip_address(value)
            except ValueError as error:
                raise ValueError("WiFi connection addresses must be valid IPv4/IPv6 strings") from error
        return value

    @field_validator("dns_servers")
    @classmethod
    def validate_dns_servers(cls, value: list[str]) -> list[str]:
        for address in value:
            try:
                ipaddress.ip_address(address)
            except ValueError as error:
                raise ValueError("dns_servers must contain valid IPv4/IPv6 strings") from error
        return value

    @model_validator(mode="after")
    def validate_connection_details(self) -> "WiFiData":
        if self.is_connected and (not self.gateway or not self.dns_servers or not self.ip_address):
            raise ValueError("connected WiFi data requires gateway, dns_servers, and ip_address")
        return self


class BluetoothDevice(ExtraModel):
    address: str | None = Field(default=None, pattern=r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
    address_type: Literal["public", "random", "static_random", "unknown"] | None = None
    name: str | None = None
    is_connected: bool | None = None
    is_paired: bool | None = None
    rssi: StrictFloat | None = Field(default=None, ge=-150, le=0)
    tx_power: StrictFloat | None = None
    manufacturer_id: StrictInt | None = Field(default=None, ge=0, le=65535)
    manufacturer_data: str | None = None
    service_uuids: list[str] | None = None
    service_data: dict[str, str] | None = None
    raw: str | None = None
    rawHex: str | None = None
    rawLength: StrictInt | None = Field(default=None, ge=0)
    timestamp: StrictInt | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_binary(self) -> "BluetoothDevice":
        for field in ("manufacturer_data", "raw"):
            value = getattr(self, field)
            if value is not None:
                try:
                    base64.b64decode(value, validate=True)
                except Exception as error:
                    raise ValueError(f"{field} must be valid Base64") from error
        if self.rawHex is not None and (len(self.rawHex) % 2 or not HEX_RE.fullmatch(self.rawHex)):
            raise ValueError("rawHex must be an even-length HEX string without 0x prefix")
        if self.service_data:
            for uuid, value in self.service_data.items():
                if not UUID_RE.fullmatch(uuid):
                    raise ValueError("service_data keys must be UUIDs")
                try:
                    base64.b64decode(value, validate=True)
                except Exception as error:
                    raise ValueError("service_data values must be valid Base64") from error
        return self


class BluetoothData(ExtraModel):
    scan_started_at: int | None = Field(default=None, gt=0)
    scan_finished_at: int | None = Field(default=None, gt=0)
    technology: Literal["ble", "bluetooth_classic", "unknown"] = "unknown"
    is_enabled: bool | None = None
    devices: list[BluetoothDevice] = Field(default_factory=list)


class CellObservation(ExtraModel):
    radio: str | None = None
    technology: str | None = None
    mcc: str | None = Field(default=None, pattern=r"^\d{1,3}$")
    mnc: str | None = Field(default=None, pattern=r"^\d{1,3}$")
    lac: StrictInt | None = Field(default=None, ge=0)
    tac: StrictInt | None = Field(default=None, ge=0)
    cid: StrictInt | None = Field(default=None, ge=0)
    pci: StrictInt | None = Field(default=None, ge=0)
    arfcn: StrictInt | None = Field(default=None, ge=0)
    rssi: StrictFloat | None = None
    signal_dbm: StrictFloat | None = None
    rsrp: StrictFloat | None = None
    rsrq: StrictFloat | None = None
    asu: StrictFloat | None = None


class CellData(ExtraModel):
    observed_at: StrictInt | None = Field(default=None, gt=0)
    network_type: str | None = None
    sim_slot: StrictInt | None = Field(default=None, ge=0)
    is_connected: bool | None = None
    registered: bool | None = None
    serving: CellObservation | None = None
    neighbors: list[CellObservation] = Field(default_factory=list)


class GPSPoint(ExtraModel):
    timestamp: StrictInt | None = Field(default=None, gt=0)
    latitude: StrictFloat = Field(ge=-90, le=90)
    longitude: StrictFloat = Field(ge=-180, le=180)
    altitude_m: StrictFloat | None = None
    accuracy_m: StrictFloat | None = Field(default=None, ge=0)


class GPSData(ExtraModel):
    fix_at: StrictInt | None = Field(default=None, gt=0)
    provider: str | None = None
    latitude: StrictFloat | None = Field(default=None, ge=-90, le=90)
    longitude: StrictFloat | None = Field(default=None, ge=-180, le=180)
    altitude_m: StrictFloat | None = None
    accuracy_m: StrictFloat | None = Field(default=None, ge=0)
    speed_mps: StrictFloat | None = Field(default=None, ge=0)
    bearing_deg: StrictFloat | None = Field(default=None, ge=0, lt=360)
    satellites: StrictInt | None = Field(default=None, ge=0)
    fix_quality: str | None = None
    mocked: bool | None = None
    points: list[GPSPoint] = Field(default_factory=list)


class GNSSSatellite(ExtraModel):
    azimuth_deg: StrictFloat | None = Field(default=None, ge=0, lt=360)
    elevation_deg: StrictFloat | None = Field(default=None, ge=0, le=90)
    type: Literal["gps", "glonass", "galileo", "beidou", "qzss", "navic", "sbas", "unknown"] = "unknown"
    svid: StrictInt = Field(ge=0)
    frequency_mhz: StrictFloat | None = Field(default=None, gt=0)
    snr_db: StrictFloat | None = None
    almanac: bool | None = None
    ephemeris: bool | None = None
    used: bool | None = None


class GNSSData(ExtraModel):
    fix_at: int | None = Field(default=None, gt=0)
    constellation: str | None = None
    satellites: list[GNSSSatellite] = Field(default_factory=list)


class SensorSample(ExtraModel):
    timestamp: StrictInt = Field(gt=0)
    x: StrictFloat | None = None
    y: StrictFloat | None = None
    z: StrictFloat | None = None
    value: StrictFloat | None = None


class SensorData(ExtraModel):
    sensor_type: str | None = None
    sensor: str | None = None
    unit: str | None = None
    sampling_hz: StrictFloat | None = Field(default=None, gt=0)
    timestamp: StrictInt | None = Field(default=None, gt=0)
    value: StrictFloat | None = None
    values: list[StrictFloat] | None = None
    samples: list[SensorSample] = Field(default_factory=list)
    readings: list[SensorSample] = Field(default_factory=list)


class EnvironmentReading(ExtraModel):
    value: StrictFloat
    unit: Literal["degC", "percent", "hPa", "ppm", "ug/m3", "lux", "dBA"]


class EnvironmentData(ExtraModel):
    timestamp: int | None = Field(default=None, gt=0)
    readings: dict[str, EnvironmentReading] = Field(default_factory=dict)


class OtherData(ExtraModel):
    pass


DATA_MODELS = {
    "wifi": WiFiData, "bluetooth": BluetoothData, "cell": CellData,
    "gps": GPSData, "gnss": GNSSData, "sensor": SensorData,
    "environment": EnvironmentData, "other": OtherData,
}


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
    version: StrictInt = Field(default=1, ge=1, le=1)
    device_id: str = Field(min_length=1, max_length=128)
    data_type: str = Field(min_length=1, max_length=64)
    timestamp: StrictInt = Field(gt=0)
    sequence: StrictInt = Field(ge=0)
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("data_type")
    @classmethod
    def validate_data_type(cls, value: str) -> str:
        return normalize_data_type(value)

    @model_validator(mode="after")
    def validate_data_schema(self) -> "EnvironmentEnvelope":
        self.data = DATA_MODELS[self.data_type].model_validate(self.data).model_dump(exclude_unset=True)
        return self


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
            value = normalize_data_type(value)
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
