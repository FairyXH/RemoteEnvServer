from __future__ import annotations

import argparse
import logging

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Remote Environment WebSocket server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="./data/remote_env.sqlite3")
    parser.add_argument("--prefix", default=None, help="public reverse-proxy path prefix, e.g. /envser")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from remote_env_server.app import create_app

    uvicorn.run(create_app(database_path=args.db, proxy_prefix=args.prefix), host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
