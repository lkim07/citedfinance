"""Answer evaluation on the golden set: status, citation validity, evidence hit.

Usage:
    uv run --project backend --env-file .env python evals/eval_answer.py --note "baseline prompt"
    ... --k 10 --route rule --decompose --note "bridge"      # decision 024
    ... --only q01 q42                                         # a few questions only (quick and cheap check)

Metrics:
- status ok:      unanswerable -> no_evidence; every other question -> answered or partial
- citation valid: every sentence cites at least one chunk, and only chunks it was given
- evidence hit:   share of golden quotes found inside the chunks the answer actually cited
                  (retrieval caps this: a quote that was never retrieved cannot be cited)
- numbers ok:     every number in a non-inferred sentence appears in the sources it cites (code check)

Each run saves every answer to evals/runs/ (for later review and LLM-judge scoring in Phase 5)
and appends one summary row to evals/results_answer.md.
"""

import argparse
import collections
import datetime
import json
import os
import sys
from pathlib import Path

from openai import OpenAI
from pymilvus import MilvusClient
from sentence_transformers import SentenceTransformer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "rag"))
from answer import gather_context, generate, missing_docs, validate  # noqa: E402
from grounding import computed_source, expand_citations, ungrounded_numbers  # noqa: E402
from router import load_docs  # noqa: E402
from classify import route_question  # noqa: E402
from eval_retrieval import DB_PATH, doc_of, golden_path, norm
from eval_retrieval import MODEL_NAME as EMBED_MODEL_NAME  # noqa: E402

RUNS_DIR = Path("evals/runs")
RESULTS = Path("evals/results_answer.md")


def main(args) -> None:
    golden = [json.loads(line) for line in golden_path(args.company).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    model_name = os.environ["OPENAI_MODEL"]
    router_model = os.environ.get("ROUTER_MODEL") or model_name

    embedder = SentenceTransformer(EMBED_MODEL_NAME)
    milvus = MilvusClient(DB_PATH)
    milvus.load_collection(args.collection)
    llm = OpenAI()

    if args.only:
        golden = [q for q in golden if q["id"] in set(args.only)]
    registry = load_docs(args.company)
    if missing := missing_docs(milvus, args.collection, registry):
        # If the router picks this document the context is empty and the answer becomes "no evidence": stop instead of failing silently
        raise SystemExit(f"collection '{args.collection}' has no chunks for: {', '.join(missing)}. "
                         f"Use a collection that indexes every document in data/sources.json.")

    records, status_ok, valid, numbers_ok, hit_scores = [], 0, 0, 0, []
    for q in golden:
        docs = args.doc or route_question(q["question"], registry, args.route, llm, router_model)
        chunks, p = gather_context(q["question"], args.collection, args.k, embedder, milvus, docs,
                                   args.decompose, registry, company=args.company)
        computed = computed_source(p) if p else None
        sources = chunks + ([computed] if computed else [])
        answer = generate(q["question"], sources, llm, model_name)
        problems = validate(answer, sources)
        number_problems = ungrounded_numbers(answer, sources)
        numbers_ok += not number_problems

        # 1) status: unanswerable questions must be no_evidence; the rest answered or partial
        expected_none = q["type"] == "unanswerable"
        if expected_none:
            ok = answer.status != "answered"  # passes if it says there is none, or gives related facts and states what is missing (decision 015)
        else:
            ok = answer.status != "no_evidence"
        status_ok += ok

        # 2) Citation format
        valid += not problems

        # 3) Is the golden quote inside the chunks actually cited
        cited = {cid for s in answer.sentences for cid in s.citations}
        # Citing the bridge counts as citing the income statement chunks the bridge used (those rows get highlighted)
        cited = expand_citations(cited, sources)
        # Collect cited text per document: evidence counts only if found in chunks of the same document
        cited_text = collections.defaultdict(str)
        for c in chunks:
            if c["chunk_id"] in cited:  # computed sources (the bridge) are not in chunks, so they drop out here naturally
                cited_text[c["doc_id"]] += " " + norm(c["text"])
        if q["evidence"]:
            # Success if the original quote or any alternative is inside a cited chunk
            hits = sum(
                any(norm(opt["quote"]) in cited_text[doc_of(opt)] for opt in [ev, *ev.get("alternatives", [])])
                for ev in q["evidence"]
            )
            hit_scores.append(hits / len(q["evidence"]))
            hit_str = f"{hits}/{len(q['evidence'])}"
        else:
            hit_str = "-"

        print(f"{q['id']} [{q['type']:<12}] status {answer.status:<11} {'ok ' if ok else 'BAD'} "
              f"| citations {'ok' if not problems else 'BAD'} | numbers {'ok' if not number_problems else 'BAD'} "
              f"| evidence {hit_str}{' | bridge' if p else ''}")
        if answer.missing:
            print(f"    missing: {answer.missing}")
        for msg in problems + number_problems:
            print(f"    ! {msg}")

        records.append({
            "id": q["id"],
            "question": q["question"],
            "status": answer.status,
            "sentences": [s.model_dump() for s in answer.sentences],
            "missing": answer.missing,
            "retrieved": [c["chunk_id"] for c in chunks],
            "problems": problems,
            "number_problems": number_problems,
            # Save the text too so the judge can read computed sources (they are not in the chunk files)
            "computed": {computed["chunk_id"]: computed["text"]} if computed else {},
        })

    n = len(golden)
    mean_hit = sum(hit_scores) / len(hit_scores)
    print(f"\nstatus ok {status_ok}/{n} | citations valid {valid}/{n} | numbers ok {numbers_ok}/{n} "
          f"| evidence hit {mean_hit:.2f}")

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_path = RUNS_DIR / f"answers_{stamp}.jsonl"
    with open(run_path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"saved answers -> {run_path}")

    if not RESULTS.exists():
        RESULTS.write_text(
            "# Answer results\n\n"
            "| date | model | collection | k | status ok | citations valid | evidence hit | run | note |\n"
            "|---|---|---|---|---|---|---|---|---|\n",
            encoding="utf-8",
        )
    with open(RESULTS, "a", encoding="utf-8") as f:
        f.write(f"| {datetime.date.today()} | {model_name} | {args.collection} | {args.k} "
                f"| {status_ok}/{n} | {valid}/{n} | {mean_hit:.2f} | {run_path.name} "
                f"| {args.note} [route {args.route}{', decompose' if args.decompose else ''}, numbers ok {numbers_ok}/{n}] |\n")
    print(f"appended to {RESULTS}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Golden-set answer evaluation")
    parser.add_argument("--collection", default="docs_v3")
    parser.add_argument("--doc", action="append", help="search only these doc_ids (repeatable)")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--route", choices=["none", "rule", "cascade", "llm"], default="none")
    parser.add_argument("--decompose", action="store_true")
    parser.add_argument("--only", nargs="+", help="question ids to run (e.g. --only q01 q42)")
    parser.add_argument("--company", default="amat", help="company folder to evaluate")
    parser.add_argument("--note", default="")
    main(parser.parse_args())
