"""Backward-compatible entry point for the new package implementation."""

from remote_env_server.app import create_app


class RemoteEnvServerCore:
    def __init__(self, database_path: str = "./data/remote_env.sqlite3"):
        self.app = create_app(database_path=database_path)

    def start(self):
        return self.app

    def stop(self):
        return None
