"""Hash-bucketed local filesystem storage with V1 legacy path compatibility."""
from __future__ import annotations

import errno
import os
import tempfile
from pathlib import Path

from .. import config

_LINK_UNSUPPORTED = {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS}


def bucket_key(sha256: str, ext: str) -> str:
    clean_ext = ext.lower().lstrip(".")
    if clean_ext not in {"jpg", "jpeg", "png", "svg"}:
        clean_ext = "jpg"
    return f"buckets/{sha256[:2]}/{sha256[2:4]}/{sha256}.{clean_ext}"


class LocalBucketStorage:
    backend_name = "local"

    def __init__(self, root: Path | None = None, v1_root: Path | None = None):
        self.root = (root or config.image_dir()).resolve()
        self.v1_root = v1_root if v1_root is not None else config.v1_images_dir()

    def resolve_path(self, storage_key: str) -> Path:
        if storage_key.startswith("legacy/"):
            rel = storage_key.removeprefix("legacy/")
            name = Path(rel).name
            if name != rel:
                raise ValueError(f"Invalid legacy storage key: {storage_key}")
            if self.v1_root is not None:
                candidate = (self.v1_root / name).resolve()
                if candidate.is_file():
                    return candidate
            return (self.root / "legacy" / name).resolve()
        candidate = (self.root / storage_key).resolve()
        if not str(candidate).startswith(str(self.root) + os.sep):
            raise ValueError(f"Path traversal blocked: {storage_key}")
        return candidate

    def put_bytes(self, sha256: str, ext: str, data: bytes) -> str:
        key = bucket_key(sha256, ext)
        self._write_bytes(self.resolve_path(key), data, replace=False)
        return key

    def write_bytes(self, storage_key: str, data: bytes) -> None:
        self._write_bytes(self.resolve_path(storage_key), data, replace=True)

    def _write_bytes(self, target: Path, data: bytes, *, replace: bool) -> None:
        if not replace and target.is_file():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".blob-")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if replace:
                os.replace(tmp_path, target)
                return
            try:
                os.link(tmp_path, target)
            except FileExistsError:
                return
            except OSError as exc:
                if exc.errno not in _LINK_UNSUPPORTED:
                    raise
                os.replace(tmp_path, target)
        finally:
            tmp_path.unlink(missing_ok=True)

    def read_bytes(self, storage_key: str) -> bytes:
        path = self.resolve_path(storage_key)
        if not path.is_file():
            raise FileNotFoundError(storage_key)
        return path.read_bytes()

    def exists(self, storage_key: str) -> bool:
        try:
            return self.resolve_path(storage_key).is_file()
        except ValueError:
            return False

    def delete(self, storage_key: str) -> None:
        if storage_key.startswith("legacy/"):
            return
        try:
            path = self.resolve_path(storage_key)
            path.unlink(missing_ok=True)
        except ValueError:
            pass
