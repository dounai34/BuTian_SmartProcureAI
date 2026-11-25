import sqlite3
from contextlib import closing, contextmanager

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from psycopg import connect
from psycopg.rows import dict_row


@contextmanager
def approval_checkpointer(engine, *, setup=False):
    serde = JsonPlusSerializer(allowed_msgpack_modules=None)
    url = engine.url
    if engine.dialect.name == "sqlite":
        if not url.database or url.database == ":memory:":
            raise ValueError("审批检查点需要文件型 SQLite 或 PostgreSQL")
        # The business transaction holds a write lock while the graph saves its checkpoint.
        with closing(sqlite3.connect(url.database + ".langgraph", timeout=10, check_same_thread=False)) as conn:
            yield SqliteSaver(conn, serde=serde)
    else:
        dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
        with connect(dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row) as conn:
            saver = PostgresSaver(conn, serde=serde)
            if setup:
                # Serialize schema initialization across replicas.
                conn.execute("SELECT pg_advisory_lock(41504943001)")
                try:
                    saver.setup()
                finally:
                    conn.execute("SELECT pg_advisory_unlock(41504943001)")
            yield saver
