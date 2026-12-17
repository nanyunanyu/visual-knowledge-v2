"""S3 / MinIO / OSS compatible blob storage backend."""
from __future__ import annotations

import os
from functools import cached_property

from .local import bucket_key


class S3BlobStorage:
    backend_name = "s3"

    def __init__(
        self,
        *,
        bucket: str | None = None,
        endpoint_url: str | None = None,
        region: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        prefix: str | None = None,
    ):
        self.bucket = (bucket if bucket is not None else os.getenv("S3_BUCKET", "")).strip()
        self.endpoint_url = (endpoint_url if endpoint_url is not None else os.getenv("S3_ENDPOINT_URL", "")).strip() or None
        self.region = (region if region is not None else os.getenv("S3_REGION", "us-east-1")).strip()
        self.access_key = (access_key if access_key is not None else os.getenv("S3_ACCESS_KEY", "")).strip() or None
        self.secret_key = (secret_key if secret_key is not None else os.getenv("S3_SECRET_KEY", "")).strip() or None
        self.prefix = (prefix if prefix is not None else os.getenv("S3_PREFIX", "vk-assets")).strip("/")
        if not self.bucket:
            raise RuntimeError("S3_BUCKET is required when STORAGE_BACKEND=s3")

    @cached_property
    def client(self):
        import boto3

        return boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            region_name=self.region,
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
        )

    def _object_key(self, storage_key: str) -> str:
        clean = storage_key.lstrip("/")
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def put_bytes(self, sha256: str, ext: str, data: bytes) -> str:
        key = bucket_key(sha256, ext)
        self.write_bytes(key, data)
        return key

    def write_bytes(self, storage_key: str, data: bytes) -> None:
        ext = storage_key.rsplit(".", 1)[-1]
        content_type = {"png": "image/png", "svg": "application/octet-stream"}.get(ext, "image/jpeg")
        self.client.put_object(Bucket=self.bucket, Key=self._object_key(storage_key), Body=data, ContentType=content_type)

    def read_bytes(self, storage_key: str) -> bytes:
        resp = self.client.get_object(Bucket=self.bucket, Key=self._object_key(storage_key))
        return resp["Body"].read()

    def exists(self, storage_key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._object_key(storage_key))
            return True
        except Exception:
            return False

    def delete(self, storage_key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self._object_key(storage_key))
