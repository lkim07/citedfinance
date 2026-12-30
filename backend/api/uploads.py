"""Company folders, PDF upload, processing status, corrections and feedback (Phase 9-2, decision 034).

Every endpoint needs a signed-in user and checks folder access through access.py (Phase 11-3).

    GET   /companies                          folders, with document counts by status
    POST  /companies                          make a folder {company_id, name, ticker?}
    GET   /companies/{id}/documents           every document in the folder, any status
    POST  /companies/{id}/documents           upload a 10-K PDF -> 202 (processing) or 200 (already there)
    PATCH /companies/{id}                     rename a folder (the id stays)
    POST  /companies/{id}/share               admin: share a folder as a read-only sample, or take it back
    DELETE /companies/{id}                    delete a folder and the documents in it
    GET   /documents/{doc_id}                 status, error, warning
    PATCH /documents/{doc_id}                 rename (title only), or fix what the cover page detection got
                                              wrong (fiscal year, period end) -> process again
    DELETE /documents/{doc_id}                delete an uploaded document (or cancel its processing)
    POST  /documents/{doc_id}/move            put a document uploaded to the wrong folder into another one
    POST  /documents/{doc_id}/retry           process a failed (or finished) document again
    POST  /feedback                           "this is wrong" reports from the user
"""

import hashlib
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import storage
import store
from access import company_for, describe, document_for, listed, readable_company_ids
from auth_api import check_quota, count_usage, current_user
from detect import cover_text, detect_cover, fiscal_year_of, same_company

from paths import DATA  # noqa: E402 - paths live in one place (Phase 11-2)
MAX_BYTES = 50 * 1024 * 1024  # 50 MB: a 10-K is usually 1-5 MB
MAX_PAGES = 400
COMPANY_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")  # kept narrow because it goes into filter strings and file paths

MISMATCH = "company mismatch: "  # must match pipeline.KEEP_WARNINGS (warnings that survive reprocessing)
COVER_SAYS = re.compile(r"cover page says '(.*)', but this folder is ")


def mismatch_warning(cover_name: str, folder_name: str) -> str:
    return f"{MISMATCH}cover page says '{cover_name}', but this folder is '{folder_name}'"


def recheck_mismatch(conn, company_id: str, folder_name: str) -> None:
    """Renaming a folder re-judges the company mismatch warnings of its documents (beta feedback round 2).

    Compare the cover-page company name recorded in the warning with the new folder name: if they match, remove that warning; if not,
    rewrite it with the new name. Other warnings (arithmetic checks, etc.) stay.
    """
    for doc in store.list_documents(conn, company_id, status=None):
        parts = (doc.get("warning") or "").split("; ")
        kept = []
        for w in parts:
            m = COVER_SAYS.search(w) if w.startswith(MISMATCH) else None
            if m and same_company(m.group(1), folder_name):
                continue
            kept.append(mismatch_warning(m.group(1), folder_name) if m else w)
        new = "; ".join(w for w in kept if w) or None
        if new != doc.get("warning"):
            store.set_warning(conn, doc["doc_id"], new)
# Accepted documents: annual report, quarterly report, proxy statement. Short names used in doc_id (decisions 041, 048)
DOC_TYPES = {"10-K": "10k", "10-Q": "10q", "DEF 14A": "def14a"}
# Set by main.py at server start. Tests set a fake.
# The worker does deletes (decision 040): the API only marks 'deleting' and queues it.
# on_change(): reload the document list for questions (so a document being deleted leaves questions at once)
WORKER: dict = {"worker": None, "on_change": None}
router = APIRouter()


def db():
    return closing(store.connect())


def worker():
    if WORKER["worker"] is None:
        raise HTTPException(503, "upload worker is not running")
    return WORKER["worker"]


# --- Company folders ---------------------------------------------------------------------------

class CompanyIn(BaseModel):
    company_id: str = Field(pattern=COMPANY_ID.pattern)  # short name the user picks. The server prefixes 'u{user}-'
    name: str = Field(min_length=2, max_length=100)
    ticker: str | None = Field(default=None, max_length=10)


@router.get("/companies")
def list_companies(user: dict = Depends(current_user)):
    """My folders (including sample copies). Admins also see sample originals (access.listed, decision 060).
    With read_only, the screen hides the upload, rename and delete buttons."""
    with db() as conn:
        counts = {}
        for r in conn.execute("SELECT company_id, status, COUNT(*) n FROM documents GROUP BY company_id, status"):
            counts.setdefault(r["company_id"], {})[r["status"]] = r["n"]
        return [{**describe(c, user), "documents": counts.get(c["company_id"], {})}
                for c in store.list_companies(conn) if listed(c, user)]


@router.post("/companies", status_code=201)
def create_company(body: CompanyIn, user: dict = Depends(current_user)):
    """A new folder is its creator's private folder. The id gets a 'u{user}-' prefix, so two people who both want 'lrcx' do not collide
    (company_id is a key inside doc_id, chunk ids, search filters and file paths, so it must differ per person)."""
    company_id = f"u{user['id']}-{body.company_id}"
    if not COMPANY_ID.match(company_id):
        raise HTTPException(422, "folder id is too long")
    with db() as conn:
        if store.get_company(conn, company_id):
            raise HTTPException(409, f"you already have a folder '{body.company_id}'")
        store.add_company(conn, company_id, body.name, body.ticker, owner_id=user["id"])
        return describe(store.get_company(conn, company_id), user)


class ShareIn(BaseModel):
    shared: bool


@router.post("/companies/{company_id}/share")
def share_company(company_id: str, body: ShareIn, user: dict = Depends(current_user)):
    """Admins only: turn my folder into a shared sample (read-only for everyone), or a shared sample back into my private folder."""
    if not user.get("is_admin"):
        raise HTTPException(403, "only the admin can share sample folders")
    with db() as conn:
        company_for(conn, user, company_id, write=True)  # another user's private folder does not exist, even for admins
        store.set_owner(conn, company_id, None if body.shared else user["id"])
        company = store.get_company(conn, company_id)
    changed()
    return describe(company, user)


class CompanyRename(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    ticker: str | None = Field(default=None, max_length=10)


@router.patch("/companies/{company_id}")
def rename_company(company_id: str, body: CompanyRename, user: dict = Depends(current_user)):
    """Only the name changes. company_id (the folder key) is in every chunk and filter, so it stays."""
    with db() as conn:
        company_for(conn, user, company_id, write=True)
        store.rename_company(conn, company_id, body.name.strip(), (body.ticker or "").strip().upper() or None)
        recheck_mismatch(conn, company_id, body.name.strip())
        return describe(store.get_company(conn, company_id), user)


def is_built_in(doc: dict) -> bool:
    """An original document loaded from sources.json (its PDF is outside uploads/). Not its copies (sample_of)."""
    return not doc["file"].startswith("uploads/") and not doc.get("sample_of")


def request_delete(conn, doc: dict) -> None:
    """Delete request (cancel if processing): mark it and hand it to the worker. The worker checks between steps, stops, then deletes."""
    if is_built_in(doc):
        # The eval golden sets depend on built-in (original) documents: they cannot be deleted from the screen. Users' copies can
        raise HTTPException(403, "built-in sample documents cannot be deleted")
    if doc["status"] != "deleting":
        store.mark_deleting(conn, doc["doc_id"])
        worker().submit(doc["doc_id"])  # a document being processed sees this mark and stops; this job ends as 'nothing to do'


def changed() -> None:
    if WORKER["on_change"]:
        WORKER["on_change"]()


@router.delete("/companies/{company_id}", status_code=202)
def delete_company(company_id: str, user: dict = Depends(current_user)):
    """An empty folder goes at once; with documents, the worker deletes them all and then the folder."""
    with db() as conn:
        company_for(conn, user, company_id, write=True)
        docs = store.list_documents(conn, company_id=company_id, status=None)
        if not docs:
            store.delete_company(conn, company_id)
            return JSONResponse({"deleted": company_id}, status_code=200)
        if any(is_built_in(d) for d in docs):
            raise HTTPException(403, "this folder has built-in sample documents and cannot be deleted")
        store.mark_company_deleting(conn, company_id)
        for d in docs:
            request_delete(conn, d)
    changed()
    return {"deleting": company_id, "documents": [d["doc_id"] for d in docs]}


@router.get("/companies/{company_id}/documents")
def company_documents(company_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        company_for(conn, user, company_id)
        return store.list_documents(conn, company_id=company_id, status=None)


# --- Upload ------------------------------------------------------------------------------

def save_upload(file: UploadFile) -> tuple[Path, str]:
    """Receive into a temp file while counting bytes, computing sha256 as well. Checking size after reading it all is too late."""
    tmp_dir = DATA / "uploads" / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    with tempfile.NamedTemporaryFile(dir=tmp_dir, suffix=".pdf", delete=False) as out:
        while block := file.file.read(1024 * 1024):
            size += len(block)
            if size > MAX_BYTES:
                out.close()
                Path(out.name).unlink(missing_ok=True)
                raise HTTPException(413, f"file is larger than {MAX_BYTES // (1024 * 1024)} MB")
            digest.update(block)
            out.write(block)
    return Path(out.name), digest.hexdigest()


def read_cover(path: Path) -> dict:
    import pymupdf

    if path.read_bytes()[:5] != b"%PDF-":  # judge by content, not by extension
        raise HTTPException(400, "not a PDF file")
    try:
        with pymupdf.open(path) as pdf:
            if pdf.page_count > MAX_PAGES:
                raise HTTPException(400, f"too many pages ({pdf.page_count} > {MAX_PAGES})")
            return detect_cover(cover_text(pdf))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - a broken PDF
        raise HTTPException(400, f"could not open the PDF: {e}") from e


@router.post("/companies/{company_id}/documents", status_code=202)
def upload_document(company_id: str, file: UploadFile = File(...),
                    fiscal_year: int | None = Form(default=None, ge=1990, le=2100),
                    period_end: str | None = Form(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                    user: dict = Depends(current_user)):
    """Read company, document type and fiscal year from the cover page. Values sent with the form win (in case reading fails)."""
    with db() as conn:
        company = company_for(conn, user, company_id, write=True)  # before receiving the file: never read it for someone else's folder
    if company.get("deleting"):
        raise HTTPException(409, "this folder is being deleted")
    check_quota(user, "upload")  # before receiving the file (re-uploading the same file is blocked too at the limit: simplicity first)

    tmp, sha = save_upload(file)
    try:
        cover = read_cover(tmp)
        if fiscal_year:
            cover["fiscal_year"] = fiscal_year
        if period_end:
            cover["period_end"] = period_end
        doc_type = cover["doc_type"]
        if doc_type not in DOC_TYPES:
            # Amended filings (10-K/A, 10-Q/A) hold only part of the original
            raise HTTPException(400, f"this kind of filing is not supported yet: {doc_type or 'unknown form'}. "
                                     "Upload an annual report (10-K), a quarterly report (10-Q) "
                                     "or a proxy statement (DEF 14A).")
        if doc_type == "10-Q":
            if not cover["period_end"]:
                raise HTTPException(422, {"message": "could not read the quarter end date from the cover page; "
                                                     "send period_end (YYYY-MM-DD) as a form field", "detected": cover})
            if not fiscal_year:  # no value from the user: use the period end of the company's 10-K
                with db() as conn:
                    cover["fiscal_year"] = fiscal_year_of(cover["period_end"], fiscal_year_end(conn, company_id))
        if not cover["fiscal_year"]:
            # A proxy cover has no 'fiscal year ended': the user decides which fiscal year it covers
            hint = (" (for a proxy: the fiscal year it reports on, e.g. 2025 for the 2026 annual meeting)"
                    if doc_type == "DEF 14A" else "")
            raise HTTPException(422, {"message": "could not read the fiscal year from the cover page; "
                                                 f"send fiscal_year as a form field{hint}", "detected": cover})

        doc_id = make_doc_id(company_id, doc_type, cover["fiscal_year"], cover["period_end"])
        doc = {"doc_id": doc_id, "company_id": company_id, "doc_type": doc_type,
               "fiscal_year": cover["fiscal_year"], "period_end": cover["period_end"],
               "file": f"uploads/{company_id}/{doc_id}.pdf", "sha256": sha}
        with db() as conn:
            try:
                saved, created = store.add_document(conn, doc)
            except sqlite3.IntegrityError as e:
                raise HTTPException(409, f"this folder already has a different {doc_type} for the same period "
                                         f"({doc_id}). Delete it first or correct the date.") from e
            if not created:  # same file in the same folder: return the existing document without reprocessing
                return JSONResponse({"document": saved, "created": False, "detected": cover}, status_code=200)
            if not same_company(cover["company_name"], company["name"]):
                store.set_status(conn, doc_id, "uploaded",
                                 warning=mismatch_warning(cover["company_name"], company["name"]))
            saved = store.get_document(conn, doc_id)

        storage.put(doc["file"], tmp)  # temp file (server disk) -> storage (Phase 11-2b)
        count_usage(user, "upload")  # only new documents count (the same file already returned above)
        worker().submit(doc_id)
        return {"document": saved, "created": True, "detected": cover}
    finally:
        tmp.unlink(missing_ok=True)  # already gone if it was moved


def make_doc_id(company_id: str, doc_type: str, fiscal_year: int, period_end: str | None) -> str:
    """'vlo-10k-fy2025', 'vlo-10q-2026-09-30'.

    A fiscal year has three 10-Qs: with 'vlo-10q-fy2026', Q2 and Q3 would get the same id.
    So use the period end. The quarter number (q3) is not on the cover and must be computed, since fiscal years differ by company.
    """
    if doc_type == "10-Q":
        return f"{company_id}-10q-{period_end}"
    return f"{company_id}-{DOC_TYPES[doc_type]}-fy{fiscal_year}"


def fiscal_year_end(conn, company_id: str) -> str | None:
    """The period end of the company's latest 10-K (when its fiscal year ends)."""
    row = conn.execute("SELECT period_end FROM documents WHERE company_id = ? AND doc_type = '10-K'"
                       " AND period_end IS NOT NULL ORDER BY period_end DESC LIMIT 1", (company_id,)).fetchone()
    return row["period_end"] if row else None


# --- Status, corrections, reprocessing ---------------------------------------------------------------

@router.get("/documents/{doc_id}")
def document_status(doc_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        return document_for(conn, user, doc_id)


class MetadataIn(BaseModel):
    title: str | None = Field(default=None, max_length=80)  # display name. "" restores the default name
    fiscal_year: int | None = Field(default=None, ge=1990, le=2100)
    period_end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    note: str = Field(default="", max_length=500)


@router.patch("/documents/{doc_id}")
def correct_metadata(doc_id: str, body: MetadataIn, user: dict = Depends(current_user)):
    """Rename: done at once. When the cover was read wrong (year, period): record the correction as feedback and reprocess."""
    changes = body.model_dump(exclude_none=True, exclude={"note", "title"})
    if body.title is not None:
        with db() as conn:
            document_for(conn, user, doc_id, write=True)
            store.rename_document(conn, doc_id, body.title.strip())
            if not changes:
                return store.get_document(conn, doc_id)
    if not changes:
        raise HTTPException(400, "nothing to change")
    with db() as conn:
        doc = document_for(conn, user, doc_id, write=True)
        if doc["status"] not in ("ready", "failed"):
            raise HTTPException(409, f"document is still processing ({doc['status']})")
        before = {k: doc[k] for k in changes}
        store.update_metadata(conn, doc_id, **changes)
        store.add_feedback(conn, "metadata", body.note or "cover page detection corrected", doc_id,
                           {"before": before, "after": changes}, user_id=user["id"])
        store.set_status(conn, doc_id, "uploaded", warning=doc["warning"])
    worker().submit(doc_id)  # the label ('FY2025 10-K') is inside the chunks, so reprocess. Parsing comes from cache
    return JSONResponse({"doc_id": doc_id, "status": "uploaded", "changed": changes}, status_code=202)


@router.delete("/documents/{doc_id}", status_code=202)
def delete_document(doc_id: str, user: dict = Depends(current_user)):
    """Delete an uploaded document and everything made from it. While processing it means cancel: the worker finishes the current step and stops.

    Why the API does not delete directly: a worker mid-processing could re-insert the chunks just deleted, and a failed delete
    leaves a document that is 'ready with no chunks' (it really happened: Windows could not delete an open PDF and it stopped halfway).
    Putting everything that touches Milvus and files in one worker prevents both (decision 040).
    """
    with db() as conn:
        request_delete(conn, document_for(conn, user, doc_id, write=True))
    changed()
    return {"doc_id": doc_id, "status": "deleting"}


@router.post("/documents/{doc_id}/retry", status_code=202)
def retry(doc_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        doc = document_for(conn, user, doc_id, write=True)
        if doc["status"] not in ("failed", "ready"):  # ready allowed too: rerun after fixing extraction rules
            raise HTTPException(409, f"document is still processing ({doc['status']})")
        store.set_status(conn, doc_id, "uploaded", warning=doc["warning"])
    worker().submit(doc_id)
    return {"doc_id": doc_id, "status": "uploaded"}


class MoveIn(BaseModel):
    company_id: str = Field(pattern=COMPANY_ID.pattern)


@router.post("/documents/{doc_id}/move", status_code=202)
def move_document(doc_id: str, body: MoveIn, user: dict = Depends(current_user)):
    """Move a document uploaded to the wrong folder = create and process it as a new document in the new folder, then delete the old one once ready.

    The order matters: if processing fails in the new folder, the old document must still be there. So the old document is
    deleted by the worker right after it makes the new one ready (documents.replaces). Until then the old one can be asked about.

    Why not just change company_id: the old folder is inside doc_id ('lrcx-10k-fy2025'), chunk ids, Milvus's company_id field,
    the number tables and file paths. Miss one and the company boundary breaks (decision 036).
    Reprocessing is an already trusted path (an idempotent pipeline), and parsing is cached by sha256, so it costs nothing.
    """
    target = body.company_id
    with db() as conn:
        doc = document_for(conn, user, doc_id, write=True)
        company = company_for(conn, user, target, write=True)  # the destination must also be a folder I can write
        if target == doc["company_id"]:
            raise HTTPException(400, "the document is already in this folder")
        if doc["status"] not in ("ready", "failed"):
            raise HTTPException(409, f"document is still processing ({doc['status']})")
        if not doc["file"].startswith("uploads/"):
            raise HTTPException(403, "built-in sample documents cannot be moved")
        if company.get("deleting"):
            raise HTTPException(409, "that folder is being deleted")
        if pending := store.moving_to(conn, doc_id):
            raise HTTPException(409, f"this document is already being moved ({pending})")

        new_id = make_doc_id(target, doc["doc_type"], doc["fiscal_year"], doc["period_end"])
        new = {**doc, "doc_id": new_id, "company_id": target, "file": f"uploads/{target}/{new_id}.pdf"}
        # Check for conflicts before touching files: copying first would overwrite a same-named PDF already in that folder
        same_file = conn.execute("SELECT 1 FROM documents WHERE company_id = ? AND sha256 = ?",
                                 (target, doc["sha256"])).fetchone()
        if store.get_document(conn, new_id) or same_file:
            raise HTTPException(409, f"'{company['name']}' already has a FY{doc['fiscal_year']} {doc['doc_type']} "
                                     "(or this same file)")
        storage.copy(doc["file"], new["file"])  # copy first: if the new document cannot be created, the old one stays
        try:
            store.add_document(conn, new)  # status uploaded
        except sqlite3.IntegrityError as e:  # another request took the same slot meanwhile
            storage.delete(new["file"])
            raise HTTPException(409, f"'{company['name']}' already has a FY{doc['fiscal_year']} {doc['doc_type']}") from e
        store.set_replaces(conn, new_id, doc_id)
        if doc.get("title"):
            store.rename_document(conn, new_id, doc["title"])
        cover = read_cover(storage.local_path(new["file"]))
        if not same_company(cover["company_name"], company["name"]):  # warn again if the destination does not match either
            store.set_status(conn, new_id, "uploaded", warning=mismatch_warning(cover["company_name"], company["name"]))
        # Recording which folders people upload to by mistake lets us suggest folders from the cover later
        store.add_feedback(conn, "metadata", "document moved to another folder", new_id,
                           {"from": doc["company_id"], "to": target, "old_doc_id": doc_id}, user_id=user["id"])

    worker().submit(new_id)  # the worker deletes the old document when this one becomes ready
    changed()
    return {"doc_id": new_id, "company_id": target, "status": "uploaded", "moved_from": doc_id}


# --- Feedback ------------------------------------------------------------------------------

class FeedbackIn(BaseModel):
    kind: str = Field(pattern="^(metadata|answer|number|other)$")
    message: str = Field(min_length=3, max_length=2000)
    doc_id: str | None = None
    context: dict = Field(default_factory=dict)  # question, answer sentence, which number was wrong


@router.post("/feedback", status_code=201)
def post_feedback(body: FeedbackIn, user: dict = Depends(current_user)):
    with db() as conn:
        if body.doc_id:
            document_for(conn, user, body.doc_id)
        return {"id": store.add_feedback(conn, body.kind, body.message, body.doc_id, body.context, user_id=user["id"])}