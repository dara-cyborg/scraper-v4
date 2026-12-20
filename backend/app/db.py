import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack, closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, create_engine, event
from sqlalchemy.pool import NullPool
from starlette.concurrency import run_in_threadpool

from .core import event_bus


def migrate(connection: Connection, *, downgrade: bool = False) -> None:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )
    config.attributes["connection"] = connection
    if downgrade:
        command.downgrade(config, "base")
    else:
        command.upgrade(config, "head")


def _configure(db: sqlite3.Connection, _record: object) -> None:
    db.isolation_level = None
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA foreign_keys=ON")
    if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
        raise RuntimeError("SQLite WAL unavailable")


def _backup(path: Path) -> None:
    # SQLite backup includes committed WAL pages. Rotate only our seven reserved slots.
    slots = [path.with_name(f"hub-backup-{i}.db") for i in range(7)]
    target = min(slots, key=lambda p: p.stat().st_mtime_ns if p.exists() else -1)
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as dest:
        source.backup(dest)


class Database:
    def __init__(self, directory: Path, bus: event_bus.EventBus | None = None):
        self.bus = bus
        self.path = directory / "hub.db"
        self._lock = asyncio.Lock()
        self._resources = ExitStack()
        self._writer: Connection | None = None
        self._engine = create_engine(
            URL.create("sqlite", database=str(self.path)),
            poolclass=NullPool,
            hide_parameters=True,
            connect_args={"check_same_thread": False},
        )
        event.listen(self._engine, "connect", _configure)

    def _open(self) -> None:
        if self._writer is not None:
            raise RuntimeError("Already open")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with ExitStack() as resources:
            # Independent of hub.db so the process guard never blocks WAL readers.
            guard = resources.enter_context(
                closing(
                    sqlite3.connect(
                        self.path.with_suffix(".lock"), timeout=0, check_same_thread=False
                    )
                )
            )
            try:
                guard.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                raise RuntimeError("Cannot acquire exclusive hub worker lock") from exc
            if self.path.exists():
                _backup(self.path)
            writer = resources.enter_context(self._engine.connect())
            with writer.begin():
                writer.exec_driver_sql("BEGIN IMMEDIATE")
                migrate(writer)
                writer.exec_driver_sql("CREATE TEMP TABLE visible_comments(id INTEGER PRIMARY KEY)")
                if self.bus:
                    event_bus.install(writer)
            self._resources = resources.pop_all()
            self._writer = writer

    def _close(self) -> None:
        self._writer = None
        self._resources.close()
        self._engine.dispose()

    async def _serialized[T](self, work: Callable[[], T]) -> T:
        async with self._lock:
            # A cancelled request cannot release the writer while its thread is still running.
            task = asyncio.create_task(run_in_threadpool(work))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                raise

    async def open(self) -> None:
        await self._serialized(self._open)

    async def close(self) -> None:
        await self._serialized(self._close)

    async def write[T](self, work: Callable[[Connection], T]) -> T:
        loop = asyncio.get_running_loop()

        def transaction() -> T:
            if self._writer is None:
                raise RuntimeError("Database is closed")
            with self._writer.begin():
                self._writer.exec_driver_sql("BEGIN IMMEDIATE")
                result = work(self._writer)
                events = event_bus.drain(self._writer) if self.bus else []
            if self.bus and events:
                loop.call_soon_threadsafe(self.bus.publish, events)
            return result

        return await self._serialized(transaction)

    async def read[T](self, work: Callable[[Connection], T]) -> T:
        def snapshot() -> T:
            if self._writer is None:
                raise RuntimeError("Database is closed")
            with self._engine.connect() as reader:
                reader.exec_driver_sql("PRAGMA query_only=ON")
                reader.exec_driver_sql("BEGIN")
                return work(reader)

        return await run_in_threadpool(snapshot)
