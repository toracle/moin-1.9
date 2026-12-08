"""Opt-in SQLite storage for ordinary headless wiki page revisions."""

from contextlib import closing
from functools import partial
from os import PathLike
from pathlib import Path
import sqlite3

from MoinMoin.wiki import Revision, RevisionConflict, SaveRejected, UpdatePolicy, Wiki, WriteDenied, WriteFailed


_MAX_REVISION = 2**63 - 1


class SQLiteStore:
    """Store one wiki's page history in a SQLite database file."""

    def __init__(self, path: str | PathLike[str], *, may_update: UpdatePolicy | None = None):
        self._path = Path(path).resolve()
        self._may_update = may_update

    def _connect(self):
        return sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True)

    def initialize(self):
        """Create this store's schema if it is absent."""
        with closing(sqlite3.connect(self._path)) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS wiki_revision (
                    page_name TEXT NOT NULL,
                    number INTEGER NOT NULL CHECK (number > 0),
                    source TEXT NOT NULL,
                    comment TEXT NOT NULL,
                    PRIMARY KEY (page_name, number)
                ) WITHOUT ROWID
            """)

    def create_page(self, page_name, text):
        """Seed a page as the trusted store owner before using the Wiki API."""
        if not isinstance(page_name, str) or not page_name:
            raise ValueError("expected a nonempty wiki page name")
        if not isinstance(text, str) or not text:
            raise ValueError("expected nonempty Unicode text")
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    "INSERT INTO wiki_revision VALUES (?, 1, ?, '')", (page_name, text))
        except sqlite3.IntegrityError as exc:
            raise SaveRejected("page already exists") from exc
        except sqlite3.Error as exc:
            raise WriteFailed(str(exc)) from exc
        return Revision(1, text)

    def as_wiki(self, *, may_read, may_update=None):
        """Embed this store with explicit read and optional update policies.

        may_read receives (actor, page_name). may_update receives
        (actor, page_name, current_revision, proposed_text) inside the write
        transaction. current_revision is None if the page is absent.
        """
        updater = None if may_update is None else partial(self._update, may_update)
        return Wiki(self, may_read=may_read, update=updater)

    def commit_revision(
        self, page_name: str, text: str, expected_revision: int, *, actor: object, comment: str,
    ) -> Revision:
        """Authorize and commit a revision under the configured SQLite transaction."""
        if self._may_update is None:
            raise WriteDenied("this wiki has no configured updater")
        return self._update(self._may_update, page_name, text, expected_revision,
                            actor=actor, comment=comment)

    def read_revision(self, page_name, number):
        if number is not None and number > _MAX_REVISION:
            return None
        with closing(self._connect()) as connection:
            if number is None:
                return self._current(connection, page_name)
            row = connection.execute(
                "SELECT number, source FROM wiki_revision WHERE page_name = ? AND number = ?",
                (page_name, number),
            ).fetchone()
        return Revision(*row) if row is not None else None

    @staticmethod
    def _current(connection, page_name):
        row = connection.execute(
            "SELECT number, source FROM wiki_revision WHERE page_name = ?"
            " ORDER BY number DESC LIMIT 1",
            (page_name,),
        ).fetchone()
        return Revision(*row) if row is not None else None

    def _update(self, may_update, page_name, text, expected_revision, *, actor, comment):
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                current = self._current(connection, page_name)
                if not may_update(actor, page_name, current, text):
                    raise WriteDenied(page_name)
                if current is None:
                    raise SaveRejected("expected an existing SQLite page")
                if current.number != expected_revision:
                    raise RevisionConflict(expected_revision, current.number)
                if not text or text == current.text:
                    raise SaveRejected("expected changed, nonempty content")
                if current.number == _MAX_REVISION:
                    raise WriteFailed("revision number limit reached")
                updated = Revision(current.number + 1, text)
                connection.execute(
                    "INSERT INTO wiki_revision VALUES (?, ?, ?, ?)",
                    (page_name, updated.number, updated.text, comment),
                )
        except sqlite3.Error as exc:
            raise WriteFailed(str(exc)) from exc
        return updated
