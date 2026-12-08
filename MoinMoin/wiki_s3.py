"""An opt-in S3 store for ordinary headless page revisions."""

from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Any, TypeGuard
from uuid import uuid4

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from MoinMoin.wiki import (
    Revision, RevisionConflict, SaveRejected, UpdatePolicy,
    WriteDenied, WriteFailed, WriteIndeterminate,
)


@dataclass(frozen=True)
class _Pointer:
    number: int
    attempt_id: str


@dataclass(frozen=True)
class _Head:
    pointer: _Pointer
    etag: str


def _valid_attempt(attempt_id: object) -> TypeGuard[str]:
    return isinstance(attempt_id, str) and re.fullmatch(r"[0-9a-f]{32}", attempt_id) is not None


class S3Store:
    """Store immutable revisions behind one conditional-write head per page."""

    def __init__(
        self, bucket: str, *, prefix: str = "", client: Any = None, may_update: UpdatePolicy | None = None,
    ):
        if not isinstance(bucket, str) or not bucket:
            raise ValueError("expected an existing S3 bucket name")
        self._bucket = bucket
        self._prefix = prefix.strip("/")
        self._client = boto3.client("s3") if client is None else client
        self._may_update = may_update

    def _page_key(self, page_name: str) -> str:
        namespace = f"{self._prefix}/" if self._prefix else ""
        digest = sha256(page_name.encode("utf-8")).hexdigest()
        return f"{namespace}moin-revisions-v1/{digest}"

    def _get(self, key: str) -> tuple[dict[str, Any], str] | None:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            with closing(response["Body"]) as body:
                fields = json.load(body)
            if not isinstance(fields, dict) or not response.get("ETag"):
                raise ValueError("expected an object and ETag")
            return fields, response["ETag"]
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "NotFound", "404"}:
                return None
            raise OSError(f"could not read S3 key {key!r}") from error
        except (BotoCoreError, KeyError, TypeError, ValueError) as error:
            raise OSError(f"could not read S3 key {key!r}") from error

    def _put(self, key: str, fields: dict[str, Any], **condition: str) -> None:
        self._client.put_object(
            Bucket=self._bucket, Key=key, ContentType="application/json",
            Body=json.dumps(fields, ensure_ascii=False).encode("utf-8"), **condition,
        )

    def _head(self, key: str) -> _Head | None:
        found = self._get(f"{key}/head")
        if found is None:
            return None
        fields, etag = found
        number, attempt = fields.get("number"), fields.get("attempt")
        if type(number) is not int or number < 1 or not _valid_attempt(attempt):
            raise OSError(f"invalid S3 revision head for {key!r}")
        return _Head(_Pointer(number, attempt), etag)

    def _history(self, key: str, pointer: _Pointer) -> Iterator[tuple[_Pointer, Revision]]:
        while True:
            found = self._get(f"{key}/revisions/{pointer.attempt_id}")
            if found is None:
                raise OSError(f"S3 head references a missing revision for {key!r}")
            fields, _ = found
            text, previous = fields.get("text"), fields.get("previous")
            valid_parent = previous is None if pointer.number == 1 else _valid_attempt(previous)
            if (type(fields.get("number")) is not int or fields["number"] != pointer.number
                    or not isinstance(text, str) or not valid_parent):
                raise OSError(f"invalid S3 revision for {key!r}")
            yield pointer, Revision(pointer.number, text)
            if previous is None:
                return
            pointer = _Pointer(pointer.number - 1, previous)

    def read_revision(self, page_name: str, number: int | None) -> Revision | None:
        key = self._page_key(page_name)
        head = self._head(key)
        if head is None:
            return None
        target = head.pointer.number if number is None else number
        if not 1 <= target <= head.pointer.number:
            return None
        return next(revision for pointer, revision in self._history(key, head.pointer) if pointer.number == target)

    def committed_attempt(self, page_name: str, attempt_id: str) -> Revision | None:
        """Look for an indeterminate attempt in the currently visible history."""
        key = self._page_key(page_name)
        head = self._head(key)
        if head is None:
            return None
        return next((revision for pointer, revision in self._history(key, head.pointer)
                     if pointer.attempt_id == attempt_id), None)

    def create_page(self, page_name: str, text: str) -> Revision:
        """Seed a new page as the trusted store owner, without overwriting it."""
        if not isinstance(page_name, str) or not page_name:
            raise ValueError("expected a nonempty wiki page name")
        if not isinstance(text, str) or not text:
            raise ValueError("expected nonempty Unicode text")
        key = self._page_key(page_name)
        try:
            if self._head(key) is not None:
                raise SaveRejected("page already exists")
        except OSError as error:
            raise WriteFailed(str(error)) from error
        return self._publish(key, None, Revision(1, text), "")

    def commit_revision(
        self, page_name: str, text: str, expected_revision: int, *, actor: object, comment: str,
    ) -> Revision:
        if self._may_update is None:
            raise WriteDenied("this wiki has no configured updater")
        key = self._page_key(page_name)
        try:
            head = self._head(key)
            current = None if head is None else next(self._history(key, head.pointer))[1]
        except OSError as error:
            raise WriteFailed(str(error)) from error
        if not self._may_update(actor, page_name, current, text):
            raise WriteDenied(page_name)
        if head is None or current is None:
            raise SaveRejected("expected an existing S3 page")
        if current.number != expected_revision:
            raise RevisionConflict(expected_revision, current.number)
        if not text or text == current.text:
            raise SaveRejected("expected changed, nonempty content")
        return self._publish(key, head, Revision(current.number + 1, text), comment)

    def _publish(self, key: str, base: _Head | None, revision: Revision, comment: str) -> Revision:
        attempt_id = uuid4().hex
        try:
            self._put(
                f"{key}/revisions/{attempt_id}",
                {"number": revision.number, "text": revision.text, "comment": comment,
                 "previous": base.pointer.attempt_id if base is not None else None},
                IfNoneMatch="*",
            )
        except (BotoCoreError, ClientError) as error:
            raise WriteFailed("could not store S3 revision candidate") from error

        # Retry only this exact candidate and never rebase to a newer head.
        condition = {"IfNoneMatch": "*"} if base is None else {"IfMatch": base.etag}
        fields = {"number": revision.number, "attempt": attempt_id}
        for retry in range(2):
            try:
                self._put(f"{key}/head", fields, **condition)
                return revision
            except (BotoCoreError, ClientError) as error:
                if isinstance(error, ClientError):
                    info = error.response.get("ResponseMetadata", {})
                    status = info.get("HTTPStatusCode", 500)
                    if retry == 0 and not info.get("RetryAttempts") and (
                        400 <= status < 500 and status not in {408, 409, 412, 429}
                    ):
                        raise WriteFailed("S3 rejected the revision head write") from error
                try:
                    head = self._head(key)
                    if head is not None and self._contains_attempt(key, head, revision.number, attempt_id):
                        return revision
                except OSError as reconcile_error:
                    raise WriteIndeterminate(attempt_id) from reconcile_error
                if head is not None and head.pointer.number >= revision.number:
                    if base is None:
                        raise SaveRejected("page already exists") from error
                    raise RevisionConflict(base.pointer.number, head.pointer.number) from error
                if retry or head != base:
                    raise WriteIndeterminate(attempt_id) from error
        raise AssertionError("unreachable publication state")

    def _contains_attempt(self, key: str, head: _Head, number: int, attempt_id: str) -> bool:
        if head.pointer.number < number:
            return False
        if head.pointer.number - number > 64:
            raise OSError("too many successor revisions to reconcile the S3 head write")
        for pointer, _ in self._history(key, head.pointer):
            if pointer.number == number:
                return pointer.attempt_id == attempt_id
        raise OSError("S3 history ended before the attempted revision")
