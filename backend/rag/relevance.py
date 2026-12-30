"""Off-topic gate: refuse questions that are not about the chosen companies' filings, before any LLM call.

Why: the question box should not become a free general-purpose chatbot ("write me a Python script").
Every LLM call costs tokens; the quota (Phase 11-3) caps the damage, this gate avoids it.

How: the question is embedded (local model, no API cost) and compared with the chunks of the chosen
companies. If even the closest chunk is far away (cosine similarity below RELEVANCE_MIN), the question is
refused with a clear message: no routing, no retrieval, no LLM, no quota used.

The threshold comes from measurement, not a guess: evals/eval_relevance.py scores the golden (on-topic)
questions and evals/offtopic_questions.jsonl and suggests a value. RELEVANCE_MIN=0 turns the gate off.

This is one layer. The others: answers must cite the filings (checked by code), the instructions keep the
model on the filings, output length is capped, and the quota limits what any account can spend.
"""

import os

from filters import build_filter

# Measured with evals/eval_relevance.py (2026-12-15, decision 055).
# Round 1: 90 golden questions (min 0.687) vs 20 off-topic questions (max 0.642) -> they seemed not to overlap.
# Round 2: adding 18 short user-style questions made them overlap ("Who are the biggest customers?" 0.592, "EPS" 0.635).
# The first result, measured only on long, specific golden questions, did not represent real input.
# 0.55: blocks 0 of 108 real questions and 11 of 20 off-topic ones. Blocking a real question is the costlier mistake
# (questions that pass are still answered only from documents, and cost only within quota). 0 = off
RELEVANCE_MIN = float(os.environ.get("RELEVANCE_MIN", "0.55"))


def best_score(question: str, embedder, milvus, collection: str, company_ids: list[str]) -> float:
    """Cosine similarity to the nearest body chunk (the highest across companies if there are several)."""
    vec = embedder.encode([question], normalize_embeddings=True).tolist()
    best = 0.0
    for company in company_ids:
        hits = milvus.search(collection, data=vec, limit=1, output_fields=["doc_id"],
                             filter=build_filter(None, company))[0]
        if hits:
            best = max(best, float(hits[0]["distance"]))  # COSINE: distance is the similarity (higher is closer)
    return best


def off_topic(question: str, deps, company_ids: list[str], threshold: float | None = None) -> tuple[bool, float]:
    """(block it?, score). Never blocks if the threshold is 0 or there is no embedding model (the tests' fake Deps)."""
    threshold = RELEVANCE_MIN if threshold is None else threshold
    if threshold <= 0 or getattr(deps, "embedder", None) is None or getattr(deps, "milvus", None) is None:
        return False, 1.0
    score = best_score(question, deps.embedder, deps.milvus, deps.collection, company_ids)
    return score < threshold, score


def refusal(names: list[str], score: float) -> dict:
    """The refusal shown on screen (detail of an HTTP 422)."""
    who = " and ".join(names) if names else "these companies"
    return {"message": f"This question does not look like it is about {who}'s filings. This tool answers "
                       "questions from the uploaded reports (10-K, 10-Q, proxy), for example "
                       "\"Why did net income change last year?\"",
            "reason": "off_topic", "relevance": round(score, 3)}