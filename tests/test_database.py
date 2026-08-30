from remote_env_server.database import Database


def test_latest_lookup_and_sequence_include_historical_aliases(tmp_path):
    database = Database(tmp_path / "remote.sqlite3")
    try:
        database.upsert_device(device_id="d1", name="D1", device_type="test", capabilities=[], online=False)
        database.create_token(kind="device", device_id="d1", label="D1")
        database.save_latest({
            "type": "environment_data", "version": 1, "device_id": "d1",
            "data_type": "ble", "timestamp": 1000, "sequence": 7, "data": {},
        })
        assert database.latest_sequence("d1", "bluetooth") == 7
        assert database.latest_for("d1", {"bluetooth"})[0]["data_type"] == "ble"
    finally:
        database.close()
