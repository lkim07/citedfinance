"""FastAPI server (Phase 8).

    uv run --project backend --env-file .env uvicorn main:app --app-dir backend/api --reload

Endpoints:
    GET  /health              server and collection status
    GET  /docs/list           registered documents (avoids /docs, which is FastAPI's API docs page)
    GET  /docs/{doc_id}/pdf   the PDF file (opened by the viewer)
    GET  /reports/{doc_id}/summary   key metrics + net income waterfall (number tables, no LLM)
    POST /ask                 question -> answer + sources + highlights
    POST /samples/restore     restore deleted samples (decision 060)
    Company folders, uploads, processing status, feedback: uploads.py (Phase 9)
"""

import os
import sys
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "rag"), str(ROOT / "ingest"), str(ROOT / "numbers")]
import access  # noqa: E402
import auth_api  # noqa: E402
from auth_api import check_quota, count_usage, current_user  # noqa: E402
import uploads  # noqa: E402
import upstream  # noqa: E402
import compare  # noqa: E402
import history  # noqa: E402
from service import Deps, ask, report_summary  # noqa: E402

COLLECTION = os.environ.get("COLLECTION", "docs_v3")
STATE: dict = {}


def build_deps() -> Deps:
    """Build the heavy things (embedding model, Milvus, OpenAI client) once."""
    from answer import DB_PATH, missing_docs
    from index import ensure_collection
    from openai import OpenAI
    from pymilvus import MilvusClient
    from router import load_docs
    from embedder import load_embedder

    milvus = MilvusClient(DB_PATH)
    ensure_collection(milvus, COLLECTION)  # new server (empty data/): create an empty collection if missing (11-4)
    milvus.load_collection(COLLECTION)
    registry = load_docs()
    if missing := missing_docs(milvus, COLLECTION, registry):
        registry = heal_missing(missing, registry)
    model = os.environ["OPENAI_MODEL"]
    return Deps(embedder=load_embedder(), milvus=milvus, llm=OpenAI(), model=model,
                router_model=os.environ.get("ROUTER_MODEL") or model, collection=COLLECTION, registry=registry)


def heal_missing(missing: list[str], registry: list[dict]) -> list[dict]:
    """Documents the registry (SQLite) calls ready but whose chunks are missing from search (Milvus).

    A mismatch possible because the two stores cannot share one transaction (e.g. the server stopped after deleting chunks
    but before removing the document from the list). Uploaded documents are fixed by reprocessing from scratch: the pipeline is idempotent
    and parsing comes from cache. So instead of stopping the server, they go back in the queue (the worker picks them up at start).
    Built-in documents (sources.json) cannot be fixed that way, so the server stops and reports as before (decision 040).
    """
    import store
    from router import load_docs

    by_id = {d["doc_id"]: d for d in registry}
    built_in = [d for d in missing if not by_id[d]["file"].startswith("uploads/")]
    if built_in:
        raise RuntimeError(f"collection '{COLLECTION}' has no chunks for: {', '.join(built_in)}. "
                           "Rebuild it with backend/ingest/index.py.")
    conn = store.connect()
    try:
        for doc_id in missing:
            store.set_status(conn, doc_id, "uploaded",
                             warning="search data was missing at startup; processing again")
    finally:
        conn.close()
    print(f"[startup] no chunks in '{COLLECTION}' for {', '.join(missing)}: requeued for processing")
    return load_docs()  # left out of the question list until reprocessing finishes


def refresh_registry(doc_id: str | None = None) -> None:
    """When a document becomes ready, reload the registry so the router and document list see it right away."""
    from router import load_docs
    STATE["deps"].registry = load_docs()


def remove_document(doc: dict) -> None:
    """When the worker deletes a document. Close the PDF held open for highlights first (Windows cannot delete open files)."""
    from pipeline import remove_outputs
    deps = STATE["deps"]
    if pdf := deps.pdfs.pop(doc["doc_id"], None):
        pdf.close()
    remove_outputs(doc, deps.milvus, deps.collection)


def give_samples(user_id: int | None = None, mode: str = "new") -> list[str]:
    """Copy samples (samples.py). Without user_id, give every user the samples they have not received yet (at server start)."""
    import samples
    import store
    deps = STATE["deps"]
    with closing(store.connect()) as conn:
        if user_id is None:
            made = [d for docs in samples.give_everyone(conn, deps.milvus, deps.collection).values() for d in docs]
        else:
            made = samples.give(conn, deps.milvus, deps.collection, user_id, mode)
    if made:
        refresh_registry()
        print(f"[samples] copied {len(made)} sample document(s)", flush=True)
    return made


def build_worker():
    from pipeline import Worker, real_steps
    deps = STATE["deps"]
    w = Worker(real_steps(deps.embedder, deps.milvus, deps.collection, llm=deps.llm, model=deps.model),
               on_ready=refresh_registry)
    if orphans := w.start():
        print(f"requeued unfinished uploads: {', '.join(orphans)}")
    return w


@asynccontextmanager
async def lifespan(app: FastAPI):
    if STATE.get("deps") is None:  # tests put in fake Deps beforehand
        STATE["deps"] = build_deps()
        STATE["llm"] = upstream.check_openai(STATE["deps"].llm, STATE["deps"].model)  # report a dead key now
    if uploads.WORKER["worker"] is None:  # tests put in a fake worker beforehand
        uploads.WORKER["worker"] = build_worker()
        uploads.WORKER["on_change"] = refresh_registry
        if compare.STATE["run_agent"] is None:  # tests put in a fake beforehand
            compare.configure(lambda: STATE["deps"])
        auth_api.ON_SIGNUP.append(lambda uid: give_samples(uid))  # new users get copies of the samples
        try:
            give_samples()  # existing users, newly added samples (samples already received are not given again)
        except Exception as e:  # noqa: BLE001 - the server starts even without samples
            print(f"[samples] could not copy samples at startup: {e}", flush=True)
    yield
    for pdf in STATE["deps"].pdfs.values():
        pdf.close()


app = FastAPI(title="Evidence-Based Financial Report Analyst", lifespan=lifespan)
auth_api.install(app)  # sign-in API and Origin check (Phase 11-3). Everything except /health and UI files needs sign-in
upstream.install(app)  # OpenAI errors -> 503/504 with a readable sentence (not 500)
app.include_router(uploads.router)
app.include_router(compare.router)
app.include_router(history.router)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://localhost:5173"],
                   allow_methods=["*"], allow_headers=["*"])


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    k: int = Field(default=10, ge=1, le=20)
    route: str = Field(default="cascade", pattern="^(none|rule|cascade|llm)$")
    decompose: bool = True
    company_id: str = Field(default="amat", pattern=r"^[a-z0-9][a-z0-9-]{1,31}$")  # the screen picks the folder since 9-5


@app.post("/samples/restore")
def restore_samples(user: dict = Depends(current_user)):
    """Restore deleted sample documents. Documents the user uploaded are untouched. Admins see the originals directly."""
    if user.get("is_admin"):
        return {"restored": []}
    return {"restored": give_samples(user["id"], mode="restore")}


@app.get("/health")
def health():
    """Server status, no sign-in needed. llm: result of checking the OpenAI key and model at startup (details only in server logs)."""
    deps = STATE["deps"]
    return {"status": "ok", "collection": deps.collection, "documents": len(deps.registry),
            "llm": STATE.get("llm", "not checked")}


def readable(user: dict) -> set[str]:
    import store
    with closing(store.connect()) as conn:
        return access.readable_company_ids(conn, user)


def ready_doc(doc_id: str, user: dict) -> dict:
    """Documents ready for questions that this user can see. Another user's document is the same as a missing one (404)."""
    doc = next((d for d in STATE["deps"].registry if d["doc_id"] == doc_id), None)
    if doc is None or doc.get("company_id") not in readable(user):
        raise HTTPException(404, f"unknown document: {doc_id}")
    return doc


@app.get("/docs/list")
def list_docs(user: dict = Depends(current_user)):
    from registry import doc_label
    mine = readable(user)
    return [{"doc_id": d["doc_id"], "label": doc_label(d), "doc_type": d["doc_type"],
             "fiscal_year": d["fiscal_year"], "company_id": d.get("company_id")}
            for d in STATE["deps"].registry if d.get("company_id") in mine]


@app.get("/docs/{doc_id}/pdf")
def get_pdf(doc_id: str, user: dict = Depends(current_user)):
    import storage
    from registry import pdf_path
    doc = ready_doc(doc_id, user)
    if url := storage.url(doc["file"]):  # S3: the browser downloads straight from storage (not through the server)
        return RedirectResponse(url)
    return FileResponse(pdf_path(doc), media_type="application/pdf")


@app.get("/reports/{doc_id}/summary")
def get_summary(doc_id: str, user: dict = Depends(current_user)):
    doc = ready_doc(doc_id, user)
    if doc["doc_type"] != "10-K":
        raise HTTPException(400, "summaries need financial statements (10-K only)")
    try:
        return report_summary(doc_id, STATE["deps"])
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/ask")
def post_ask(req: AskRequest, user: dict = Depends(current_user)):
    # A sync function (def): FastAPI runs it on a thread, so the server does not block while waiting for the LLM
    if req.company_id not in readable(user):
        raise HTTPException(404, f"unknown folder: {req.company_id}")
    from relevance import off_topic, refusal
    blocked, score = off_topic(req.question, STATE["deps"], [req.company_id])
    if blocked:  # off-topic question: no router, search or LLM call. No quota used either
        # Logged so the threshold can be re-measured (a real question that got blocked shows up here)
        print(f"[off-topic] user {user['id']} company {req.company_id} score {score:.3f}: {req.question[:120]!r}")
        name = next((d.get("company") for d in STATE["deps"].registry if d.get("company_id") == req.company_id),
                    req.company_id)
        raise HTTPException(422, refusal([name], score))
    check_quota(user, "question")  # before calling the LLM
    try:
        result = ask(req.question, STATE["deps"], k=req.k, route=req.route, decompose=req.decompose,
                     company=req.company_id)
    except KeyError:
        raise  # a KeyError during computation is a bug: 500 rather than 404, with a traceback in the server log

    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    count_usage(user, "question")  # counted only when an answer comes back
    result["answer_id"] = history.save("ask", [req.company_id], req.question, result, user_id=user["id"])
    return result

# The same server serves the built UI (Phase 11-1). API routes are registered first, so /ask etc. are not shadowed
if (dist := os.environ.get("FRONTEND_DIST")) and Path(dist).is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")