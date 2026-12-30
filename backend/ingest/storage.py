"""PDF storage boundary (Phase 11-2b, decision 053).

Code that saves, copies or deletes PDFs calls only this module. So whether PDFs live on local disk or in S3,
callers do not change. The key is the document row's `file` value as is: a path relative to the data folder
('uploads/lrcx/lrcx-10k-fy2025.pdf'). Storage can be swapped without touching the DB.

Readers all go through registry.pdf_path(doc) -> local_path(key). PyMuPDF and LlamaParse need a 'file'
to open, so the S3 implementation (11-4) gives the path of a copy downloaded to a local cache. Highlights open the PDF for every answer,
so downloading each time would be slow: a cached copy is used as is.

DB files (SQLite, Milvus Lite) never come here: they rewrite and lock parts of the file, so they cannot live in S3 (EBS).

    PDF_STORAGE=local   (default) stored as is under data/
    PDF_STORAGE=s3      added in 11-4
"""

import os
import shutil
from pathlib import Path

from paths import DATA


class LocalStorage:
    """Keep files in the data folder as is. For local development, and when only the server disk (EBS) is used."""

    def __init__(self, root: Path = DATA):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = self.root / key
        # Keys must not point outside the data folder ('../../.env'): keys are built from user input
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError(f"key outside the data folder: {key!r}")
        return path

    def put(self, key: str, src: Path) -> None:
        """Move the temp file into place (a move, not a copy: no temp file is left)."""
        dst = self._path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, dst)

    def copy(self, src_key: str, dst_key: str) -> None:
        dst = self._path(dst_key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._path(src_key), dst)

    def delete(self, key: str) -> None:
        """Pass silently if missing (deleting twice gives the same result: idempotent)."""
        path = self._path(key)
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            # Windows cannot delete open files. A leftover PDF is harmless: do not fail the whole delete
            print(f"[storage] could not delete {path}: {e}")

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def url(self, key: str) -> str | None:
        """An address the browser downloads from directly. None locally: the server sends the file."""
        return None


def from_env() -> LocalStorage:
    kind = os.environ.get("PDF_STORAGE", "local")
    if kind == "local":
        return LocalStorage()
    raise ValueError(f"unknown PDF_STORAGE '{kind}' (supported: local)")


# One storage for the whole server. Tests swap in a LocalStorage on a temp folder with monkeypatch
BACKEND = from_env()


def put(key: str, src: Path) -> None:
    BACKEND.put(key, src)


def copy(src_key: str, dst_key: str) -> None:
    BACKEND.copy(src_key, dst_key)


def delete(key: str) -> None:
    BACKEND.delete(key)


def exists(key: str) -> bool:
    return BACKEND.exists(key)


def local_path(key: str) -> Path:
    return BACKEND.local_path(key)


def url(key: str) -> str | None:
    return BACKEND.url(key)