"""Select and assemble a headless wiki at application startup."""

from dataclasses import dataclass
from os import PathLike

from MoinMoin.wiki import ReadPolicy, UpdatePolicy, Wiki


@dataclass(frozen=True)
class FilesystemStorage:
    """An initialized Moin configuration consumed by the legacy adapter."""

    config: object


@dataclass(frozen=True)
class SQLiteStorage:
    path: str | PathLike[str]
    may_read: ReadPolicy
    may_update: UpdatePolicy | None = None


def build_wiki(storage: FilesystemStorage | SQLiteStorage) -> Wiki:
    """Open the selected store without creating or migrating wiki data."""
    if isinstance(storage, FilesystemStorage):
        return Wiki.from_filesystem(storage.config)
    if isinstance(storage, SQLiteStorage):
        from MoinMoin.wiki_sqlite import SQLiteStore

        store = SQLiteStore(storage.path, may_update=storage.may_update)
        return Wiki.from_store(store, may_read=storage.may_read)
    raise TypeError("expected FilesystemStorage or SQLiteStorage settings")
