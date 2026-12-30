"""Data paths are written in this one place only (Phase 11-2, decision 052).

"data/numbers.db" used to be written separately in bridge.py and extract.py, and "data/milvus.db" in index.py and answer.py.
Change one and the writer and reader look at different files, giving "no evidence" or an empty dashboard
without any error. Every path can be changed with an environment variable; defaults are as before (local development runs unchanged).

    DATA_DIR    data folder (default data). Where the volume mounts in Docker
    APP_DB      registry, answer history (default DATA_DIR/app.db)
    NUMBERS_DB  financial statement numbers (default DATA_DIR/numbers.db)
    MILVUS_URI  a file path means Milvus Lite; starting with http(s):// means a Milvus server or Zilliz Cloud
"""

import os
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "data"))
APP_DB = Path(os.environ.get("APP_DB") or DATA / "app.db")
NUMBERS_DB = Path(os.environ.get("NUMBERS_DB") or DATA / "numbers.db")
MILVUS_URI = os.environ.get("MILVUS_URI") or (DATA / "milvus.db").as_posix()
SOURCES = DATA / "sources.json"  # committed seed data (built-in documents)
LABEL_MAP = DATA / "label_map.json"  # label mappings learned by the LLM (runtime data)