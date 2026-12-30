"""Shared test setup.

1. Add paths so tests can import modules from backend/ingest and evals.
2. Tests never touch the real data folder (data/) (an accident found in Phase 11-3).
   test_api.py saved fake answers into the real app.db (that row caused the white screen on refresh),
   and test_quarterly.py overwrote the real data/uploads/vlo/vlo-10q-2026-09-30.pdf with a fake PDF.
   Remembering and passing a temp folder in every test fails the moment one test forgets. So when tests start
   (before any backend module), DATA_DIR is switched to a temp folder: paths.py builds every path from it.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Must happen before importing backend modules: paths.py decides paths at import time
_TEST_DATA = Path(tempfile.mkdtemp(prefix="fsa-test-data-"))
shutil.copy(ROOT / "data" / "sources.json", _TEST_DATA / "sources.json")  # copy only the committed seed data
os.environ["DATA_DIR"] = str(_TEST_DATA)
for key in ("APP_DB", "NUMBERS_DB", "MILVUS_URI", "PDF_STORAGE"):  # so values from .env do not leak in
    os.environ.pop(key, None)

sys.path[:0] = [str(ROOT / "backend" / "ingest"), str(ROOT / "backend" / "rag"), str(ROOT / "backend" / "numbers"),
                str(ROOT / "backend" / "api"), str(ROOT / "evals")]


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_DATA, ignore_errors=True)