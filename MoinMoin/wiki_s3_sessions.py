"""Opt-in S3 persistence for the browser application's opaque sessions."""

from contextlib import closing
import json
import re
from typing import Any

import boto3
from botocore.exceptions import ClientError

from MoinMoin.wiki import AuthenticatedActor
from MoinMoin.wiki_sessions import Session


_MAX_RECORD_BYTES = 4096
_MISSING_KEY = {"NoSuchKey", "NotFound", "404"}


class S3SessionStore:
    """Store private session records under a separate namespace from page revisions."""

    def __init__(self, bucket: str, *, prefix: str = "", client: Any = None):
        if not bucket:
            raise ValueError("expected an existing S3 bucket name")
        root = prefix.strip("/")
        self._namespace = f"{root}/moin-sessions-v1" if root else "moin-sessions-v1"
        self._bucket = bucket
        self._client = boto3.client("s3") if client is None else client

    def _key(self, digest: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("expected a SHA256 session digest")
        return f"{self._namespace}/{digest}"

    def create(self, digest: str, session: Session) -> None:
        payload = json.dumps({
            "account": session.actor.account_id,
            "auth_method": session.actor.auth_method,
            "expires_at": session.expires_at,
        }).encode("utf-8")
        if len(payload) > _MAX_RECORD_BYTES:
            raise ValueError("session record is too large")
        self._client.put_object(
            Bucket=self._bucket, Key=self._key(digest), Body=payload,
            ContentType="application/json", IfNoneMatch="*",
        )

    def get(self, digest: str) -> Session | None:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=self._key(digest))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in _MISSING_KEY:
                return None
            raise

        with closing(response["Body"]) as body:
            payload = body.read(_MAX_RECORD_BYTES + 1)
        if len(payload) > _MAX_RECORD_BYTES:
            raise ValueError("session record is too large")
        fields = json.loads(payload)
        if not isinstance(fields, dict):
            raise ValueError("invalid session record")
        account, method, expiry = fields.get("account"), fields.get("auth_method"), fields.get("expires_at")
        if not isinstance(account, str) or not isinstance(method, str) or type(expiry) is not int:
            raise ValueError("invalid session record")
        return Session(AuthenticatedActor(account, method), expiry)

    def delete(self, digest: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=self._key(digest))
