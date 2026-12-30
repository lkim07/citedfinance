"""Comparison agent evaluation (Phase 10-4, decision 046).

    # 1. Answer key check (no LLM): are the expected numbers really in the tool results. A wrong key makes the eval lie
    uv run --project backend python evals/eval_agent.py validate

    # 2. Evaluation: run each question 3 times (to see stability)
    uv run --project backend --env-file .env python evals/eval_agent.py run --repeat 3
    uv run --project backend --env-file .env python evals/eval_agent.py run --only w01 --repeat 1

    # 3. Details only for failed runs (latest record): answer sentences, code check problems, trace
    uv run --project backend python evals/eval_agent.py show
    uv run --project backend python evals/eval_agent.py show --only t03 --all

What it measures:
- Tool choice: did it call the tools it must (required) and avoid the ones it must not (forbidden)
- Correctness: are the expected numbers in the answer (rounding allowed), did it say what it must (must_mention), is the status right (status)
- Code checks: are the loop's citation and number checks (problems) empty
- Stability: running the same question several times, how many different statuses and tool sets came out
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / p) for p in ("agent", "numbers", "rag", "ingest")]
from loop import known_values, numbers_in  # noqa: E402

QUESTIONS = ROOT / "evals" / "agent_questions.jsonl"
RUNS = ROOT / "evals" / "runs"


def load_questions(path: Path = QUESTIONS, only: list[str] | None = None) -> list[dict]:
    qs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [q for q in qs if not only or q["id"] in only]


# --- Scoring (pure functions: tested) -------------------------------------------------------------

def gold_value(text: str) -> tuple[float, float]:
    found = numbers_in(text)
    if len(found) != 1:
        raise ValueError(f"gold number must be one number: {text!r}")
    return found[0][1], found[0][2]


def has_number(answer_numbers: list[tuple[str, float, float]], gold: str) -> bool:
    """Is the expected number in the answer. Allows the rounding width of whichever side is written less precisely ($5.1B = $5.11B)."""
    g, g_step = gold_value(gold)
    return any(abs(a - g) <= max(a_step, g_step) / 2 + 1e-9 * max(g, 1) for _, a, a_step in answer_numbers)


def answer_text(out: dict) -> str:
    # Warnings added by code (notes) are shown on screen too, so they count as part of the answer
    return " ".join([s["text"] for s in out["sentences"]] + [out.get("missing") or ""] + out.get("notes", []))


def score(q: dict, out: dict) -> dict:
    called = [t["tool"] for t in out["trace"]]
    text = answer_text(out)
    numbers = [n for s in out["sentences"] for n in numbers_in(s["text"])]
    found = {g: has_number(numbers, g) for g in q["numbers"]}
    mentions = {m: re.search(m, text, re.IGNORECASE) is not None for m in q["must_mention"]}
    r = {
        "tools_ok": set(q["tools"]["required"]) <= set(called) and not set(q["tools"]["forbidden"]) & set(called),
        "numbers_ok": all(found.values()),
        "mentions_ok": all(mentions.values()),
        "status_ok": out["status"] in q["status"],
        "checks_ok": not out["problems"],
        "missing_numbers": [g for g, ok in found.items() if not ok],
        "missing_mentions": [m for m, ok in mentions.items() if not ok],
        "tool_errors": [t["error"] for t in out["trace"] if t["error"]],
        "steps": max([t["step"] for t in out["trace"]], default=0),
        "tools": called,
        "status": out["status"],
        "stopped": out["stopped"],
    }
    r["correct"] = r["numbers_ok"] and r["mentions_ok"] and r["status_ok"]
    return r


def summarize(results: dict[str, list[dict]]) -> dict:
    """Results of running each question several times -> pass rate and variation."""
    per_q = {}
    for qid, runs in results.items():
        per_q[qid] = {
            "correct": sum(r["correct"] for r in runs) / len(runs),
            "tools_ok": sum(r["tools_ok"] for r in runs) / len(runs),
            "checks_ok": sum(r["checks_ok"] for r in runs) / len(runs),
            "statuses": sorted({r["status"] for r in runs}),
            "tool_sets": sorted({" > ".join(dict.fromkeys(r["tools"])) or "(none)" for r in runs}),
        }
    n = len(per_q) or 1
    overall = {k: round(sum(v[k] for v in per_q.values()) / n, 3) for k in ("correct", "tools_ok", "checks_ok")}
    overall["unstable_status"] = [q for q, v in per_q.items() if len(v["statuses"]) > 1]
    overall["unstable_tools"] = [q for q, v in per_q.items() if len(v["tool_sets"]) > 1]
    return {"overall": overall, "questions": per_q}


# --- Answer key check ---------------------------------------------------------------------------------

def validate(questions: list[dict], ctx) -> list[str]:
    """Are the expected numbers really in the results of the expected tool calls (no LLM). Returns a list of problems."""
    from tools import call_tool

    problems = []
    for q in questions:
        results = [call_tool(ctx, c["tool"], c["args"]) for c in q["gold_calls"]]
        for c, r in zip(q["gold_calls"], results):
            if "error" in r:
                problems.append(f"{q['id']}: gold call {c['tool']} failed: {r['error']}")
        known = known_values(results)
        for g in q["numbers"]:
            value, step = gold_value(g)
            if not any(abs(value - k) <= step / 2 + 1e-9 * max(k, 1) for k in known):
                problems.append(f"{q['id']}: gold number {g} is not in the gold tool results")
        if q["numbers"] and not q["gold_calls"]:
            problems.append(f"{q['id']}: gold numbers without gold calls")
    return problems


# --- Run --------------------------------------------------------------------------------------

def make_context(company_ids, with_search: bool, cache: dict):
    from loop import real_context
    from router import load_docs

    if with_search and "embedder" not in cache:
        from pymilvus import MilvusClient
        from sentence_transformers import SentenceTransformer

        from answer import DB_PATH, EMBED_MODEL
        cache["milvus"] = MilvusClient(DB_PATH)
        cache["milvus"].load_collection(cache["collection"])
        cache["embedder"] = SentenceTransformer(EMBED_MODEL)
    if not with_search:
        from bridge import load_facts

        from tools import Context
        docs = [d for d in load_docs() if company_ids is None or d["company_id"] in company_ids]
        return Context(documents=docs, load_facts=load_facts)
    return real_context(load_docs(), embedder=cache["embedder"], milvus=cache["milvus"],
                        collection=cache["collection"], company_ids=company_ids)


def show(path: Path, only: list[str] | None, show_all: bool) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    print(f"{path.name}  model={data['model']}")
    for qid, runs in data["scores"].items():
        if only and qid not in only:
            continue
        for i, (r, a) in enumerate(zip(runs, data["answers"][qid]), start=1):
            ok = r["correct"] and r["tools_ok"] and r["checks_ok"]
            if ok and not show_all:
                continue
            print(f"\n=== {qid} #{i} {'PASS' if ok else 'FAIL'} [{a['status']}] {a['question']}")
            for t in a["trace"]:
                print(f"  step {t['step']}: {t['tool']} {json.dumps(t['arguments'], ensure_ascii=False)}"
                      + (f"  ERROR {t['error']}" if t["error"] else ""))
            for s in a["sentences"]:
                print(f"  - {s['text']}{' (inferred)' if s['inferred'] else ''}  {s['citations']}")
            if a["missing"]:
                print(f"  missing: {a['missing']}")
            for n in a.get("notes", []):
                print(f"  note: {n}")
            for prob in a["problems"]:
                print(f"  [problem] {prob}")
            for k in ("missing_numbers", "missing_mentions"):
                if r[k]:
                    print(f"  [{k}] {r[k]}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["validate", "run", "show"])
    parser.add_argument("--only", action="append")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--collection", default="docs_v3")
    parser.add_argument("--all", action="store_true", help="show: passing runs too")
    parser.add_argument("--file", type=Path, help="show: this run file (default: the latest)")
    args = parser.parse_args()
    if args.command == "show":
        show(args.file or max(RUNS.glob("agent-*.json")), args.only, args.all)
        return
    questions = load_questions(only=args.only)
    cache = {"collection": args.collection}

    if args.command == "validate":
        problems = validate(questions, make_context(None, False, cache))
        print("\n".join(problems) if problems else f"gold OK: {len(questions)} questions")
        raise SystemExit(1 if problems else 0)

    import os

    from openai import OpenAI

    from loop import run_agent
    llm, model = OpenAI(), os.environ["OPENAI_MODEL"]
    results, raw = {}, {}
    for q in questions:
        ctx = make_context(q["companies"], True, cache)
        for i in range(args.repeat):
            out = run_agent(q["question"], ctx, llm, model)
            out.pop("results")  # raw tool results are large: the record keeps only the trace and answer
            r = score(q, out)
            results.setdefault(q["id"], []).append(r)
            raw.setdefault(q["id"], []).append(out)
            mark = "PASS" if r["correct"] and r["tools_ok"] and r["checks_ok"] else "FAIL"
            why = [k for k in ("tools_ok", "numbers_ok", "mentions_ok", "status_ok", "checks_ok") if not r[k]]
            print(f"{q['id']} #{i + 1} {mark} [{r['status']}] {' > '.join(r['tools']) or '(no tools)'}"
                  + (f"  failed: {', '.join(why)} {r['missing_numbers'] or ''}{r['missing_mentions'] or ''}"
                     if why else ""))
    summary = summarize(results)
    print("\n" + json.dumps(summary["overall"], indent=2))
    RUNS.mkdir(exist_ok=True)
    path = RUNS / f"agent-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps({"model": model, "repeat": args.repeat, "summary": summary, "scores": results,
                                "answers": raw}, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"saved {path}")


if __name__ == "__main__":
    main()