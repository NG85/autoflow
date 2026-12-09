import contextlib
import logging
import ssl
from typing import AsyncGenerator, Generator

from sqlmodel import create_engine, Session
from sqlalchemy import event
from sqlalchemy.orm import scoped_session, sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import DatabaseDialect, settings


# TiDB Serverless clusters have a limitation: if there are no active connections for 5 minutes,
# they will shut down, which closes all connections, so we need to recycle the connections
# (``pool_recycle``).
#
# **Two sync engines (same DSN):**
# - ``engine``: ``autocommit=True`` — required by Celery tasks / admin scripts / ``Scoped_Session``
#   and other legacy call sites that import ``engine`` directly.
# - ``engine_transactional``: no driver autocommit — used only by ``get_db_session`` (FastAPI
#   ``SessionDep``) so ``flush`` / ``rollback`` / ``commit`` are one real DB transaction; pool is
#   smaller than ``engine`` (API concurrency vs. batch workers).
engine = create_engine(
    str(settings.SQLALCHEMY_DATABASE_URI),
    connect_args={"autocommit": True},
    pool_size=20,
    max_overflow=40,
    pool_recycle=300,
    pool_pre_ping=True,
)

engine_transactional = create_engine(
    str(settings.SQLALCHEMY_DATABASE_URI),
    # ~O(100) concurrent humans: only in-flight API requests hold connections; 10+20 is a
    # reasonable default; raise if TiDB wait_timeout / pool exhaustion appears under burst saves.
    pool_size=10,
    max_overflow=20,
    pool_recycle=300,
    pool_pre_ping=True,
)

# create a scoped session, ensure in multi-threading environment, each thread has its own session
Scoped_Session = scoped_session(sessionmaker(bind=engine, class_=Session))


def _async_connect_args() -> dict:
    if settings.DATABASE_DIALECT != DatabaseDialect.TIDB or not settings.TIDB_SSL:
        return {}
    ssl_context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
    ssl_context.check_hostname = True
    return {"ssl": ssl_context}


async_engine = create_async_engine(
    str(settings.SQLALCHEMY_ASYNC_DATABASE_URI),
    pool_recycle=300,
    pool_pre_ping=True,
    connect_args=_async_connect_args(),
)


def prepare_db_connection(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    # Datetimes are stored as UTC. The session variable differs by engine.
    if settings.DATABASE_DIALECT == DatabaseDialect.POSTGRESQL:
        cursor.execute("SET TIME ZONE 'UTC'")
    else:
        cursor.execute("SET time_zone = '+00:00'")
    cursor.close()


event.listen(engine, "connect", prepare_db_connection)
event.listen(engine_transactional, "connect", prepare_db_connection)
event.listen(async_engine.sync_engine, "connect", prepare_db_connection)


def driver_autocommit(session: Session) -> bool:
    try:
        dbapi = session.connection().connection.dbapi_connection
    except Exception:
        return False
    getter = getattr(dbapi, "get_autocommit", None)  # pymysql
    if callable(getter):
        return bool(getter())
    return getattr(dbapi, "autocommit", False) is True  # psycopg


@contextlib.contextmanager
def savepoint(session: Session) -> Generator[None, None, None]:
    """出错只撤销这一段，不带坏调用方的事务。

    ``engine`` 的连接是驱动 autocommit：没有外层事务，PostgreSQL 拒绝 SAVEPOINT，TiDB 在
    RELEASE 时报 1305。这类连接上每条语句各自提交，出错本来就不影响别的语句，所以不开 SAVEPOINT。
    """
    if driver_autocommit(session):
        yield
        return
    with session.begin_nested():
        yield


def recover_session(session: Session) -> None:
    """flush 或提交失败后，会话要先回滚才能继续用；回滚本身失败不再往外抛。"""
    if session.is_active:
        return
    try:
        session.rollback()
    except Exception:
        logging.getLogger(__name__).warning("Failed to roll back session", exc_info=True)


def get_db_session() -> Generator[Session, None, None]:
    with Session(engine_transactional, expire_on_commit=False) as session:
        yield session


async def get_db_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSession(async_engine, expire_on_commit=False) as session:
        yield session


get_db_async_session_context = contextlib.asynccontextmanager(get_db_async_session)
