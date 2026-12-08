"""Opt-in S3 adapter for private wiki attachments."""

from contextlib import closing
from hashlib import sha256
from typing import Any

import boto3
from botocore.exceptions import ClientError

from MoinMoin.wiki_attachments import AttachmentTooLarge, valid_attachment_name


class S3AttachmentStore:
    """Address attachments by logical page and filename within a dedicated namespace."""

    def __init__(self, bucket: str, *, prefix: str = "", client: Any = None):
        if not bucket:
            raise ValueError("expected an existing S3 bucket name")
        root = prefix.strip("/")
        self._namespace = f"{root}/moin-attachments-v1" if root else "moin-attachments-v1"
        self._bucket = bucket
        self._client = boto3.client("s3") if client is None else client

    def object_key(self, page: str, name: str) -> str:
        """Compute the key for trusted provisioning code."""
        if not page or not valid_attachment_name(name):
            raise ValueError("expected an attachment page and filename")
        page_id = sha256(page.encode("utf-8")).hexdigest()
        file_id = sha256(name.encode("utf-8")).hexdigest()
        return f"{self._namespace}/{page_id}/{file_id}"

    def read(self, page: str, name: str, max_bytes: int) -> bytes | None:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=self.object_key(page, name))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "NotFound", "404"}:
                return None
            raise
        with closing(response["Body"]) as stream:
            if response["ContentLength"] > max_bytes:
                raise AttachmentTooLarge()
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise AttachmentTooLarge()
        return data
