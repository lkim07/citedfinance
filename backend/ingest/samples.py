"""Copy the sample companies for each user (decision 060, beta feedback 1.1, 2.3).

The shared sample folder (owner_id NULL) is the admin's original and is hidden from regular users. Instead each user
gets their own copy: a private folder, so they can add, delete and move PDFs.

Copying does not reprocess (no parsing, embedding or number extraction). It takes seconds and costs nothing.
    Company row  u{user}-{original}          sample_of = original folder
    Document row u{user}-...                 sample_of = original document; the PDF file is shared with the original
    Chunk file   data/chunks/{new document}/  only chunk_id and doc_id are rewritten
    Milvus       read the original rows, same vectors   only chunk_id, doc_id and company_id are changed
    Numbers      facts in numbers.db          only doc_id and chunk_id are changed

When:
- At sign-up, and at server start (existing users, newly added samples): mode="new".
  Samples recorded in sample_copies as received are skipped. Samples the user deleted do not come back.
- The 'Restore samples' button: mode="restore". Re-copies samples that have no copy in the folder now.
"""

from __future__ import annotations

import json
import re
import sqlite3

import extract
import store
from paths import DATA

MODES = ("new", "restore")
USER_PREFIX = re.compile(r"^u\d+-")  # an admin's own folder turned shared: 'u1-goog' -> 'goog'


def target_company_id(user_id: int, sample_company_id: str) -> str:
    return f"u{user_id}-{USER_PREFIX.sub('', sample_company_id)}"


def target_doc_id(sample_doc: dict, company_id: str) -> str:
    """Change only the company part of the original document id: 'amat-10k-fy2025' -> 'u7-amat-10k-fy2025'."""
    src, cid = sample_doc["doc_id"], sample_doc["company_id"]
    rest = src[len(cid):] if src.startswith(cid) else f"-{USER_PREFIX.sub('', src)}"
    return company_id + rest


def sample_users(conn: sqlite3.Connection) -> list[int]:
    """Who receives samples: users who are not admins and not blocked. Admins see the originals directly."""
    try:
        return [r[0] for r in conn.execute("SELECT id FROM users WHERE is_admin = 0 AND disabled_at IS NULL")]
    except sqlite3.OperationalError:  # no accounts table yet (local tools run without accounts, tests)
        return []


def plan(conn: sqlite3.Connection, user_id: int, mode: str = "new") -> list[tuple[dict, str, str]]:
    """Samples to receive [(original document, new folder id, new document id)]. Copies nothing."""
    if mode not in MODES:
        raise ValueError(mode)
    received = {r[0] for r in conn.execute("SELECT sample_doc_id FROM sample_copies WHERE user_id = ?", (user_id,))}
    have = {r[0] for r in conn.execute(
        "SELECT d.sample_of FROM documents d JOIN companies c USING (company_id)"
        " WHERE c.owner_id = ? AND d.sample_of IS NOT NULL AND d.status != 'deleting'", (user_id,))}
    todo = []
    for company in store.list_companies(conn):
        if company.get("owner_id") is not None:
            continue
        cid = target_company_id(user_id, company["company_id"])
        for doc in store.list_documents(conn, company["company_id"]):  # ready only
            skip = doc["doc_id"] in received if mode == "new" else doc["doc_id"] in have
            if not skip:
                todo.append((doc, cid, target_doc_id(doc, cid)))
    return todo


def copy_chunks(src_doc: str, dst_doc: str) -> None:
    folder = DATA / "chunks" / src_doc
    for path in folder.glob("*.jsonl") if folder.exists() else []:
        out = DATA / "chunks" / dst_doc / path.name
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(path, encoding="utf-8") as f, open(out, "w", encoding="utf-8") as g:
            for line in f:
                if line.strip():
                    c = json.loads(line)
                    c["chunk_id"] = c["chunk_id"].replace(src_doc, dst_doc, 1)
                    c["doc_id"] = dst_doc
                    g.write(json.dumps(c, ensure_ascii=False) + "\n")


def copy_vectors(milvus, collection: str, src_doc: str, dst_doc: str, dst_company: str) -> int:
    """Insert the original document's Milvus rows as is (same vectors) under new ids."""
    fields = ["chunk_id", "company_id", "doc_id", "doc_label", "doc_type", "fiscal_year", "vector", "text",
              "page", "section", "heading", "type", "locations"]
    rows = milvus.query(collection, filter=f'doc_id == "{src_doc}"', output_fields=fields, limit=16384)
    for r in rows:
        r["chunk_id"] = r["chunk_id"].replace(src_doc, dst_doc, 1)
        r["doc_id"], r["company_id"] = dst_doc, dst_company
        r["vector"] = [float(x) for x in r["vector"]]
    for i in range(0, len(rows), 500):
        milvus.insert(collection, rows[i:i + 500])
    return len(rows)


def copy_facts(src_doc: str, dst_doc: str) -> None:
    conn = extract.connect_facts()
    try:
        with conn:
            rows = conn.execute(f"SELECT {extract.COLUMNS} FROM facts WHERE doc_id = ?", (src_doc,)).fetchall()
            conn.execute("DELETE FROM facts WHERE doc_id = ?", (dst_doc,))
            conn.executemany(f"INSERT INTO facts ({extract.COLUMNS}) VALUES ({', '.join('?' * 11)})",
                             [(dst_doc, *r[1:10], r[10].replace(src_doc, dst_doc, 1)) for r in rows])
    finally:
        conn.close()


def give(conn: sqlite3.Connection, milvus, collection: str, user_id: int, mode: str = "new") -> list[str]:
    """Copy samples to one user. Returns the list of document ids created (empty if none)."""
    made = []
    for doc, cid, new_id in plan(conn, user_id, mode):
        sample_company = store.get_company(conn, doc["company_id"])
        store.add_company(conn, cid, sample_company["name"], sample_company["ticker"], owner_id=user_id)
        with conn:
            conn.execute("UPDATE companies SET sample_of = ? WHERE company_id = ?", (doc["company_id"], cid))
        copy = {"doc_id": new_id, "company_id": cid, "doc_type": doc["doc_type"], "fiscal_year": doc["fiscal_year"],
                "period_end": doc["period_end"], "file": doc["file"], "sha256": doc["sha256"]}
        _, created = store.add_document(conn, copy, "uploaded")
        if created:
            # Move vectors, chunks and numbers first and mark ready at the very end: if it stops midway it stays uploaded and is processed on restart
            copy_chunks(doc["doc_id"], new_id)
            copy_vectors(milvus, collection, doc["doc_id"], new_id, cid)
            copy_facts(doc["doc_id"], new_id)
            with conn:
                conn.execute("UPDATE documents SET exhibit_start_page = ?, source_url = ?, filing_url = ?, warning = ?,"
                             " title = ?, sample_of = ?, status = 'ready', updated_at = ? WHERE doc_id = ?",
                             (doc["exhibit_start_page"], doc["source_url"], doc["filing_url"], doc["warning"],
                              doc["title"], doc["doc_id"], store.now(), new_id))
            made.append(new_id)
        with conn:
            conn.execute("INSERT OR REPLACE INTO sample_copies (user_id, sample_doc_id, doc_id, copied_at)"
                         " VALUES (?, ?, ?, ?)", (user_id, doc["doc_id"], new_id, store.now()))
    return made


def give_everyone(conn: sqlite3.Connection, milvus, collection: str) -> dict[int, list[str]]:
    """At server start: samples not yet received, for every user (existing users, newly added samples)."""
    return {uid: made for uid in sample_users(conn) if (made := give(conn, milvus, collection, uid))}
