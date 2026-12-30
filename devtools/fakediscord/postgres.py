"""A throwaway PostgreSQL, and one fresh database per bot."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def _tool(name: str) -> str:
    places = [shutil.which(name)] + sorted(
        (str(p) for p in Path("/usr/lib/postgresql").glob(f"*/bin/{name}")), reverse=True)
    found = next((p for p in places if p), None)
    if not found:
        raise SystemExit("PostgreSQL is missing (initdb not found). Install it, or give "
                         "WASH_DATABASE_URL, a server where databases can be created.")
    return found


class Postgres:
    """``url(name)`` creates an empty database from a template that has the tables."""

    def __init__(self) -> None:
        self.given = os.environ.get("WASH_DATABASE_URL", "").rstrip("/")
        self.folder: str | None = None
        self.names: list = []

    def start(self) -> "Postgres":
        if self.given:
            self.base = self.given
            return self
        self.folder = tempfile.mkdtemp(prefix="moddy-wash-")
        root = os.geteuid() == 0 if hasattr(os, "geteuid") else False
        self._as = ["runuser", "-u", "postgres", "--"] if root else []  # postgres refuses root
        if root:
            shutil.chown(self.folder, "postgres")
        data = f"{self.folder}/data"
        self._run(_tool("initdb"), "-D", data, "-A", "trust", "-U", "postgres", "--no-sync",
                  "-E", "UTF8", "--locale=C.UTF-8")
        options = f"-k {self.folder} -c listen_addresses= -c fsync=off -c synchronous_commit=off " \
                  "-c full_page_writes=off -c max_connections=200"
        self._run(_tool("pg_ctl"), "-D", data, "-w", "-l", f"{self.folder}/log", "-o", options, "start")
        atexit.register(self.stop)
        self.base = "postgresql://postgres@"
        return self

    def _run(self, *command: str) -> None:
        done = subprocess.run([*self._as, *command], capture_output=True, text=True, cwd="/")
        if done.returncode:
            raise SystemExit(f"{command[0]} failed: {done.stderr or done.stdout}")

    def url(self, name: str) -> str:
        if self.given:
            return f"{self.base}/{name}"
        return f"{self.base}/{name}?host={self.folder}"

    async def create(self, name: str, *, template: str | None = None) -> str:
        import asyncpg
        connection = await asyncpg.connect(self.url("postgres"))
        try:
            await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            await connection.execute(f'CREATE DATABASE "{name}"'
                                     + (f' TEMPLATE "{template}"' if template else ""))
        finally:
            await connection.close()
        return self.url(name)

    async def drop(self, name: str) -> None:
        import asyncpg
        connection = await asyncpg.connect(self.url("postgres"))
        try:
            await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await connection.close()

    async def cut(self, name: str) -> None:
        """Every connection to this database breaks, like a restart of the server."""
        import asyncpg
        connection = await asyncpg.connect(self.url("postgres"))
        try:
            await connection.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1", name)
        finally:
            await connection.close()

    def stop(self) -> None:
        if self.folder and Path(self.folder).exists():
            subprocess.run([*self._as, _tool("pg_ctl"), "-D", f"{self.folder}/data", "-m", "immediate",
                            "stop"], capture_output=True, cwd="/")
            shutil.rmtree(self.folder, ignore_errors=True)
