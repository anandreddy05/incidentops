"""LangGraph checkpoints in PostgreSQL: the saved state of a paused agent.

The tables (``checkpoints``, ``checkpoint_*``) belong to LangGraph, which creates
and migrates them itself; Alembic ignores them.
"""

import asyncio
import threading
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import Connection
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from incidentops_api.core.config import get_settings

# Two first runs at the same time must not both create the tables.
_SETUP_LOCK = threading.Lock()


class ThreadedPostgresSaver(PostgresSaver):
    """The synchronous saver for asynchronous graphs, through threads.

    LangGraph's own ``AsyncPostgresSaver`` needs psycopg's async connections,
    which do not work on the event loop uvicorn uses on Windows.
    """

    async def aget_tuple(self, config):
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(self, config, **options: Any) -> AsyncIterator:
        for item in await asyncio.to_thread(lambda: [*self.list(config, **options)]):
            yield item

    async def aput(self, config, checkpoint, metadata, new_versions):
        return await asyncio.to_thread(
            self.put, config, checkpoint, metadata, new_versions
        )

    async def aput_writes(self, config, writes, task_id, task_path=""):
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id):
        await asyncio.to_thread(self.delete_thread, thread_id)


def _connect(database_url: str) -> ThreadedPostgresSaver:
    # psycopg takes the URL without SQLAlchemy's driver name.
    url = make_url(database_url).set(drivername="postgresql")
    connection = Connection.connect(
        url.render_as_string(hide_password=False),
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    )
    saver = ThreadedPostgresSaver(connection)
    try:
        with _SETUP_LOCK:
            saver.setup()
    except Exception:
        connection.close()
        raise
    return saver


@asynccontextmanager
async def open_checkpointer(
    database_url: str | None = None,
) -> AsyncGenerator[BaseCheckpointSaver]:
    """A checkpointer on a connection of its own, by default to ``DATABASE_URL``.
    Creates LangGraph's tables if they are missing.
    """
    saver = await asyncio.to_thread(
        _connect, database_url or get_settings().database_url
    )
    try:
        yield saver
    finally:
        await asyncio.to_thread(saver.conn.close)
