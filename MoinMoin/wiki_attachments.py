"""Policy-checked attachment reads with a bounded binary response."""

from os import PathLike
from pathlib import Path
import re
from stat import S_ISREG
from typing import Protocol

from MoinMoin.wiki import Wiki


MAX_ATTACHMENT_BYTES = 1024 * 1024
_UNSAFE_FILENAME = re.compile(r"[\\/:\x00-\x1f\x7f]")


class AttachmentNotFound(LookupError):
    """The named attachment is absent."""


class AttachmentTooLarge(ValueError):
    """The attachment exceeds the configured read bound."""


def valid_attachment_name(name: str) -> bool:
    """Accept one filename component shared by the file and object adapters."""
    return bool(name and name not in {".", ".."} and not _UNSAFE_FILENAME.search(name))


class AttachmentStore(Protocol):
    """Read one attachment, returning None on absence or raising on an exceeded bound."""

    def read(self, page: str, name: str, max_bytes: int) -> bytes | None: ...


class AttachmentReader:
    """Apply the wiki's current page policy before reading an attachment."""

    def __init__(self, wiki: Wiki, store: AttachmentStore):
        self._wiki = wiki
        self._store = store

    def read(self, page: str, name: str, *, actor: object) -> bytes:
        self._wiki.read_revision(page, actor=actor)
        if not valid_attachment_name(name):
            raise AttachmentNotFound()
        data = self._store.read(page, name, MAX_ATTACHMENT_BYTES)
        if data is None:
            raise AttachmentNotFound()
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise AttachmentTooLarge()
        return data


class FilesystemAttachmentStore:
    """Read attachments from a trusted legacy data/pages directory."""

    def __init__(self, pages_path: str | PathLike[str]):
        self._root = Path(pages_path).resolve(strict=True)
        if not self._root.is_dir():
            raise ValueError("expected a data/pages directory")

    def read(self, page: str, name: str, max_bytes: int) -> bytes | None:
        if not valid_attachment_name(name):
            return None
        from MoinMoin.wikiutil import quoteWikinameFS

        path = self._root / quoteWikinameFS(page) / "attachments" / name
        try:
            if path.resolve(strict=True) != path:
                return None
            stat = path.stat()
            if not S_ISREG(stat.st_mode):
                return None
            if stat.st_size > max_bytes:
                raise AttachmentTooLarge()
            with path.open("rb") as stream:
                data = stream.read(max_bytes + 1)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if len(data) > max_bytes:
            raise AttachmentTooLarge()
        return data
