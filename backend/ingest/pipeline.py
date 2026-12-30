"""Upload processing: parsing -> chunking -> indexing -> extracting -> ready | failed (Phase 9-2, decision 034).

Two rules make this safe to restart at any point:
1. The state lives in the database (documents.status), not in memory. The database row is the queue.
2. Every step can run twice with the same result (it replaces that document's output: files,
   Milvus chunks, facts). So after a crash the document is simply processed again from the start.
   Parsing is cached by sha256, so running again does not pay LlamaParse again.

A failed number check does not fail the document: Ask still works, and the dashboard shows a warning.

Deleting (and cancelling) also goes through this one worker (decision 040). The API only marks the
document `deleting`; the worker notices it between steps, stops, and removes the outputs. One thread
touches Milvus and the files, so a cancelled document can never be written back after it was removed.
"""

import queue
import shutil
import threading
import traceback
from collections.abc import Callable

import store
import time

STEPS = ("parsing", "chunking", "indexing", "extracting")
NUMBERS = "numbers need review: "
# Warnings kept when reprocessing: only those added from the cover at upload time (uploads.MISMATCH).
# The rest (number review, recovery notes at startup) are decided fresh from this run
KEEP_WARNINGS = ("company mismatch: ",)


class NumbersNeedReview(Exception):
    """A warning from number extraction: the document stays ready, and the dashboard shows 'numbers need review'."""


def remove(conn, doc_id: str, remover: Callable[[dict], None] | None,
           on_removed: Callable[[str], None] | None = None) -> str:
    """A document whose deletion was requested: delete what it made and drop it from the list. If its folder is also being deleted and is now empty, the folder too."""
    doc = store.get_document(conn, doc_id)
    if doc is None:
        return "deleted"
    if remover:
        remover(doc)  # search chunks and numbers first, the list last: the reverse order leaves ghost chunks
    store.delete_document(conn, doc_id)
    company = store.get_company(conn, doc["company_id"])
    if company and company.get("deleting") and not store.list_documents(conn, company_id=doc["company_id"], status=None):
        store.delete_company(conn, doc["company_id"])
    if on_removed:
        on_removed(doc_id)
    return "deleted"


def run(doc_id: str, steps: dict[str, Callable[[dict], None]], connect=store.connect,
        on_ready: Callable[[str], None] | None = None, remover: Callable[[dict], None] | None = None,
        on_removed: Callable[[str], None] | None = None) -> str:
    """Process one document from start to end (stopping and deleting on the spot if deletion was requested). Returns the final status."""
    conn = connect()
    step = "start"
    try:
        doc = store.get_document(conn, doc_id)
        if doc is None:
            return "missing"  # deleted while waiting in the queue
        if doc["status"] == "deleting":
            return remove(conn, doc_id, remover, on_removed)
        # Keep only warnings added at upload (folder and cover company differ). Number warnings or 'reprocessed at startup' notes
        # belong to the last run and are no longer true once this run finishes
        warnings = [w for w in (doc.get("warning") or "").split("; ") if w.startswith(KEEP_WARNINGS)]
        for step in STEPS:
            if not store.advance(conn, doc_id, step, warning="; ".join(warnings) or None):
                return remove(conn, doc_id, remover, on_removed)  # cancelled during processing: stop before this step
            doc = store.get_document(conn, doc_id)  # the user may have corrected metadata: re-read every time
            
            started = time.perf_counter()
            try:
                steps[step](doc)
            except NumbersNeedReview as e:
                if step != "extracting":
                    raise
                warnings.append(f"{NUMBERS}{e}")
            print(f"[pipeline] {doc_id} {step}: {time.perf_counter() - started:.1f}s", flush=True)

        if not store.advance(conn, doc_id, "ready", warning="; ".join(warnings) or None):
            return remove(conn, doc_id, remover, on_removed)
        if old := doc.get("replaces"):
            # Move: processing in the new folder is done, so delete the old document now. Until then the old one stays usable
            if store.get_document(conn, old):
                store.mark_deleting(conn, old)
                remove(conn, old, remover, on_removed)
            store.set_replaces(conn, doc_id, None)
        if on_ready:
            on_ready(doc_id)
        return "ready"
    except Exception as e:  # noqa: BLE001 - any error is recorded as failed with a reason. The server keeps running
        traceback.print_exc()
        if not store.advance(conn, doc_id, "failed", error=f"{step}: {type(e).__name__}: {e}"[:500]):
            try:  # the failed step overlapped a delete request: delete anyway
                return remove(conn, doc_id, remover, on_removed)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        return "failed"
    finally:
        conn.close()


class Worker:
    """A background thread that processes one document at a time.

    Why one at a time: so several threads never use the embedding model and Milvus Lite at once. When uploads pile up
    they wait in the queue (status uploaded). Later on AWS, a separate worker server and a queue take this place.
    """

    def __init__(self, steps: dict, connect=store.connect, on_ready=None, remover=None, on_removed=None):
        self.steps, self.connect, self.on_ready = steps, connect, on_ready
        self.remover, self.on_removed = remover, on_removed
        self.jobs: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="upload-worker")

    def start(self) -> list[str]:
        """At server start: put unfinished documents (orphaned jobs) back in the queue and start the thread."""
        conn = self.connect()
        try:
            orphans = store.unfinished(conn)
        finally:
            conn.close()
        for doc_id in orphans:
            self.jobs.put(doc_id)
        self.thread.start()
        return orphans

    def submit(self, doc_id: str) -> None:
        self.jobs.put(doc_id)

    def stop(self, timeout: float | None = None) -> None:
        self.jobs.put(None)
        self.thread.join(timeout)

    def _loop(self) -> None:
        while (doc_id := self.jobs.get()) is not None:
            run(doc_id, self.steps, self.connect, self.on_ready, self.remover, self.on_removed)
            self.jobs.task_done()


# --- The real steps (heavy libraries are imported only here) ---------------------------------

def remove_outputs(doc: dict, milvus, collection: str, parser: str = "llamaparse") -> None:
    """When deleting a document: delete everything it made (search chunks, numbers, parse and chunk files, the uploaded PDF).

    The LlamaParse cache (sha256) stays: uploading the same file again is processed at no cost.
    """
    import extract
    import storage
    from registry import DATA

    if milvus is not None and milvus.has_collection(collection):
        milvus.delete(collection, filter=f'doc_id == "{doc["doc_id"]}"')
    extract.replace_facts(doc["doc_id"], [])
    for folder in (DATA / "parsed" / doc["doc_id"], DATA / "chunks" / doc["doc_id"]):
        shutil.rmtree(folder, ignore_errors=True)
    if doc["file"].startswith("uploads/"):  # PDFs of built-in documents (sources.json) are never deleted
        conn = store.connect()
        try:
            shared = store.file_in_use(conn, doc["file"], doc["doc_id"])  # sample copies share the original's PDF
        finally:
            conn.close()
        if not shared:
            storage.delete(doc["file"])  # failing to delete (an open file on Windows) does not fail the whole delete


def find_exhibits(doc: dict, connect=store.connect) -> int | None:
    """Find the page where exhibits start and record it in the registry. Chunking splits body/exhibits with it (decision 014)."""
    import pymupdf

    from detect import exhibit_start_page
    from registry import pdf_path

    with pymupdf.open(pdf_path(doc)) as pdf:
        page = exhibit_start_page([p.get_text() for p in pdf])
    if page:
        conn = connect()
        try:
            store.update_metadata(conn, doc["doc_id"], exhibit_start_page=page)
        finally:
            conn.close()
    return page



def real_steps(embedder, milvus, collection: str, parser: str = "llamaparse", llm=None, model=None) -> dict:
    from chunk import chunk_document
    from index import replace_document
    from parse_llamaparse import convert, fetch
    from registry import DATA, parsed_dir

    import extract
    mapper = None
    if llm is not None:  # labels never seen before are asked of the LLM (accepted only if the arithmetic checks pass)
        from label_map import llm_mapper
        mapper = llm_mapper(llm, model)

    def parsing(doc: dict) -> None:
        if doc.get("exhibit_start_page") is None:  # an uploaded document: find where its exhibits start
            find_exhibits(doc)
        out = parsed_dir(doc, parser)
        out.mkdir(parents=True, exist_ok=True)
        cache = DATA / "cache" / parser / f"{doc['sha256']}.json"  # same content is paid for once, whatever the folder
        if cache.exists():
            shutil.copyfile(cache, out / "raw.json")
        else:
            fetch(doc, None)  # the paid step
            cache.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / "raw.json", cache)
        for old in out.glob("page_*.json"):  # so old pages do not mix in when reprocessing
            old.unlink()
        convert(doc)

    def chunking(doc: dict) -> None:
        chunk_document(doc, embedder.tokenizer, parser)

    def indexing(doc: dict) -> None:
        from registry import chunks_path
        chunks = extract.load_chunks(chunks_path(doc, parser))
        conn = store.connect()  # this thread's connection: writes progress only
        try:
            def progress(done: int, total: int) -> None:
                store.set_progress(conn, doc["doc_id"], done, total)
            progress(0, len(chunks))
            replace_document(milvus, collection, doc["doc_id"], chunks, embedder, on_progress=progress)
        finally:
            conn.close()

    def extracting(doc: dict) -> None:
        if doc["doc_type"] not in ("10-K", "10-Q"):
            return  # a proxy (DEF 14A) has no financial statements: questions only, no numbers (the dashboard is 10-K only)
        from registry import chunks_path
        chunks = extract.load_chunks(chunks_path(doc, parser))
        # fiscal_year: align the (calendar) year in the 10-Q header with the fiscal year (Lam's September 2026 quarter = FY2027)
        facts, errors, gaps = extract.extract_document(doc["doc_id"], chunks, mapper, fiscal_year=doc["fiscal_year"])
        if errors:
            # Numbers that fail the arithmetic check are not stored: a warning beats the dashboard drawing a wrong waterfall
            extract.replace_facts(doc["doc_id"], [])
            raise NumbersNeedReview(f"{len(errors)} check(s) failed, e.g. {errors[0]}")
        extract.replace_facts(doc["doc_id"], facts)
        if gaps:  # the numbers present are right, so store them and report what is missing (a silent gap becomes a warning)
            raise NumbersNeedReview("; ".join(gaps))

    return {"parsing": parsing, "chunking": chunking, "indexing": indexing, "extracting": extracting}