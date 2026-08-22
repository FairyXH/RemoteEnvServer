"""Bounded localhost load harness; credentials are supplied only by the environment."""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import httpx


BASE_URL = "http://127.0.0.1:8000"
MAX_REQUESTS = 5000
MAX_CONCURRENCY = 20
PREFIX = "loadtest-"


def admin_client() -> httpx.Client:
    password = os.environ["REMOTE_ENV_TEST_PASSWORD"]
    client = httpx.Client(base_url=BASE_URL, timeout=60.0)
    response = client.post("/admin/login", json={"password": password})
    response.raise_for_status()
    return client


def timed(request):
    started = time.perf_counter()
    response = request()
    elapsed = time.perf_counter() - started
    return response, elapsed


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index] * 1000


def batch_payload(start: int, count: int) -> dict:
    return {
        "items": [
            {
                "device_id": f"{PREFIX}{index:06d}",
                "name": f"{PREFIX}{index:06d}",
                "device_type": "loadtest",
                "role": "collector",
            }
            for index in range(start, start + count)
        ]
    }


def main() -> None:
    targets = [100, 500, 1000, 5000, 10000]
    results = {"base_url": BASE_URL, "targets": [], "concurrency": {}}
    client = admin_client()
    try:
        for target in targets:
            cleanup_loadtest_devices(client)
            started = time.perf_counter()
            created = 0
            next_id = 1
            while created < target:
                size = min(500, target - created)
                response = client.post("/api/devices/batch", json=batch_payload(next_id, size))
                response.raise_for_status()
                created += response.json()["count"]
                next_id += size
            elapsed = time.perf_counter() - started
            listed = client.get("/api/devices", params={"q": PREFIX, "page": 1, "page_size": 100})
            listed.raise_for_status()
            results["targets"].append({
                "devices": target,
                "status": response.status_code,
                "seconds": round(elapsed, 4),
                "rps": round(target / elapsed, 2),
                "listed_total": listed.json()["pagination"]["total"],
            })
        # Keep the concurrency run within the request and concurrency caps.
        payloads = [batch_payload(20001 + index, 1) for index in range(20)]
        durations: list[float] = []
        statuses: list[int] = []
        with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as pool:
            futures = [pool.submit(timed, lambda p=p: client.post("/api/devices/batch", json=p)) for p in payloads]
            for future in futures:
                response, elapsed = future.result()
                durations.append(elapsed)
                statuses.append(response.status_code)
        results["concurrency"] = {
            "requests": len(statuses),
            "max_workers": MAX_CONCURRENCY,
            "success": sum(200 <= status < 300 for status in statuses),
            "errors": sum(status >= 400 for status in statuses),
            "p50_ms": round(percentile(durations, 0.50), 2),
            "p95_ms": round(percentile(durations, 0.95), 2),
            "p99_ms": round(percentile(durations, 0.99), 2),
        }
        # Delete only the records created by this harness through the normal API.
        cleanup_loadtest_devices(client)
        results["cleanup_remaining"] = client.get("/api/devices", params={"q": PREFIX, "page": 1, "page_size": 100}).json()["pagination"]["total"]
    finally:
        client.close()
    print(json.dumps(results, ensure_ascii=True, indent=2))


def cleanup_loadtest_devices(client: httpx.Client) -> None:
    while True:
        listed = client.get("/api/devices", params={"q": PREFIX, "page": 1, "page_size": 100})
        listed.raise_for_status()
        device_ids = [row["device_id"] for row in listed.json()["devices"]]
        if not device_ids:
            return
        for device_id in device_ids:
            response = client.delete(f"/api/devices/{device_id}")
            response.raise_for_status()


if __name__ == "__main__":
    main()