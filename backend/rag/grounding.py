"""Pure functions that handle LLM output and computed sources in code (tested in CI without OpenAI/Milvus).

- computed_source: turns the bridge into a 'computed source' the LLM can cite (decision 024)
- ungrounded_numbers: whether the numbers in an answer sentence are actually in the cited sources
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "numbers"), str(ROOT / "ingest")]
from bridge import eps_bridge, load_facts, net_income_bridge  # noqa: E402
from registry import doc_label, get_doc  # noqa: E402


def computed_source(p: dict, facts_loader=None, label_of=None) -> dict:
    """Turn the bridge into one 'computed source' the LLM can cite. Every number was computed by code."""
    if p.get("kind") == "eps":
        return eps_computed_source(p, facts_loader, label_of)
    facts = (facts_loader or load_facts)(p["bridge_doc"])
    b = net_income_bridge(facts, p["year"])
    label = (label_of or (lambda d: doc_label(get_doc(d))))(p["bridge_doc"])
    pages = sorted({d["page"] for d in b["drivers"] if d["page"]})
    lines = [
        f"Net income bridge, fiscal {b['prior_year']} -> {b['year']} (USD millions), computed by code "
        f"from the {label} income statement (page {', '.join(map(str, pages))}).",
        "Contribution = change in the item; cost and tax increases count as negative.",
        f"Net income: {b['net_income_prior']:,.0f} -> {b['net_income']:,.0f} (change {b['change']:+,.0f})",
    ]
    lines += [f"- {d['label'].split(': ')[-1]}: {d['prior']:,.0f} -> {d['current']:,.0f}, "
              f"contribution {d['contribution']:+,.0f}" for d in b["drivers"]]
    lines.append(f"Contributions sum to {sum(d['contribution'] for d in b['drivers']):+,.0f}.")
    return {"chunk_id": f"calc:bridge:{p['bridge_doc']}:{p['year']}", "doc_id": p["bridge_doc"],
            "doc_label": f"COMPUTED from {label}", "page": pages[0] if pages else None,
            "heading": "net income bridge", "text": "\n".join(lines), "computed": True,
            # The source's source: the income statement chunks used in this calculation. The dashboard highlights their rows
            "source_chunks": sorted({d["chunk_id"] for d in b["drivers"] if d["chunk_id"]})}


def eps_computed_source(p: dict, facts_loader=None, label_of=None) -> dict:
    facts = (facts_loader or load_facts)(p["bridge_doc"])
    b = eps_bridge(facts, p["year"])
    label = (label_of or (lambda d: doc_label(get_doc(d))))(p["bridge_doc"])
    e = b["effects"]
    ni_pct = (b["net_income"] / b["net_income_prior"] - 1) * 100
    sh_pct = (b["shares"] / b["shares_prior"] - 1) * 100
    lines = [
        f"Diluted EPS bridge, fiscal {b['prior_year']} -> {b['year']}, computed by code from the {label} "
        f"financial statements (pages {', '.join(map(str, b['pages']))}).",
        f"Diluted EPS: {b['eps_prior']:.2f} -> {b['eps']:.2f} (reported change {b['reported_change']:+.2f}).",
        f"- Net income effect: net income {b['net_income_prior']:,.0f} -> {b['net_income']:,.0f} USD millions "
        f"({ni_pct:+.1f}%), contribution {e['net_income']:+.2f} per share",
        f"- Share count effect: diluted weighted average shares {b['shares_prior']:,.0f} -> {b['shares']:,.0f} "
        f"million ({sh_pct:+.1f}%), contribution {e['shares']:+.2f} per share",
    ]
    if b["repurchases"] is not None:
        lines.append(f"Common stock repurchases in fiscal {b['year']} (cash flow statement): "
                     f"{b['repurchases']:,.0f} USD millions.")
    lines.append("Each effect is the average over both orders of applying the two changes; "
                 "the order changes the split, not the total.")
    return {"chunk_id": f"calc:eps:{p['bridge_doc']}:{p['year']}", "doc_id": p["bridge_doc"],
            "doc_label": f"COMPUTED from {label}", "page": b["pages"][0],
            "heading": "diluted EPS bridge", "text": "\n".join(lines), "computed": True,
            "source_chunks": b["chunk_ids"]}


def expand_citations(cited: set[str], sources: list[dict]) -> set[str]:
    """If a computed source was cited, the chunks used in that calculation count as cited too (for evidence tracking)."""
    expanded = set(cited)
    for s in sources:
        if s.get("computed") and s["chunk_id"] in cited:
            expanded.update(s.get("source_chunks", []))
    return expanded


# Excluded from the number check:
# - years (2024, etc.): "fiscal 2025" is not wrong even if it is not literally in the source
# - filing names (10-K, 8-K, 10-Q, DEF 14A): names, not numbers
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
YEARLIKE = re.compile(r"^(19|20)\d{2}$")
FORM_NAMES = re.compile(r"\b(?:\d{1,2}-[KQ]|DEF\s?14A)\b", re.IGNORECASE)


def numbers_of(text: str) -> set[str]:
    out = set()
    for m in NUMBER.findall(FORM_NAMES.sub(" ", text)):
        n = m.replace(",", "").rstrip(".")
        if n and not YEARLIKE.match(n):
            out.add(n)
    return out


def ungrounded_numbers(answer, chunks: list[dict]) -> list[str]:
    """Numbers not in the cited sources. Inferred sentences (the LLM's own calculations) are excluded.

    A cheap, certain check that runs before the LLM judge: if "1,298" is not in the cited chunk, there is nothing to judge.
    """
    text_of = {c["chunk_id"]: c["text"] for c in chunks}
    problems = []
    for i, s in enumerate(answer.sentences, start=1):
        if s.inferred:
            continue
        cited = numbers_of(" ".join(text_of.get(cid, "") for cid in s.citations))
        missing = sorted(numbers_of(s.text) - cited)
        if missing:
            problems.append(f"sentence {i}: numbers not in cited sources: {', '.join(missing)}")
    return problems