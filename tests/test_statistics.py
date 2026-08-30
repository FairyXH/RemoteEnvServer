from remote_env_server.database import Database


def test_statistics_adapts_bucket_to_bound_result_size(tmp_path):
    database = Database(tmp_path / "remote.sqlite3")
    try:
        database.upsert_device(device_id="d1", name="D1", device_type="test", capabilities=[], online=False)
        database.create_token(kind="device", device_id="d1", label="D1")
        for minute in range(12000):
            database.record_upload_event("d1", "wifi", minute * 60000, 10)
        result = database.statistics(0, 12000 * 60000, 60000)
        assert result["bucket_ms"] >= 120000
        assert len(result["uploads"]["d1"]) <= 10000
    finally:
        database.close()


def test_statistics_uses_time_index(tmp_path):
    database = Database(tmp_path / "remote.sqlite3")
    try:
        indexes = {row["name"] for row in database._conn.execute("PRAGMA index_list(upload_events)")}
        assert "idx_upload_events_time_device" in indexes
    finally:
        database.close()
