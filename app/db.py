"""Database engine and sessions. SQLite by default; PostgreSQL via DATABASE_URL."""
from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True)


class Database:
    def __init__(self, url: str):
        self.engine = make_engine(url)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        from . import models  # noqa: F401  (registers the tables)

        Base.metadata.create_all(self.engine)
        # create_all adds tables, not columns: a database from before a column existed gets it here.
        added = {"share_links": {"scope": "VARCHAR(10) NOT NULL DEFAULT 'full'"}}
        existing = inspect(self.engine)
        with self.engine.begin() as connection:
            for table, columns in added.items():
                present = {column["name"] for column in existing.get_columns(table)}
                for name, definition in columns.items():
                    if name not in present:
                        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))

    def session(self) -> Iterator[Session]:
        with self.sessions() as session:
            yield session
