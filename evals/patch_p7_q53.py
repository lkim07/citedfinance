"""One-off script: align the Summary Compensation Table alternative quotes of q53 and q57 with the chunk text.

The first version, "29,649,352 27,799,212", is contiguous in the PDF text (column order),
but LlamaParse chunks split it into the 2025 row and the 2024 row, so the eval would never find it.
An 8-digit amount points to a single fact in the document, so only the numbers are used as the quote.
After running, check with validate.py --check-quotes --check-chunks and delete this file.
"""
import json
from pathlib import Path

GOLDEN = Path("evals/golden.jsonl")
P = "amat-def14a-2026"
SCT = "Executive Compensation > Summary Compensation Table"

rows = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
by_id = {r["id"]: r for r in rows}

q53 = by_id["q53"]["evidence"]
q53[0]["alternatives"] = [{"doc": P, "page": 71, "section": SCT, "quote": "29,649,352"}]
q53[1]["alternatives"] = [{"doc": P, "page": 71, "section": SCT, "quote": "27,799,212"}]

q57 = by_id["q57"]["evidence"][0]
if not any(a["quote"] == "29,649,352" for a in q57.get("alternatives", [])):
    q57.setdefault("alternatives", []).append({"doc": P, "page": 71, "section": SCT, "quote": "29,649,352"})

GOLDEN.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
print("patched q53, q57")