"""Content-addressed files on a volume that the API and every worker share."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import os
import re
import tempfile
from pathlib import Path

from omniscrape.config import get_settings

_KEY = re.compile(r"^[a-z0-9_]+(/[A-Za-z0-9_.\-]+)+$")


class BlobStore:
    def __init__(self, root: Path | None = None):
        self.root = (root or get_settings().storage_dir).resolve()

    def path_for(self, key: str) -> Path:
        if not _KEY.match(key) or ".." in key:
            raise ValueError("Invalid storage key")
        return self.root / key

    async def put(self, data: bytes, suffix: str = "") -> str:
        """Store bytes once, however often the same content turns up. Returns the key."""
        return await asyncio.to_thread(self._put, data, suffix)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._get, key)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self.path_for(key).unlink, missing_ok=True)

    def _put(self, data: bytes, suffix: str) -> str:
        digest = hashlib.blake2b(data, digest_size=20).hexdigest()
        key = f"pages/{digest[:2]}/{digest}{suffix}.gz"
        path = self.path_for(key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            # Write aside and rename, so readers never see half a file.
            handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
            try:
                with os.fdopen(handle, "wb") as raw:
                    raw.write(gzip.compress(data, compresslevel=5, mtime=0))
                os.replace(temporary, path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        return key

    def _get(self, key: str) -> bytes:
        data = self.path_for(key).read_bytes()
        return gzip.decompress(data) if key.endswith(".gz") else data
