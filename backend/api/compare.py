"""Company comparison questions: connects the agent (Phase 10-3) to the screen. Progress streams live (Phase 10-5, decision 047).

    POST /compare/stream   {question, company_ids}   -> text/event-stream

SSE (Server-Sent Events): the server sends several events over one connection. One event = 'data: {json}\\n\\n'.
    {"type": "start", "companies": [...]}
    {"type": "thinking", ...}  {"type": "tool_started", ...}  {"type": "tool_done", ...}   (sent by loop.run_agent)
    {"type": "answer", "answer": {...}}   last: the answer after code checks + sources for the screen
    {"type": "error", "message": "..."}   failure

Answer text is not streamed, because it must be shown only after the number and citation checks.

Companies are picked on screen (checkboxes). The agent sees only those: the tools' company enum contains nothing else.
"""

import json
import queue
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from auth_api import check_quota, count_usage, current_user  # noqa: E402

COMPANY_ID = r"^[a-z0-9][a-z0-9-]{1,31}$"
MAX_COMPANIES = 5
router = APIRouter()
# Set by main.py: a function returning the server's Deps. Tests set a fake
STATE: dict = {"deps": None, "run_agent": None, "context": None, "chunk_view": None, "save": None}


class CompareIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    company_ids: list[str] = Field(min_length=1, max_length=MAX_COMPANIES)


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str, ensure_ascii=False)}\n\n"


def doc_label_of(deps, doc_id: str) -> str:
    from registry import doc_label
    doc = next((d for d in deps.registry if d["doc_id"] == doc_id), None)
    return doc_label(doc) if doc else doc_id


def numbers_by_chunk(results: list[dict]) -> dict[str, list[str]]:
    """For each chunk in the tool results, the numbers that came from it (as written in the PDF: '2,348', '7.57').

    The number in a sentence citing 'net margin 24.7%' (24.7) is not in the PDF. Its inputs (net income 2,348, revenue 122,687)
    are in that chunk: highlighting the rows with those numbers shows where it was calculated from (same idea as the dashboard's fact_source).
    """
    from summary import pdf_text

    found: dict[str, list[str]] = {}

    def visit(value, unit):
        if isinstance(value, list):
            for v in value:
                visit(v, unit)
        elif isinstance(value, dict):
            unit = value.get("unit") if isinstance(value.get("unit"), str) else unit
            if value.get("chunk_id"):
                for key in ("value", "prior", "current"):
                    v = value.get(key)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and v and unit != "percent":
                        found.setdefault(value["chunk_id"], []).append(pdf_text(v, unit or ""))
            for v in value.values():
                if isinstance(v, (dict, list)):
                    visit(v, unit)

    for r in results:
        visit(r, None)
    return {cid: list(dict.fromkeys(nums)) for cid, nums in found.items()}


def build_views(out: dict, deps, chunk_view: Callable, numbers: dict[str, list[str]] | None = None) -> dict:
    """Citation id -> the source the screen opens. Same shape as /ask's sources, plus two kinds.

    - chunk: that part of the PDF (highlighted with the numbers of the sentences citing it)
    - '<doc_id>:document': the cover page (source of period end and fiscal year)
    - 'registry': the list of companies in this app (source for 'Marathon is not here'). No PDF
    """
    cited: dict[str, list[str]] = {}
    for s in out["sentences"]:
        for cid in s["citations"]:
            cited.setdefault(cid, []).append(s["text"])
    chunk_ids = [c for c in cited if c != "registry" and not c.endswith(":document")]
    rows = {r["chunk_id"]: r for r in deps.milvus.get(deps.collection, ids=chunk_ids,
                                                      output_fields=["text", "page", "heading", "locations",
                                                                     "doc_id", "doc_label"])} if chunk_ids else {}
    views = {}
    for cid, texts in cited.items():
        if cid == "registry":
            views[cid] = {"kind": "registry", "doc_id": "", "label": "Companies in this app", "page": 0,
                          "heading": "", "highlights": []}
        elif cid.endswith(":document"):
            doc_id = cid.removesuffix(":document")
            views[cid] = {"kind": "document", "doc_id": doc_id, "label": f"{doc_label_of(deps, doc_id)} cover",
                          "page": 1, "heading": "Cover page", "highlights": []}
        elif cid in rows:
            # Numbers to highlight: numbers written in sentences + numbers the tools read from this chunk (inputs of computed metrics)
            views[cid] = chunk_view(rows[cid], " ".join(texts + (numbers or {}).get(cid, [])), deps)
        # Any other id was already reported in problems by the loop's citation check
    return views


def check_companies(deps, company_ids: list[str], user: dict | None = None) -> list[str]:
    """Every picked company is a folder this user can see and has processed documents.

    A company the user cannot see (another user's private folder) gets the same answer as 'no documents': not even its existence is revealed."""
    ids = list(dict.fromkeys(company_ids))
    ready = {d["company_id"] for d in deps.registry}
    if user is not None:
        from contextlib import closing

        import access
        import store
        with closing(store.connect()) as conn:
            ready &= access.readable_company_ids(conn, user)
    unknown = [c for c in ids if c not in ready]
    if unknown:
        raise HTTPException(400, f"no ready documents for: {', '.join(unknown)}")
    return ids


def events(question: str, company_ids: list[str], deps, user: dict | None = None):
    """Run the agent on another thread and stream the events it sends, in order."""
    run_agent, context, chunk_view = STATE["run_agent"], STATE["context"], STATE["chunk_view"]
    q: queue.Queue = queue.Queue()
    done = object()

    def work():
        try:
            ctx = context(deps, company_ids)
            out = run_agent(question, ctx, deps.llm, deps.model, on_event=q.put)
            results = out.pop("results", [])  # raw tool results are large: the screen gets the answer, sources and trace only
            out["sources"] = build_views(out, deps, chunk_view, numbers_by_chunk(results))
            out["company_ids"] = company_ids
            if user is not None:
                count_usage(user, "question")  # counted only when an answer comes back (same quota as Ask)
            if STATE.get("save"):  # answer history (Phase 10-7): exactly what was sent
                out["answer_id"] = STATE["save"]("compare", company_ids, question, out, user and user["id"])
            q.put({"type": "answer", "answer": out})
        except Exception as e:  # noqa: BLE001 - whatever the error, tell the screen and close the connection
            from upstream import user_message
            q.put({"type": "error", "message": user_message(e)})  # OpenAI errors become readable sentences
        finally:
            q.put(done)

    threading.Thread(target=work, daemon=True, name="compare-agent").start()
    yield sse({"type": "start", "companies": company_ids})
    while (event := q.get()) is not done:
        yield sse(event)


@router.post("/compare/stream")
def compare_stream(body: CompareIn, user: dict = Depends(current_user)):
    deps = STATE["deps"]() if callable(STATE["deps"]) else STATE["deps"]
    if deps is None:
        raise HTTPException(503, "server is starting")
    company_ids = check_companies(deps, body.company_ids, user)
    from relevance import off_topic, refusal
    blocked, score = off_topic(body.question, deps, company_ids)
    if blocked:  # off-topic question: do not start the agent (rag/relevance.py)
        print(f"[off-topic] user {user['id']} companies {company_ids} score {score:.3f}: {body.question[:120]!r}")
        names = {d["company_id"]: d.get("company") or d["company_id"] for d in deps.registry}
        raise HTTPException(422, refusal([names.get(c, c) for c in company_ids], score))
    check_quota(user, "question")  # before starting the agent (LLM)
    # X-Accel-Buffering: tells proxies (nginx, etc.) to send events immediately instead of buffering (needed on AWS)
    return StreamingResponse(events(body.question.strip(), company_ids, deps, user),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def configure(get_deps: Callable) -> None:
    """Called by main.py at server start: the real agent, real data, real highlights."""
    from history import save
    from loop import real_context, run_agent
    from service import source_view

    STATE.update({
        "deps": get_deps,
        "run_agent": run_agent,
        "context": lambda deps, ids: real_context(deps.registry, deps=deps, company_ids=ids),
        "chunk_view": lambda row, text, deps: source_view({"chunk_id": row["chunk_id"], **row}, text, deps),
        "save": lambda kind, ids, question, out, user_id: save(kind, ids, question, out, user_id=user_id),
    })