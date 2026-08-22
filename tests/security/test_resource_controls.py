from remote_env_server.bus import RateLimiter


def test_rate_limiter_reclaims_expired_device_keys(monkeypatch):
    clock = iter([0.0, 61.0])
    monkeypatch.setattr("remote_env_server.bus.time.monotonic", lambda: next(clock))
    limiter = RateLimiter(max_events=1, window_seconds=60)

    assert limiter.allow("loadtest-device") is True
    assert limiter.allow("loadtest-new-device") is True
    assert "loadtest-device" not in limiter._events
    assert "loadtest-new-device" in limiter._events
