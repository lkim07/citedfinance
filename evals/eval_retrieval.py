"""Retrieval evaluation on the golden set: recall@k by page and by quote.

Usage:
    uv run --project backend python evals/eval_retrieval.py --collection docs_v2_2 --body-only
    ... --k 5 --prefix --body-only --note "bge query prefix"
    ... --route rule --k 10 --decompose --coverage 0.8 --note "bridge decomposition"

Metrics (unanswerable questions are skipped):
- page recall@k:  share of gold evidence items whose page (or an alternative's page) is in the top-k
- quote recall@k: share of gold evidence items whose quote (or an alternative's quote) is in the top-k
An evidence item may list `alternatives`: the same fact stated elsewhere in the report.
- gold rank:      where the chunk containing each quote ranks among ALL chunks (diagnosis)

Every run appends one row to evals/results.md so experiments can be compared later.
"""

import argparse
import datetime
import json
import re
from pathlib import Path

import sys

from pymilvus import MilvusClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "rag"))
from router import load_docs  # noqa: E402
from classify import route_question  # noqa: E402
from decompose import merge_seats, plan  # noqa: E402
from textnorm import norm  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "ingest"))
from embedder import backend_name, load_embedder  # noqa: E402

DB_PATH = "data/milvus.db"
BGE_PREFIX = "Represent this sentence for searching relevant passages: "
GOLDEN = Path("evals/golden.jsonl")


def golden_path(company: str) -> Path:
    """Each company has its own golden file. AMAT uses golden.jsonl, the one used from the start."""
    return GOLDEN if company == "amat" else Path(f"evals/golden_{company}.jsonl")
FIELDS = ["page", "heading", "locations", "doc_id", "doc_label"]
LLM = {"client": None, "model": None}  # filled only with --route cascade|llm
RESULTS = Path("evals/results.md")
DEFAULT_DOC = "amat-10k-fy2025"  # evidence without doc belongs to the first document (FY2025 10-K)


def doc_of(evidence: dict) -> str:
    return evidence.get("doc", DEFAULT_DOC)


def hit_id(hit: dict) -> str:
    """The primary key of a search result. Depending on the pymilvus version it comes as 'id' or the field name ('chunk_id')."""
    return hit.get("id", hit.get("chunk_id"))


def chunk_pages(entity: dict) -> set[tuple[str, int]]:
    """Every (document, page) a chunk spans. With several documents, the page number alone cannot tell them apart."""
    return {(entity["doc_id"], loc["page"]) for loc in entity["locations"]}


def evaluate(args) -> None:
    golden = [json.loads(line) for line in golden_path(args.company).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    questions = [q for q in golden if q["type"] != "unanswerable"]

    model = load_embedder()  # EMBED_BACKEND: must match the backend used for indexing
    client = MilvusClient(DB_PATH)
    if not client.has_collection(args.collection):
        raise SystemExit(f"collection '{args.collection}' not found. available: {client.list_collections()}")
    client.load_collection(args.collection)  # a freshly opened DB is in released state, so load it first
    total = client.get_collection_stats(args.collection)["row_count"]

    # All chunk text: used to tell "the quote is in no chunk" (a parsing/normalization problem)
    # from "it is there but was not found" (a retrieval problem)
    all_chunks = client.query(args.collection, filter="", output_fields=["text", "doc_id"], limit=total)
    all_text = {c["chunk_id"]: (c["doc_id"], norm(c["text"])) for c in all_chunks}

    texts = [(BGE_PREFIX if args.prefix else "") + q["question"] for q in questions]
    vectors = model.encode(texts, normalize_embeddings=True)

    registry = load_docs(args.company)  # evaluate one company at a time: the router stops when companies mix (decision 036)
    # Short names for output: "K25" for a 10-K, "PX26" for a proxy (proxies also have fiscal_year 2025, so the year alone cannot tell them apart)
    short = {d["doc_id"]: ("PX" + d["doc_id"][-2:] if d["doc_type"] == "DEF 14A" else f"K{d['fiscal_year'] % 100}")
             for d in registry}
    decomposed_ids = set()
    route_covered, route_extra = 0, 0  # router accuracy: did it pick every gold document, and how many needless ones
    page_scores, quote_scores, lines = [], [], []
    for q, vec in zip(questions, vectors):
        docs = question_docs(q, args, registry)
        needed = {doc_of(o) for ev in q["evidence"] for o in [ev, *ev.get("alternatives", [])]}
        if docs:
            # For each piece of evidence, picking the document of the original location or of any alternative is enough
            route_covered += all(any(doc_of(o) in docs for o in [ev, *ev.get("alternatives", [])])
                                 for ev in q["evidence"])
            route_extra += len(set(docs) - needed)
        # For rank diagnosis, fetch everything in order rather than just the top k
        hits = client.search(
            args.collection,
            data=[vec.tolist()],
            limit=total,
            output_fields=FIELDS,
            filter=search_filter(args, docs),
        )[0]
        top = hits[: args.k]
        p = plan(q["question"], registry, args.coverage) if args.decompose else None
        if p:
            # Search driver_k more for each driver query, merge, and keep only k (k = chunks passed to the LLM)
            driver_vecs = model.encode([d["query"] for d in p["drivers"]], normalize_embeddings=True)
            per_driver = [
                client.search(args.collection, data=[v.tolist()], limit=args.driver_k,
                              output_fields=FIELDS, filter=search_filter(args, docs))[0]
                for v in driver_vecs
            ]
            # Fixed seats: fetch the chunks the bridge numbers came from by id, without search
            fixed = [] if args.no_statement_seat else [
                {"id": r["chunk_id"], "entity": r}
                for r in client.get(args.collection, ids=p["statement_chunks"], output_fields=FIELDS)
            ]
            top = merge_seats(hits, per_driver, budget=args.k, key=hit_id,
                              fixed=fixed, keep_original=args.keep_original)
            decomposed_ids.add(q["id"])
        top_ids = [hit_id(h) for h in top]

        top_pages = set().union(*(chunk_pages(h["entity"]) for h in top))

        page_hits, quote_hits, details = 0, 0, []
        for ev in q["evidence"]:
            # The same fact can be in several places: the original location or any alternative is enough
            options = [ev, *ev.get("alternatives", [])]
            page_hits += any((doc_of(opt), opt["page"]) in top_pages for opt in options)

            # Even with the same quote, a chunk from a different document does not count
            owners = {cid for opt in options for cid, (d, t) in all_text.items()
                      if d == doc_of(opt) and norm(opt["quote"]) in t}
            if not owners:
                details.append(f"    - p{ev['page']} NOT IN INDEX: {ev['quote']!r}")
                continue
            # Success if within the k passed. The mark shows the position in the passed list, or the rank in the original question's search if absent
            in_top = [(i + 1, h) for i, h in enumerate(top) if hit_id(h) in owners]
            if in_top:
                slot, best = in_top[0]
                quote_hits += 1
                details.append(f"    + {best['entity']['doc_label']} p{best['entity']['page']} slot {slot}: {ev['quote']!r}")
                continue
            ranked = [(i + 1, h) for i, h in enumerate(hits) if hit_id(h) in owners]
            rank, best = ranked[0] if ranked else (None, None)
            where = f"{best['entity']['doc_label']} p{best['entity']['page']}" if best else f"p{ev['page']}"
            details.append(f"    - {where} rank {rank}: {ev['quote']!r}")
        page_recall = page_hits / len(q["evidence"])
        quote_recall = quote_hits / len(q["evidence"])

        page_scores.append(page_recall)
        quote_scores.append(quote_recall)

        retrieved = ", ".join(f"{short[h['entity']['doc_id']]}:p{h['entity']['page']}" for h in top)
        routed = ",".join(short[d] for d in docs) if docs else "all"
        if p:
            routed += " | decompose " + ",".join(d["item"] for d in p["drivers"])
        lines.append(f"{q['id']} [{q['type']}] docs {routed} | page {page_recall:.2f} | quote {quote_recall:.2f} | top{args.k}: {retrieved}")
        lines.extend(details)

    mean_page = sum(page_scores) / len(page_scores)
    mean_quote = sum(quote_scores) / len(quote_scores)

    print("\n".join(lines))
    print(f"\n{args.collection}  k={args.k}  body_only={args.body_only}  docs={args.doc or 'per route'}  route={args.route}"
          f"  decompose={args.decompose}  n={len(questions)}")
    print(f"page recall@{args.k}:  {mean_page:.2f}")
    print(f"quote recall@{args.k}: {mean_quote:.2f}")
    if args.route in ("rule", "cascade", "llm") and not args.doc:
        print(f"router: evidence documents covered {route_covered}/{len(questions)}, "
              f"extra documents searched {route_extra} (sum over questions)")
    if args.decompose:
        # The overall average dilutes changes in the decomposed questions (only a few): show them separately
        sub = [qs for q, qs in zip(questions, quote_scores) if q["id"] in decomposed_ids]
        if sub:
            print(f"  decomposed subset (n={len(sub)}: {', '.join(sorted(decomposed_ids))}) "
                  f"quote recall: {sum(sub) / len(sub):.2f}")

    append_result(args, mean_page, mean_quote, len(questions))


def question_docs(q: dict, args, registry: list[dict]) -> list[str] | None:
    """Which documents to search for this question.

    --doc   : the same document for every question (fixed filter)
    --route none   : no filter (all documents)
    --route oracle : the documents holding the gold evidence (the ceiling with a perfect router)
    --route rule   : picked by rules from the question text only (router.py)
    --route cascade: the LLM decides the document type only when the rules are not sure (classify.py, decision 026)
    """
    if args.doc:
        return args.doc
    if args.route == "oracle":
        return sorted({doc_of(o) for ev in q["evidence"] for o in [ev, *ev.get("alternatives", [])]})
    if args.route in ("rule", "cascade", "llm"):
        return route_question(q["question"], registry, args.route, LLM["client"], LLM["model"])
    return None


def search_filter(args, docs: list[str] | None) -> str:
    parts = []
    if args.body_only:
        parts.append('section == "body"')
    if args.company:
        parts.append(f'company_id == "{args.company}"')
    if docs:
        parts.append("doc_id in [" + ", ".join(f'"{d}"' for d in docs) + "]")
    return " and ".join(parts)


def append_result(args, mean_page: float, mean_quote: float, n: int) -> None:
    """Experiment log: one row in the table per run."""
    if not RESULTS.exists():
        RESULTS.write_text(
            "# Retrieval results\n\n"
            "| date | collection | k | prefix | body only | page recall | quote recall | n | note |\n"
            "|---|---|---|---|---|---|---|---|---|\n",
            encoding="utf-8",
        )
    row = (
        f"| {datetime.date.today()} | {args.collection} | {args.k} | {args.prefix} | {args.body_only} "
        f"| {mean_page:.2f} | {mean_quote:.2f} | {n} | {args.note}{' [docs: ' + ', '.join(args.doc) + ']' if args.doc else ' [route: ' + args.route + ']'}{' [embed: ' + backend_name() + ']' if backend_name() != 'torch' else ''}"
        f"{f' [decompose cov {args.coverage} dk {args.driver_k} keep {args.keep_original}' + (' no-stmt' if args.no_statement_seat else '') + ']' if args.decompose else ''} |\n"
    )
    with open(RESULTS, "a", encoding="utf-8") as f:
        f.write(row)
    print(f"appended to {RESULTS}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Golden-set retrieval evaluation")
    parser.add_argument("--collection", required=True)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--prefix", action="store_true", help="prepend the bge query instruction")
    parser.add_argument("--body-only", action="store_true", help="exclude exhibits")
    parser.add_argument("--doc", action="append", help="search only these doc_ids for every question (repeatable)")
    parser.add_argument("--route", default="none", choices=["none", "oracle", "rule", "cascade", "llm"],
                        help="pick documents per question (ignored when --doc is given)")
    parser.add_argument("--decompose", action="store_true",
                        help="add bridge-driver queries for net-income-change questions; k = chunks passed on")
    parser.add_argument("--coverage", type=float, default=0.8, help="cumulative |contribution| share of drivers")
    parser.add_argument("--driver-k", type=int, default=3, help="hits per driver query")
    parser.add_argument("--keep-original", type=int, default=4, help="seats reserved for the original question")
    parser.add_argument("--no-statement-seat", action="store_true",
                        help="do not add the income statement chunk the bridge used")
    parser.add_argument("--company", default="amat", help="company folder to evaluate (golden is per company)")
    parser.add_argument("--note", default="")
    args = parser.parse_args()
    if args.route in ("cascade", "llm"):
        import os

        from openai import OpenAI
        LLM.update(client=OpenAI(), model=os.environ.get("ROUTER_MODEL") or os.environ.get("OPENAI_MODEL"))
    evaluate(args)
