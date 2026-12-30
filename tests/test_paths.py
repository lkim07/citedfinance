"""Data paths live in one place, paths.py (Phase 11-2, decision 052).

When paths to the same file are written separately in two modules, changing one splits the writer from the reader.
No error appears; you get "no evidence" or an empty dashboard. So check (1) that one environment variable moves everything together,
and (2) that no "data/..." path has crept back into the code.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


def test_one_env_var_moves_every_module(tmp_path):
    # A new process: modules decide paths at import time. This test process may have imported them already
    code = """
import json, sys
sys.path[:0] = [r"{b}/ingest", r"{b}/numbers"]
import paths, store, registry, extract, bridge
print(json.dumps({{
    "app_db": str(store.DB_PATH), "registry_data": str(registry.DATA),
    "numbers_extract": str(extract.DB_PATH), "numbers_bridge": str(bridge.DB_PATH),
    "label_map": str(extract.LABEL_MAP_PATH), "milvus": paths.MILVUS_URI,
}}))
""".format(b=BACKEND.as_posix())
    env = {**os.environ, "DATA_DIR": str(tmp_path / "vol")}
    for key in ("APP_DB", "NUMBERS_DB", "MILVUS_URI"):
        env.pop(key, None)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    got = json.loads(out.stdout.strip().splitlines()[-1])
    vol = tmp_path / "vol"
    assert Path(got["app_db"]) == vol / "app.db"
    assert Path(got["registry_data"]) == vol
    assert Path(got["numbers_extract"]) == Path(got["numbers_bridge"]) == vol / "numbers.db"  # writer = reader
    assert Path(got["label_map"]) == vol / "label_map.json"
    assert Path(got["milvus"]) == vol / "milvus.db"


DATA_LITERAL = re.compile(r"""["']data/|Path\(\s*["']data["']\s*\)""")
ALLOWED = {BACKEND / "ingest" / "paths.py"}


def test_no_data_paths_outside_paths_py():
    offenders = []
    for path in BACKEND.rglob("*.py"):
        if ".venv" in path.parts or "scripts" in path.parts or path in ALLOWED:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if DATA_LITERAL.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert not offenders, "write data paths in backend/ingest/paths.py:\n" + "\n".join(offenders)