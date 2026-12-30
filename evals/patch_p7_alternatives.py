"""One-off script: add income statement locations as alternatives to the numeric evidence of q01 and q42.

The same numbers are in both the MD&A tables (p30, p34, p36) and the income statement (FY2025 p47, FY2024 p52) (decision 013).
Skips alternatives already present. After running, check with validate.py --check-quotes and delete this file.
"""
import json
from pathlib import Path

GOLDEN = Path("evals/golden.jsonl")
IS = "Consolidated Statements of Operations"

# (question id, original quote) -> alternative to add
PATCHES = {
    ("q01", "Net income $ 6,998 $ 7,177 $ (179)"):
        {"doc": "amat-10k-fy2025", "page": 47, "section": IS, "quote": "Net income $ 6,998 $ 7,177"},
    ("q42", "Net income $ 7,177 $ 6,856 $ 321"):
        {"doc": "amat-10k-fy2024", "page": 52, "section": IS, "quote": "Net income $ 7,177 $ 6,856"},
    ("q42", "Interest and other income (expense), net $ 532 $ 300 $ 232"):
        {"doc": "amat-10k-fy2024", "page": 52, "section": IS, "quote": "Interest and other income (expense), net 532 300"},
    ("q42", "Provision for income taxes $ 975 $ 860 $ 115"):
        {"doc": "amat-10k-fy2024", "page": 52, "section": IS, "quote": "Provision for income taxes 975 860"},
}

rows = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
added = 0
for row in rows:
    for ev in row["evidence"]:
        alt = PATCHES.get((row["id"], ev["quote"]))
        if alt and alt not in ev.get("alternatives", []):
            ev.setdefault("alternatives", []).append(alt)
            added += 1
GOLDEN.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
print(f"added {added} alternatives (expected {len(PATCHES)})")