"""golden.jsonl validation script.

Usage:
    python evals/validate.py evals/golden.jsonl
    python evals/validate.py evals/golden.jsonl --check-quotes

Stage 1 (always): check that each line is JSON with the required fields and types.
Stage 2 (--check-quotes): check in the PDF that each evidence quote is really on that page of that document (doc).
                       Document file locations come from data/sources.json.
"""

import argparse
import json
import re
import sys
from pathlib import Path

# Only these four question types are allowed. They are the gold labels when evaluating the router.
DEFAULT_DOC = "amat-10k-fy2025"  # evidence without doc belongs to the FY2025 10-K

VALID_TYPES = {"why", "numeric", "compare", "unanswerable"}

# Field name -> expected Python type
REQUIRED_FIELDS = {
    "id": str,
    "type": str,
    "question": str,
    "answer": str,
    "evidence": list,
    "numbers": dict,
}


def validate_row(row: dict) -> list[str]:
    """Check one line (one question) and return the problems found as a list of strings."""
    errors = []

    # 1) Are the required fields present with the right types
    for field, expected_type in REQUIRED_FIELDS.items():
        if field not in row:
            errors.append(f"missing field '{field}'")
        elif not isinstance(row[field], expected_type):
            errors.append(f"'{field}' must be {expected_type.__name__}")

    # With a wrong type the checks below are meaningless, so stop here
    if errors:
        return errors

    # 2) Is the type value an allowed one
    if row["type"] not in VALID_TYPES:
        errors.append(f"type '{row['type']}' must be one of {sorted(VALID_TYPES)}")

    # 3) Unanswerable questions must have empty evidence; the rest need at least one piece
    if row["type"] == "unanswerable" and row["evidence"]:
        errors.append("unanswerable but has evidence")
    if row["type"] != "unanswerable" and not row["evidence"]:
        errors.append("evidence is empty")

    # 4) Does each evidence (and its alternatives) have page (a positive integer) and quote (a non-empty string)
    for i, ev in enumerate(row["evidence"]):
        alternatives = ev.get("alternatives", [])
        if not isinstance(alternatives, list):
            errors.append(f"evidence[{i}].alternatives must be a list")
            alternatives = []
        for label, option in [(f"evidence[{i}]", ev)] + [
            (f"evidence[{i}].alternatives[{j}]", alt) for j, alt in enumerate(alternatives)
        ]:
            page = option.get("page")
            if not isinstance(page, int) or page < 1:
                errors.append(f"{label}.page must be an integer of 1 or more")
            if "doc" in option and not isinstance(option["doc"], str):
                errors.append(f"{label}.doc must be a string (doc_id)")
            if not option.get("quote"):
                errors.append(f"{label}.quote is empty")

    # 5) Every value in numbers must be a number (bool is a subtype of int, so block it separately)
    for key, value in row["numbers"].items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"numbers['{key}'] is not a number")

    return errors


def normalize(text: str) -> str:
    """Collapse spaces and line breaks into one space. Needed because line breaks in PDF text fall anywhere."""
    return re.sub(r"\s+", " ", text).strip()


def check_quotes(rows: list[dict]) -> list[str]:
    """Open the PDF and check that each evidence quote is really on that page of that document.

    The document is the evidence's doc (FY2025 10-K if missing); file locations come from data/sources.json and data/app.db.
    """
    import pymupdf  # only needed with --check-quotes, so imported here

    sources = {d["doc_id"]: d for d in json.loads(Path("data/sources.json").read_text(encoding="utf-8-sig"))}
    app_db = Path("data/app.db")  # uploaded documents (Phase 9) exist only in the registry DB, not sources.json
    if app_db.exists():
        import sqlite3
        with sqlite3.connect(app_db) as conn:
            sources |= {doc_id: {"doc_id": doc_id, "file": file}
                        for doc_id, file in conn.execute("SELECT doc_id, file FROM documents")}
    pages_by_doc = {}  # extract page text once per document

    def pages_of(doc_id: str) -> list[str] | None:
        if doc_id not in pages_by_doc:
            if doc_id not in sources:
                return None
            pdf = pymupdf.open(Path("data") / sources[doc_id]["file"])
            pages_by_doc[doc_id] = [normalize(page.get_text()) for page in pdf]
        return pages_by_doc[doc_id]

    errors = []
    for row in rows:
        options = [opt for ev in row.get("evidence", []) for opt in [ev, *ev.get("alternatives", [])]]
        for ev in options:
            doc_id = ev.get("doc", DEFAULT_DOC)
            pages = pages_of(doc_id)
            if pages is None:
                errors.append(f"{row['id']}: unregistered document '{doc_id}'")
                continue
            page = ev.get("page")
            if not isinstance(page, int) or not 1 <= page <= len(pages):
                errors.append(f"{row['id']}: {doc_id} p{page} is outside the PDF (1-{len(pages)})")
                continue
            if normalize(ev["quote"]) not in pages[page - 1]:
                errors.append(f"{row['id']}: quote not found on {doc_id} p{page} -> {ev['quote']!r}")
    return errors


def check_chunk_quotes(rows: list[dict], parser: str = "llamaparse") -> list[str]:
    """Is each evidence quote exactly in one of that document's chunks (with the same normalization as the eval).

    --check-quotes compares against PDF text (PyMuPDF). But parsers read tables in different orders:
    PyMuPDF reads by column, joining "29,649,352 27,799,212", while LlamaParse reads by row,
    so the two numbers are in different rows. A quote can pass the PDF check yet never be found by the eval (q53).
    Documents without chunk files are skipped (CI has no chunks).
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from textnorm import norm

    chunks_by_doc = {}

    def chunks_of(doc_id: str) -> list[str] | None:
        if doc_id not in chunks_by_doc:
            path = Path("data/chunks") / doc_id / f"{parser}.jsonl"
            chunks_by_doc[doc_id] = ([norm(json.loads(line)["text"]) for line in
                                      path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
                                     if path.exists() else None)
        return chunks_by_doc[doc_id]

    errors = []
    for row in rows:
        for ev in row.get("evidence", []):
            options = [ev, *ev.get("alternatives", [])]
            found, checked = False, False
            for opt in options:
                chunks = chunks_of(opt.get("doc", DEFAULT_DOC))
                if chunks is None:
                    continue
                checked = True
                if any(norm(opt["quote"]) in c for c in chunks):
                    found = True
            if checked and not found:
                errors.append(f"{row['id']}: not found in any chunk (original location and alternatives) -> {ev['quote']!r}")
            # Check each alternative too: an alternative that cannot be found is useless
            for opt in ev.get("alternatives", []):
                chunks = chunks_of(opt.get("doc", DEFAULT_DOC))
                if chunks is not None and not any(norm(opt["quote"]) in c for c in chunks):
                    errors.append(f"{row['id']}: alternative quote not in chunks -> {opt['quote']!r}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="validate golden.jsonl")
    parser.add_argument("path", type=Path)
    parser.add_argument("--check-quotes", action="store_true", help="compare quotes with the source PDFs (uses data/sources.json)")
    parser.add_argument("--check-chunks", action="store_true",
                        help="check that quotes are in the chunks (data/chunks/<doc>/llamaparse.jsonl) under the eval's normalization")
    args = parser.parse_args()

    rows, errors, seen_ids = [], [], set()

    # jsonl is "one line = one JSON", so read line by line
    with args.path.open(encoding="utf-8-sig") as f:  # reads even with a BOM
        for line_no, line in enumerate(f, start=1):
            if not line.strip():
                continue  # skip empty lines
            try:
                row = json.loads(line)
            except json.JSONDecodeError as e:
                errors.append(f"line {line_no}: JSON parse failed ({e.msg})")
                continue

            for err in validate_row(row):
                errors.append(f"line {line_no} ({row.get('id', '?')}): {err}")

            # With duplicate ids, eval results cannot be matched to questions
            if row.get("id") in seen_ids:
                errors.append(f"line {line_no}: duplicate id '{row['id']}'")
            seen_ids.add(row.get("id"))
            rows.append(row)

    if args.check_quotes:
        errors += check_quotes(rows)
    if args.check_chunks:
        errors += check_chunk_quotes(rows)

    if errors:
        print(f"found {len(errors)} problems:")
        for err in errors:
            print("  -", err)
        return 1  # a non-zero exit code = failure. CI reads it and stops the build

    counts = {t: sum(r["type"] == t for r in rows) for t in sorted(VALID_TYPES)}
    print(f"OK: {len(rows)} questions, by type {counts}")
    # Drafts (source: claude-draft) a person has not verified yet
    unverified = [r["id"] for r in rows if r.get("verified") is False]
    if unverified:
        print(f"not yet verified: {len(unverified)}: {', '.join(unverified)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
