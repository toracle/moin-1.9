"""Read and edit wiki revisions without an HTTP request or presentation layer."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, Self


class ReadDenied(PermissionError):
    """The actor may not read the page."""


class RevisionNotFound(LookupError):
    """The requested page revision is absent from the selected layer."""


class WriteDenied(PermissionError):
    """The actor may not make the proposed edit."""


class RevisionConflict(Exception):
    """The current revision no longer matches the expected revision."""

    def __init__(self, expected_revision, actual_revision):
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(f"expected revision {expected_revision}, found {actual_revision}")


class SaveRejected(ValueError):
    """The edit was vetoed or falls outside ordinary revision updates."""


class WriteFailed(OSError):
    """The store reported an operational failure while saving."""


class WriteIndeterminate(WriteFailed):
    """The store could not establish whether a write attempt committed."""

    def __init__(self, attempt_id: str):
        self.attempt_id = attempt_id
        super().__init__(f"could not establish the result of write attempt {attempt_id}")


@dataclass(frozen=True)
class Revision:
    """A page's revision number and Unicode wiki source."""

    number: int
    text: str


ReadPolicy = Callable[[object, str], bool]
UpdatePolicy = Callable[[object, str, Revision | None, str], bool]


class RevisionStore(Protocol):
    """Storage operations for the ordinary revision profile.

    Store implementations authorize edits and check the base revision against
    the same state used to commit. A rejected edit must not publish a revision.
    """

    def read_revision(self, page_name: str, number: int | None) -> Revision | None:
        """Return current or historical source, or None when absent."""
        ...

    def commit_revision(
        self, page_name: str, text: str, expected_revision: int, *, actor: object, comment: str,
    ) -> Revision:
        """Publish one revision after authorization and a successful base comparison."""
        ...


@dataclass(frozen=True)
class AuthenticatedActor:
    """An identity asserted by trusted embedding code for the configured wiki.

    Pass the account ID and actual authentication method after authenticating
    the user. Treat neither field as input that a remote caller can choose.
    Use None for anonymous access.
    """

    account_id: str
    auth_method: str


class Wiki:
    """A wiki with an injected revision store and read policy.

    The store's read_revision(name, number) returns a Revision or None.
    The policy receives (actor, page_name) and protects all revisions of the
    page, including requests for explicitly numbered historical revisions.
    """

    def __init__(self, store, *, may_read, update=None):
        self._store = store
        self._may_read = may_read
        self._update = update

    @classmethod
    def from_store(cls, store: RevisionStore, *, may_read: ReadPolicy) -> Self:
        """Compose a wiki from an adapter with conditional revision commits."""
        return cls(store, may_read=may_read, update=store.commit_revision)

    @classmethod
    def from_filesystem(cls, cfg):
        """Open a configured Moin wiki using its legacy storage and policy."""
        from MoinMoin.wiki_filesystem import FilesystemStore

        store = FilesystemStore(cfg)
        return cls.from_store(store, may_read=store.may_read)

    def read_revision(self, page_name, number=None, *, actor):
        """Return a permitted revision, with None selecting the current one."""
        if not isinstance(page_name, str) or not page_name:
            raise ValueError("expected a nonempty wiki page name")
        if number is not None and (type(number) is not int or number < 1):
            raise ValueError("expected a positive revision number or None")
        return self._read_revision(page_name, number, actor=actor)

    def _read_revision(self, page_name, number, *, actor, reader=None):
        if not self._may_read(actor, page_name):
            raise ReadDenied(page_name)
        if reader is None:
            reader = self._store.read_revision
        revision = reader(page_name, number)
        if revision is None:
            raise RevisionNotFound(page_name, number)
        return revision

    def render_revision(self, page_name, number=None, *, actor, renderer):
        """Pass an authorized revision to renderer(page_name, revision, actor=actor)."""
        revision = self.read_revision(page_name, number, actor=actor)
        return renderer(page_name, revision, actor=actor)

    def update_revision(self, page_name, text, *, expected_revision, actor, comment=''):
        """Replace an existing revision and return the newly stored revision.

        The configured updater authorizes the edit and checks expected_revision
        in the same operation that commits the new revision.
        """
        if not isinstance(page_name, str) or not page_name:
            raise ValueError("expected a nonempty wiki page name")
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("expected a positive base revision number")
        if not isinstance(text, str) or not isinstance(comment, str):
            raise TypeError("expected Unicode text and comment")
        if self._update is None:
            raise WriteDenied("this wiki has no configured updater")
        return self._update(page_name, text, expected_revision, actor=actor, comment=comment)
