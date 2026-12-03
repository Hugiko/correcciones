"""Motor SQLAlchemy y sesiones. Pensado para MariaDB/MySQL (PyMySQL); SQLite para desarrollo y tests."""
from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from .config import settings

log = logging.getLogger("db")


def normalize_database_url(url: str) -> str:
    """Acepta mysql://, mariadb:// o mysql+pymysql:// y fuerza PyMySQL + utf8mb4."""
    for prefix in ("mysql://", "mariadb://", "mariadb+pymysql://"):
        if url.startswith(prefix):
            url = "mysql+pymysql://" + url[len(prefix):]
            break
    if url.startswith("mysql+pymysql://") and "charset=" not in url:
        url += ("&" if "?" in url else "?") + "charset=utf8mb4"
    return url


def build_engine(url: str) -> Engine:
    url = normalize_database_url(url)
    if url.startswith("sqlite"):
        path = make_url(url).database
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

        return eng
    # MariaDB/MySQL cierra conexiones inactivas (wait_timeout): reciclamos y comprobamos antes de usar.
    return create_engine(url, pool_pre_ping=True, pool_recycle=280, pool_size=5, max_overflow=5)


engine = build_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from . import models  # noqa: F401  (registra las tablas)

    models.Base.metadata.create_all(bind=engine)
    columns = {column["name"] for column in inspect(engine).get_columns("corr_submissions")}
    if "correction_score" not in columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE corr_submissions ADD COLUMN correction_score FLOAT NULL"))
    log.info("Tablas comprobadas/creadas en %s", engine.url.render_as_string(hide_password=True))
