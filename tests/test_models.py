from remote_env_server.models import EnvironmentEnvelope


def test_standard_types_accept_and_aliases_normalize():
    for data_type in ("wifi", "bluetooth", "cell", "gps", "gnss", "sensor", "environment", "other"):
        envelope = EnvironmentEnvelope.model_validate({
            "type": "environment_data", "version": 1, "device_id": "d1",
            "data_type": data_type, "timestamp": 1760000000000, "sequence": 1,
            "data": {},
        })
        assert envelope.data_type == data_type

    assert EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "ble", "data": {},
    }).data_type == "bluetooth"


def test_standard_data_fields_are_typed_and_extensions_survive():
    envelope = EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "wifi", "data": {
            "networks": [{"ssid": "abc", "signal_dbm": -42, "vendor_field": 123}],
            "vendor_object": {"foo": "bar"},
        },
    })
    assert envelope.data["networks"][0]["vendor_field"] == 123
    assert envelope.data["vendor_object"] == {"foo": "bar"}


def test_wifi_connection_details_are_supported():
    envelope = EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "wifi", "data": {
            "is_connected": True,
            "gateway": "192.168.1.1",
            "dns_servers": ["1.1.1.1", "8.8.8.8"],
            "ip_address": "192.168.1.20",
        },
    })
    assert envelope.data["is_connected"] is True
    assert envelope.data["gateway"] == "192.168.1.1"
    assert envelope.data["dns_servers"] == ["1.1.1.1", "8.8.8.8"]


def test_connected_wifi_requires_connection_details():
    import pytest
    with pytest.raises(ValueError):
        EnvironmentEnvelope.model_validate({
            "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
            "data_type": "wifi", "data": {"is_connected": True},
        })
    with pytest.raises(ValueError):
        EnvironmentEnvelope.model_validate({
            "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
            "data_type": "wifi", "data": {
                "is_connected": True,
                "gateway": "invalid",
                "dns_servers": ["1.1.1.1"],
                "ip_address": "192.168.1.20",
            },
        })


def test_cell_and_bluetooth_connection_states_are_supported():
    cell = EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "cell", "data": {"is_connected": True, "registered": True},
    })
    assert cell.data["is_connected"] is True

    bluetooth = EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000001, "sequence": 2,
        "data_type": "bluetooth", "data": {
            "is_enabled": True,
            "devices": [{"name": "Headset", "is_connected": True, "is_paired": True}],
        },
    })
    device = bluetooth.data["devices"][0]
    assert device["is_connected"] is True
    assert device["is_paired"] is True


def test_invalid_standard_field_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        EnvironmentEnvelope.model_validate({
            "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
            "data_type": "wifi", "data": {"networks": [{"ssid": 123}]},
        })


def test_numeric_standard_fields_do_not_accept_numeric_strings():
    import pytest
    with pytest.raises(ValueError):
        EnvironmentEnvelope.model_validate({
            "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
            "data_type": "wifi", "data": {"networks": [{"signal_dbm": "-42"}]},
        })


def test_envelope_numeric_fields_do_not_accept_numeric_strings():
    import pytest
    base = {
        "device_id": "d1", "data_type": "other", "data": {},
        "version": 1, "timestamp": 1760000000000, "sequence": 1,
    }
    for field in ("version", "timestamp", "sequence"):
        payload = {**base, field: str(base[field])}
        with pytest.raises(ValueError):
            EnvironmentEnvelope.model_validate(payload)

    assert EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "sensor.temperature", "data": {"sensor": "temperature"},
    }).data_type == "sensor"
def test_historical_type_prefixes_normalize_to_parent_type():
    assert EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "sensor.temperature", "data": {"sensor": "temperature"},
    }).data_type == "sensor"
    assert EnvironmentEnvelope.model_validate({
        "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
        "data_type": "gnss.route", "data": {"points": []},
    }).data_type == "gnss"


def test_historical_only_types_are_rejected_on_new_upload():
    import pytest
    for data_type in ("sim", "battery", "sensor-temperature_v2"):
        with pytest.raises(ValueError):
            EnvironmentEnvelope.model_validate({
                "device_id": "d1", "timestamp": 1760000000000, "sequence": 1,
                "data_type": data_type, "data": {},
            })
