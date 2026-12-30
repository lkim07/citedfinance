"""Document registry in SQLite: companies, documents, processing status (Phase 9, decision 033).

Why not data/sources.json any more: uploads change the registry while the server runs.
A JSON file is rewritten whole (read -> modify -> write), so two uploads finishing together
can lose one entry, and a crash mid-write corrupts the file. SQLite writes one row in a
transaction instead.

data/sources.json stays as the committed seed: `seed()` copies it into the database.

    uv run --project backend python backend/ingest/store.py seed     # create/refresh from sources.json
    uv run --project backend python backend/ingest/store.py list
"""

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from paths import APP_DB as DB_PATH, SOURCES  # noqa: E402 - paths live in one place (Phase 11-2)

# Processing steps. Only ready is used for questions and the dashboard. failed leaves the reason in error.
# deleting: the user pressed delete (or cancel). The worker checks between steps, stops, then deletes (decision 040)
STATUSES = ("uploaded", "parsing", "chunking", "indexing", "extracting", "ready", "failed", "deleting")

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    company_id TEXT PRIMARY KEY,            -- 'amat', 'lrcx': folder = company
    name       TEXT NOT NULL,
    ticker     TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    doc_id             TEXT PRIMARY KEY,    -- 'lrcx-10k-fy2025'
    company_id         TEXT NOT NULL REFERENCES companies(company_id),
    doc_type           TEXT NOT NULL,       -- '10-K' | '10-Q' | 'DEF 14A'
    fiscal_year        INTEGER,
    period_end         TEXT,
    file               TEXT NOT NULL,
    sha256             TEXT NOT NULL,
    exhibit_start_page INTEGER,
    source_url         TEXT NOT NULL DEFAULT '',
    filing_url         TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL,
    error              TEXT,                -- failed: why it failed
    warning            TEXT,                -- ready but needs a look (failed arithmetic check, folder and cover company differ)
    title              TEXT,                -- display name set by the user (default 'FY2025 10-K'). Citation labels do not change
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    UNIQUE (company_id, sha256)             -- the same file twice in one folder = one
);
CREATE TABLE IF NOT EXISTS sample_copies (  -- who received which sample document (decision 060), so deleted samples do not come back
    user_id       INTEGER NOT NULL,
    sample_doc_id TEXT NOT NULL,
    doc_id        TEXT NOT NULL,            -- the copy received (it may be deleted by now)
    copied_at     TEXT NOT NULL,
    PRIMARY KEY (user_id, sample_doc_id)
);
CREATE TABLE IF NOT EXISTS answers (        -- answer history (Phase 10-7): survives a refresh
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,              -- 'ask' (one folder) | 'compare' (several companies)
    company_ids TEXT NOT NULL,              -- JSON list. One for ask
    question    TEXT NOT NULL,
    status      TEXT NOT NULL,              -- answered | partial | no_evidence
    response    TEXT NOT NULL,              -- the answer exactly as sent to the screen (JSON), highlight coordinates included
    docs_key    TEXT NOT NULL,              -- the state of those companies' documents at the time. If it differs now: 'an old answer from before the documents changed'
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (       -- user reports: when cover info, an answer or a number is wrong
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id     TEXT,
    kind       TEXT NOT NULL,               -- 'metadata' | 'answer' | 'number' | 'other'
    message    TEXT NOT NULL,
    context    TEXT NOT NULL DEFAULT '{}',  -- JSON: question, sentence, old value -> corrected value
    created_at TEXT NOT NULL
);
"""

# CREATE TABLE IF NOT EXISTS does not add new columns to an existing app.db.
# So new columns are listed here (a very small migration).
MIGRATIONS = [("documents", "warning", "TEXT"), ("documents", "title", "TEXT"),
              ("companies", "deleting", "INTEGER NOT NULL DEFAULT 0"),  # delete the folder once all its documents are gone
              ("documents", "replaces", "TEXT"),  # move: the old document to delete when this one becomes ready (decision 040)
              # Ownership (Phase 11-3, docs/design/auth.md). owner_id NULL = shared sample (everyone reads, admins write)
              ("companies", "owner_id", "INTEGER"), ("answers", "user_id", "INTEGER"),
              ("feedback", "user_id", "INTEGER"),
              # Sample copies per user (decision 060): original folder / original document id
              ("companies", "sample_of", "TEXT"), ("documents", "sample_of", "TEXT"),
              # Progress within a step (decision 063): 'chunk 120/505' while indexing. Cleared when the step changes
              ("documents", "progress_done", "INTEGER"), ("documents", "progress_total", "INTEGER")]

UNFINISHED = ("uploaded", "parsing", "chunking", "indexing", "extracting", "deleting")  # finished after a restart
FEEDBACK_KINDS = ("metadata", "answer", "number", "other")

# Returns dicts in the same shape as the old sources.json, so code that used registry.py works unchanged.
DOC_COLUMNS = """d.doc_id, d.company_id, c.name AS company, c.ticker, d.doc_type, d.fiscal_year, d.period_end,
    d.file, d.sha256, d.exhibit_start_page, d.source_url, d.filing_url, d.status, d.error, d.warning, d.title, d.replaces,
    d.sample_of, d.progress_done, d.progress_total, d.updated_at"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open a connection and create tables if missing. Each thread opens its own connection (sqlite3 connections are not shared across threads)."""
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)  # wait up to 10 seconds if another connection is writing
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite defaults to OFF
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    for table, column, kind in MIGRATIONS:
        columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            with conn:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def add_company(conn: sqlite3.Connection, company_id: str, name: str, ticker: str | None = None,
                owner_id: int | None = None) -> None:
    """owner_id: the user who created it. None means a shared sample (built-in companies loaded from the seed)."""
    with conn:  # with conn = a transaction: commit when the block ends, rollback on an exception
        # Name the columns, so it does not break when migrations add columns (VALUES alone needs the column count to match)
        conn.execute("INSERT OR IGNORE INTO companies (company_id, name, ticker, owner_id, created_at)"
                     " VALUES (?, ?, ?, ?, ?)", (company_id, name, ticker, owner_id, now()))


def set_owner(conn: sqlite3.Connection, company_id: str, owner_id: int | None) -> None:
    """None = make it a shared sample (the admin's 'share as sample'). Giving it an owner again makes it private."""
    with conn:
        cur = conn.execute("UPDATE companies SET owner_id = ? WHERE company_id = ?", (owner_id, company_id))
    if cur.rowcount == 0:
        raise KeyError(company_id)


def add_document(conn: sqlite3.Connection, doc: dict, status: str = "uploaded") -> tuple[dict, bool]:
    """Insert one document row. Returns (document, whether it was newly created).

    If the same company already has the same sha256, return the existing document instead of creating one (idempotent).
    Parsing is never paid twice. In a different company folder it is a new document.
    """
    check_status(status)
    t = now()
    try:
        with conn:
            conn.execute(
                "INSERT INTO documents (doc_id, company_id, doc_type, fiscal_year, period_end, file, sha256,"
                " exhibit_start_page, source_url, filing_url, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (doc["doc_id"], doc["company_id"], doc["doc_type"], doc.get("fiscal_year"), doc.get("period_end"),
                 doc["file"], doc["sha256"], doc.get("exhibit_start_page"), doc.get("source_url") or "",
                 doc.get("filing_url") or "", status, t, t),
            )
    except sqlite3.IntegrityError:
        same_file = conn.execute("SELECT doc_id FROM documents WHERE company_id = ? AND sha256 = ?",
                                 (doc["company_id"], doc["sha256"])).fetchone()
        if same_file:
            return get_document(conn, same_file["doc_id"]), False
        raise  # not the same file but a doc_id collision: must not pass silently
    return get_document(conn, doc["doc_id"]), True


def check_status(status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"unknown status '{status}'. allowed: {', '.join(STATUSES)}")


def set_status(conn: sqlite3.Connection, doc_id: str, status: str, error: str | None = None,
               warning: str | None = None) -> None:
    """Change the status. error and warning are rewritten every time: reprocessing clears the last messages."""
    check_status(status)
    with conn:
        cur = conn.execute("UPDATE documents SET status = ?, error = ?, warning = ?, updated_at = ? WHERE doc_id = ?",
                           (status, error, warning, now(), doc_id))
    if cur.rowcount == 0:
        raise KeyError(doc_id)


def update_metadata(conn: sqlite3.Connection, doc_id: str, **fields) -> None:
    """The user corrects values read from the cover. They reach the chunk labels ('FY2025 10-K') only after reprocessing."""
    allowed = {"doc_type", "fiscal_year", "period_end", "exhibit_start_page"}
    if not fields or set(fields) - allowed:
        raise ValueError(f"can only change: {', '.join(sorted(allowed))}")
    sets = ", ".join(f"{k} = ?" for k in fields)
    with conn:
        cur = conn.execute(f"UPDATE documents SET {sets}, updated_at = ? WHERE doc_id = ?",
                           (*fields.values(), now(), doc_id))
    if cur.rowcount == 0:
        raise KeyError(doc_id)


def rename_document(conn: sqlite3.Connection, doc_id: str, title: str | None) -> None:
    """Change the display name only. It does not affect processing results (chunks, numbers) or citation labels, so no reprocessing."""
    with conn:
        # updated_at stays: the screen caches the summary by processing time. A new name does not change the numbers
        cur = conn.execute("UPDATE documents SET title = ? WHERE doc_id = ?", (title or None, doc_id))
    if cur.rowcount == 0:
        raise KeyError(doc_id)


def rename_company(conn: sqlite3.Connection, company_id: str, name: str, ticker: str | None) -> None:
    """Change only the name and ticker. company_id is a key inside chunks and filters, so it never changes (decision 039)."""
    with conn:
        cur = conn.execute("UPDATE companies SET name = ?, ticker = ? WHERE company_id = ?", (name, ticker, company_id))
    if cur.rowcount == 0:
        raise KeyError(company_id)


def file_in_use(conn: sqlite3.Connection, file: str, except_doc: str) -> bool:
    """Does another document use the same PDF. Sample copies share the original's PDF: deleting one must leave the file."""
    return conn.execute("SELECT 1 FROM documents WHERE file = ? AND doc_id != ? LIMIT 1",
                        (file, except_doc)).fetchone() is not None


def set_warning(conn: sqlite3.Connection, doc_id: str, warning: str | None) -> None:
    """Change only the warning and keep the status (when renaming the folder resolved a company mismatch)."""
    with conn:
        conn.execute("UPDATE documents SET warning = ?, updated_at = ? WHERE doc_id = ?", (warning, now(), doc_id))


def delete_document(conn: sqlite3.Connection, doc_id: str) -> None:
    with conn:
        conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))


def advance(conn: sqlite3.Connection, doc_id: str, status: str, error: str | None = None,
            warning: str | None = None) -> bool:
    """set_status for the worker: never overwrite a document whose deletion was requested. False means deletion was requested.

    With 'check, then write' split in two, a user pressing delete in between gets overwritten by the next step name
    and the cancel is lost. Putting the condition inside the UPDATE does it in one go (atomically).
    """
    check_status(status)
    with conn:
        cur = conn.execute("UPDATE documents SET status = ?, error = ?, warning = ?, updated_at = ?,"
                           " progress_done = NULL, progress_total = NULL"  # new step: the last step's progress no longer applies
                           " WHERE doc_id = ? AND status != 'deleting'", (status, error, warning, now(), doc_id))
    return cur.rowcount == 1


def set_progress(conn: sqlite3.Connection, doc_id: str, done: int, total: int) -> None:
    """How far along the current step is (indexing: chunks embedded). The screen reads it by polling."""
    with conn:
        conn.execute("UPDATE documents SET progress_done = ?, progress_total = ? WHERE doc_id = ?"
                     " AND status != 'deleting'", (done, total, doc_id))


def set_replaces(conn: sqlite3.Connection, doc_id: str, old_doc_id: str | None) -> None:
    with conn:
        conn.execute("UPDATE documents SET replaces = ? WHERE doc_id = ?", (old_doc_id, doc_id))


def moving_to(conn: sqlite3.Connection, old_doc_id: str) -> str | None:
    """The id of the new document replacing this one (while moving), if any."""
    row = conn.execute("SELECT doc_id FROM documents WHERE replaces = ?", (old_doc_id,)).fetchone()
    return row["doc_id"] if row else None


def mark_deleting(conn: sqlite3.Connection, doc_id: str) -> None:
    with conn:
        conn.execute("UPDATE documents SET status = 'deleting', updated_at = ? WHERE doc_id = ?", (now(), doc_id))


def mark_company_deleting(conn: sqlite3.Connection, company_id: str) -> None:
    with conn:
        conn.execute("UPDATE companies SET deleting = 1 WHERE company_id = ?", (company_id,))


def delete_company(conn: sqlite3.Connection, company_id: str) -> None:
    """Delete only empty folders. If documents remain, the foreign key blocks it. Answer records involving that company are deleted too."""
    with conn:
        conn.execute("DELETE FROM companies WHERE company_id = ?", (company_id,))
        conn.execute("DELETE FROM answers WHERE id IN (SELECT a.id FROM answers a, json_each(a.company_ids) j"
                     " WHERE j.value = ?)", (company_id,))


# --- Answer history (Phase 10-7, decision 049) ----------------------------------------------------

def docs_key(conn: sqlite3.Connection, company_ids: list[str]) -> str:
    """Those companies' finished documents and their processing times. Changes when documents are uploaded, deleted or reprocessed.

    Renaming does not change updated_at (rename_document): a new name leaves the answer as it was.
    """
    marks = ", ".join("?" * len(company_ids))
    rows = conn.execute(f"SELECT doc_id, updated_at FROM documents WHERE status = 'ready' AND company_id IN ({marks})"
                        " ORDER BY doc_id", company_ids).fetchall()
    return "|".join(f"{r['doc_id']}@{r['updated_at']}" for r in rows)


def add_answer(conn: sqlite3.Connection, kind: str, company_ids: list[str], question: str, response: dict,
               user_id: int | None = None) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO answers (kind, company_ids, question, status, response, docs_key, user_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, json.dumps(sorted(company_ids)), question, response.get("status", ""),
             json.dumps(response, default=str), docs_key(conn, company_ids), user_id, now()))
    return cur.lastrowid


def _answer_row(conn: sqlite3.Connection, row: sqlite3.Row, with_response: bool) -> dict:
    ids = json.loads(row["company_ids"])
    out = {"id": row["id"], "kind": row["kind"], "company_ids": ids, "question": row["question"],
           "status": row["status"], "created_at": row["created_at"],
           "stale": row["docs_key"] != docs_key(conn, ids)}
    if with_response:
        out["response"] = json.loads(row["response"])
    return out


def list_answers(conn: sqlite3.Connection, kind: str, company_id: str | None = None, limit: int = 20,
                 user_id: int | None = None) -> list[dict]:
    """Newest first. ask: only that folder's answers. compare: all of them (which companies were compared is in company_ids).

    With user_id, only that person's answers (the API always passes it: other people's question history is never visible)."""
    sql = "SELECT * FROM answers WHERE kind = ?"
    args: list = [kind]
    if user_id is not None:
        sql += " AND user_id = ?"
        args.append(user_id)
    if company_id:
        sql += " AND id IN (SELECT a.id FROM answers a, json_each(a.company_ids) j WHERE j.value = ?)"
        args.append(company_id)
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [_answer_row(conn, r, with_response=False) for r in rows]


def get_answer(conn: sqlite3.Connection, answer_id: int, user_id: int | None = None) -> dict | None:
    sql, args = "SELECT * FROM answers WHERE id = ?", [answer_id]
    if user_id is not None:  # another user's answer id is the same as a missing one (404)
        sql += " AND user_id = ?"
        args.append(user_id)
    row = conn.execute(sql, args).fetchone()
    return _answer_row(conn, row, with_response=True) if row else None


def delete_answers(conn: sqlite3.Connection, user_id: int, answer_id: int | None = None, kind: str | None = None,
                   company_id: str | None = None) -> int:
    """A user deletes their own answer history: one (answer_id) or all at once (kind, that folder). Returns the number deleted.

    user_id is always in the condition: knowing the id is not enough to delete someone else's history."""
    sql, args = "DELETE FROM answers WHERE user_id = ?", [user_id]
    if answer_id is not None:
        sql += " AND id = ?"
        args.append(answer_id)
    if kind is not None:
        sql += " AND kind = ?"
        args.append(kind)
    if company_id is not None:
        sql += " AND id IN (SELECT a.id FROM answers a, json_each(a.company_ids) j WHERE j.value = ?)"
        args.append(company_id)
    with conn:
        return conn.execute(sql, args).rowcount


def unfinished(conn: sqlite3.Connection) -> list[str]:
    """Documents whose processing did not finish. Work in progress when the server stopped (orphaned jobs): queued again at start."""
    marks = ", ".join("?" * len(UNFINISHED))
    return [r["doc_id"] for r in conn.execute(
        f"SELECT doc_id FROM documents WHERE status IN ({marks}) ORDER BY created_at", UNFINISHED)]


def add_feedback(conn: sqlite3.Connection, kind: str, message: str, doc_id: str | None = None,
                 context: dict | None = None, user_id: int | None = None) -> int:
    if kind not in FEEDBACK_KINDS:
        raise ValueError(f"unknown feedback kind '{kind}'")
    with conn:
        cur = conn.execute("INSERT INTO feedback (doc_id, kind, message, context, user_id, created_at)"
                           " VALUES (?, ?, ?, ?, ?, ?)", (doc_id, kind, message, json.dumps(context or {}), user_id, now()))
    return cur.lastrowid


def get_company(conn: sqlite3.Connection, company_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM companies WHERE company_id = ?", (company_id,)).fetchone()
    return dict(row) if row else None


def get_document(conn: sqlite3.Connection, doc_id: str) -> dict | None:
    row = conn.execute(f"SELECT {DOC_COLUMNS} FROM documents d JOIN companies c USING (company_id)"
                       " WHERE d.doc_id = ?", (doc_id,)).fetchone()
    return dict(row) if row else None


def list_documents(conn: sqlite3.Connection, company_id: str | None = None,
                   status: str | None = "ready") -> list[dict]:
    """Ready documents by default. status=None means everything, including documents still processing."""
    sql = f"SELECT {DOC_COLUMNS} FROM documents d JOIN companies c USING (company_id) WHERE 1 = 1"
    args: list = []
    if company_id:
        sql += " AND d.company_id = ?"
        args.append(company_id)
    if status:
        sql += " AND d.status = ?"
        args.append(status)
    return [dict(r) for r in conn.execute(sql + " ORDER BY d.doc_id", args)]


def list_companies(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM companies ORDER BY company_id")]


def seed(conn: sqlite3.Connection, sources: list[dict]) -> int:
    """Insert the documents in sources.json. They are already processed, so the status is ready. Any number of runs gives the same result."""
    added = 0
    for s in sources:
        company_id = s.get("company_id") or s["ticker"].lower()
        add_company(conn, company_id, s["company"], s.get("ticker"))
        _, created = add_document(conn, {**s, "company_id": company_id}, status="ready")
        added += created
    return added


def load_seed(path: Path = SOURCES) -> list[dict]:
    """The committed seed document list. Empty if missing: a new server starts empty, and data comes from a restore or uploads (11-4)."""
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(description="SQLite document registry")
    parser.add_argument("command", choices=["seed", "list"])
    args = parser.parse_args()
    conn = connect()
    if args.command == "seed":
        print(f"added {seed(conn, load_seed())} documents to {DB_PATH}")
    for d in list_documents(conn, status=None):
        print(f"{d['company_id']:6} {d['doc_id']:20} {d['doc_type']:8} FY{d['fiscal_year']}  {d['status']}")


if __name__ == "__main__":
    main()