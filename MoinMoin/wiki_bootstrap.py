"""Select and assemble a headless wiki at application startup."""

from dataclasses import dataclass
from os import PathLike
from typing import Any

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


@dataclass(frozen=True)
class S3Storage:
    bucket: str
    may_read: ReadPolicy
    may_update: UpdatePolicy | None = None
    prefix: str = ""
    client: Any = None


def build_wiki(storage: FilesystemStorage | SQLiteStorage | S3Storage) -> Wiki:
    """Open the selected store without creating or migrating wiki data."""
    if isinstance(storage, FilesystemStorage):
        return Wiki.from_filesystem(storage.config)
    if isinstance(storage, SQLiteStorage):
        from MoinMoin.wiki_sqlite import SQLiteStore

        store = SQLiteStore(storage.path, may_update=storage.may_update)
        return Wiki.from_store(store, may_read=storage.may_read)
    if isinstance(storage, S3Storage):
        try:
            from MoinMoin.wiki_s3 import S3Store
        except ModuleNotFoundError as error:
            if error.name in {"boto3", "botocore"}:
                raise ModuleNotFoundError("install moin[s3] to configure S3Storage") from error
            raise

        store = S3Store(storage.bucket, prefix=storage.prefix,
                        client=storage.client, may_update=storage.may_update)
        return Wiki.from_store(store, may_read=storage.may_read)
    raise TypeError("expected FilesystemStorage, SQLiteStorage, or S3Storage settings")
