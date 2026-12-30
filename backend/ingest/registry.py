"""Document registry: everything the pipeline knows about a document comes from the registry database.

Since Phase 9 the registry lives in SQLite (store.py, decision 033). data/sources.json is the committed
seed: an empty database is filled from it on first use. No document-specific values live in code.
"""

from contextlib import closing
from pathlib import Path

import storage
import store
from paths import DATA  # noqa: F401 - pipeline uses registry.DATA


def _conn():
    conn = store.connect()
    if not conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
        store.seed(conn, store.load_seed())  # first use of this environment: fill from sources.json
    return conn


def load_sources(company_id: str | None = None) -> list[dict]:
    """Documents for questions and the dashboard: only finished (ready) ones. With company_id, only that company's."""
    with closing(_conn()) as conn:  # with conn is only a transaction; it does not close the connection
        return store.list_documents(conn, company_id=company_id, status="ready")


def get_doc(doc_id: str) -> dict:
    """Also finds documents still processing: the parse and chunk steps call this before ready."""
    with closing(_conn()) as conn:
        doc = store.get_document(conn, doc_id)
        if doc is None:
            known = [d["doc_id"] for d in store.list_documents(conn, status=None)]
            raise SystemExit(f"unknown doc '{doc_id}'. registered: {', '.join(known)}")
        return doc


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def doc_label(doc: dict) -> str:
    """A short human-readable name, attached to citations: 'FY2025 10-K', 'FY2026 10-Q (Sep 2026)'

    A fiscal year has three 10-Qs, so the period-end month is added. No quarter number (Q3): it is not on the cover,
    and it confuses companies whose fiscal year differs from the calendar (Lam: September = Q1). The month means the same to everyone.
    """
    label = f"FY{doc['fiscal_year']} {doc['doc_type']}"
    if doc["doc_type"].startswith("10-Q") and doc.get("period_end"):
        year, month = doc["period_end"][:4], int(doc["period_end"][5:7])
        label += f" ({MONTHS[month - 1]} {year})"
    return label


def doc_title(doc: dict) -> str:
    """The long name used in the context header: 'Applied Materials FY2025 10-K'"""
    return f"{doc['company']} {doc_label(doc)}"


def pdf_path(doc: dict) -> Path:
    """Everything that opens a PDF goes through this function. Gives a local file path even if storage is S3 (storage.py)."""
    return storage.local_path(doc["file"])


def parsed_dir(doc: dict, parser: str) -> Path:
    return DATA / "parsed" / doc["doc_id"] / parser


def chunks_path(doc: dict, parser: str, strategy: str = "v2") -> Path:
    suffix = "" if strategy == "v2" else f"_{strategy}"
    return DATA / "chunks" / doc["doc_id"] / f"{parser}{suffix}.jsonl"
