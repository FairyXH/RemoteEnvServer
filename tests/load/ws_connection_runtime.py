from __future__ import annotations

import asyncio
import json
import os
import statistics
import time
from pathlib import Path

import websockets

BASE = "ws://127.0.0.1:8000/ws"
OUT = Path("tests/load/ws_runtime_results.json")


def token_from_env() -> str:
    # Runtime test uses an existing localhost management token supplied by env.
    token = os.environ.get("REMOTE_ENV_WS_TEST_TOKEN", "")
    if not token:
        raise SystemExit("REMOTE_ENV_WS_TEST_TOKEN is required")
    return token


async def open_one(token: str):
    started = time.perf_counter()
    ws = await websockets.connect(BASE, open_timeout=10, max_size=1 << 20)
    await ws.send(json.dumps({"type": "auth", "role": "consumer", "token": token}))
    auth = json.loads(await asyncio.wait_for(ws.recv(), 10))
    device_list = json.loads(await asyncio.wait_for(ws.recv(), 10))
    return ws, time.perf_counter() - started, auth, device_list


async def stage(token: str, count: int):
    started = time.perf_counter()
    results = await asyncio.gather(*(open_one(token) for _ in range(count)), return_exceptions=True)
    elapsed = time.perf_counter() - started
    sockets = [item[0] for item in results if not isinstance(item, Exception)]
    durations = [item[1] for item in results if not isinstance(item, Exception)]
    failures = [str(item) for item in results if isinstance(item, Exception)]
    await asyncio.sleep(0.25)
    for ws in sockets:
        await ws.close()
    await asyncio.sleep(0.25)
    return {
        "requested": count,
        "success": len(sockets),
        "failed": len(failures),
        "stage_seconds": round(elapsed, 3),
        "connect_p50_ms": round(statistics.median(durations) * 1000, 2) if durations else None,
        "connect_p95_ms": round(sorted(durations)[max(0, int(len(durations) * .95) - 1)] * 1000, 2) if durations else None,
        "errors": failures[:3],
    }


async def main():
    token = token_from_env()
    results = []
    for count in (10, 50, 100, 200, 500):
        try:
            results.append(await stage(token, count))
        except Exception as exc:
            results.append({"requested": count, "fatal": str(exc)})
            break
    OUT.write_text(json.dumps({"base": BASE, "stages": results}, indent=2), encoding="ascii")
    print(json.dumps({"stages": results}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
