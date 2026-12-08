"""Persistence for opaque sessions used by the optional wiki HTTP application."""

from contextlib import closing
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
import sqlite3
from typing import Protocol

from MoinMoin.wiki import AuthenticatedActor


@dataclass(frozen=True)
class Session:
    actor: AuthenticatedActor
    expires_at: int


class SessionStore(Protocol):
    """Store sessions by digest, without receiving the browser's cookie value."""

    def create(self, digest: str, session: Session) -> None: ...
    def get(self, digest: str) -> Session | None: ...
    def delete(self, digest: str) -> None: ...


class SQLiteSessionStore:
    """Reopen a caller-selected database for each operation."""

    def __init__(self, path: str | PathLike[str]):
        self._path = Path(path).resolve()

    def initialize(self) -> None:
        with closing(sqlite3.connect(self._path)) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS wiki_session (
                    digest TEXT PRIMARY KEY,
                    account TEXT NOT NULL,
                    auth_method TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                ) WITHOUT ROWID
            """)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True)

    def create(self, digest: str, session: Session) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("INSERT INTO wiki_session VALUES (?, ?, ?, ?)", (
                digest, session.actor.account_id, session.actor.auth_method, session.expires_at,
            ))

    def get(self, digest: str) -> Session | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT account, auth_method, expires_at FROM wiki_session WHERE digest = ?", (digest,),
            ).fetchone()
        if row is None:
            return None
        account, auth_method, expires_at = row
        return Session(AuthenticatedActor(account, auth_method), expires_at)

    def delete(self, digest: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM wiki_session WHERE digest = ?", (digest,))
