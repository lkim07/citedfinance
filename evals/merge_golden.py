"""Merge candidate questions into the golden set.

Usage: uv run --project backend python evals/merge_golden.py evals/golden_candidates.jsonl

- Questions with an id that already exists are replaced by the candidate version.
- Duplicate ids inside golden.jsonl are collapsed (the last occurrence wins).
- Output is sorted by question number, one JSON object per line, ending with a newline.
"""

import json
import re
import sys
from pathlib import Path

GOLDEN = Path("evals/golden.jsonl")


def read_rows(path: Path) -> list[dict]:
    """Read jsonl. Even if several objects are stuck on one line (missing newline), pull them out one at a time."""
    decoder = json.JSONDecoder()
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        while line:
            obj, end = decoder.raw_decode(line)  # reads one JSON from the front and reports where it ended
            rows.append(obj)
            line = line[end:].strip()
    return rows


def qnum(row: dict) -> int:
    """'q07' -> 7. For sorting."""
    return int(re.sub(r"\D", "", row["id"]) or 0)


def main(candidates_path: str) -> None:
    merged = {}
    for row in read_rows(GOLDEN) + read_rows(Path(candidates_path)):
        merged[row["id"]] = row  # same id: the later one wins

    rows = sorted(merged.values(), key=qnum)
    with open(GOLDEN, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{GOLDEN}: {len(rows)} questions ({rows[0]['id']} .. {rows[-1]['id']})")


if __name__ == "__main__":
    main(sys.argv[1])