"""Question classification on two axes (decision 026).

    Document type (doc_types):    10-K / DEF 14A (proxy) / 10-Q (quarterly, Phase 10-6) / several
    Question type (question_type): numeric (how much) / why / compare

Three methods:
- rule:    regular expressions. Free, deterministic, and it can explain which word matched.
- llm:     a small LLM call + structured output. Judges new wording by meaning. Costs money.
- cascade: rules when the rules are sure, the LLM only when they are not.
           Not sure = no document type word matched (a default guess)
                         or both proxy words and financial words matched (the expensive path that opens both documents)
"""

import re
from typing import Literal

from pydantic import BaseModel, Field
from router import FINANCIAL_WORDS, PROXY, PROXY_WORDS, QUARTER_WORDS, TEN_K, TEN_Q

WHY_Q = re.compile(r"\b(why|reasons?|explain\w*|drove|drivers?|driven|caused?|causes|what led)\b", re.IGNORECASE)
COMPARE_Q = re.compile(
    r"\b(compare[ds]?|comparison|versus|vs\.?|differ\w*|than|relative to|between|trend|mix|"
    r"same direction|faster|slower|largest|most|change[ds]?)\b",
    re.IGNORECASE,
)


def rule_classify(question: str) -> dict:
    proxy = PROXY_WORDS.findall(question)
    financial = FINANCIAL_WORDS.findall(question)
    if proxy and not financial:
        doc_types, confident = [PROXY], True
    elif financial and not proxy:
        doc_types, confident = [TEN_K], True
    elif proxy and financial:
        doc_types, confident = [TEN_K, PROXY], False  # both: the expensive path, so give the LLM a chance to narrow it
    else:
        doc_types, confident = [TEN_K], False  # nothing matched: a default guess
    if QUARTER_WORDS.search(question):
        doc_types = doc_types + [TEN_Q]  # quarter words: add 10-Q (when only a year is mentioned, the router decides from the documents)

    if WHY_Q.search(question):
        question_type = "why"
    elif COMPARE_Q.search(question):
        question_type = "compare"
    else:
        question_type = "numeric"

    words = lambda found: ", ".join(sorted({w.lower() for w in found})) or "-"  # noqa: E731
    return {"doc_types": doc_types, "question_type": question_type, "confident": confident,
            "reason": f"proxy words: {words(proxy)}; financial words: {words(financial)}"}


class Route(BaseModel):
    doc_types: list[Literal["10-K", "10-Q", "DEF 14A"]] = Field(
        description="Documents needed to answer. Use both only if the question needs facts from both.")
    question_type: Literal["numeric", "why", "compare"]
    reason: str = Field(description="One short sentence.")


ROUTER_INSTRUCTIONS = """You route questions about one company's SEC filings.

Documents:
- 10-K (annual report): business, risk factors, MD&A, audited financial statements and notes
  (revenue, margins, net income, EPS, taxes, cash flow, segments, regions, share repurchases, employees).
- DEF 14A (proxy statement): annual shareholder meeting, board and director nominees, director independence,
  executive compensation (CEO pay, pay ratio, pay versus performance), say-on-pay votes, auditor fees and
  ratification, stock ownership, shareholder proposals.
  It repeats a few financial figures (e.g. net income in the pay-versus-performance table) but the 10-K is
  the source for financial results.
- 10-Q (quarterly report): unaudited financial statements and MD&A for a quarter and the year to date.
  Use it for a specific quarter, "year to date", "latest" or "most recent" results, or a period after the
  last annual report.

Question types:
- numeric: asks for a value or a count ("what was", "how much", "how many").
- why: asks for causes or reasons.
- compare: asks how values differ across periods, segments, regions or items.

Return only the documents the question needs."""


def llm_classify(question: str, client, model: str) -> tuple[dict, dict]:
    """(classification, usage). Usage is {"input_tokens", "output_tokens"} for cost comparison."""
    response = client.responses.parse(model=model, instructions=ROUTER_INSTRUCTIONS, input=question,
                                      text_format=Route)
    r = response.output_parsed
    usage = getattr(response, "usage", None)
    tokens = {"input_tokens": getattr(usage, "input_tokens", 0) or 0,
              "output_tokens": getattr(usage, "output_tokens", 0) or 0}
    order = {TEN_K: 0, PROXY: 1, TEN_Q: 2}
    return ({"doc_types": sorted(set(r.doc_types), key=order.get), "question_type": r.question_type,
             "confident": True, "reason": r.reason}, tokens)


def classify(question: str, mode: str = "rule", client=None, model: str | None = None) -> tuple[dict, dict | None]:
    """mode: rule | llm | cascade. Returns (classification, LLM usage or None)"""
    if mode == "rule":
        return rule_classify(question), None
    if mode == "llm":
        return llm_classify(question, client, model)
    rule = rule_classify(question)
    if rule["confident"]:
        return rule, None
    result, tokens = llm_classify(question, client, model)
    result["reason"] = f"rule unsure ({rule['reason']}) -> llm: {result['reason']}"
    return result, tokens


def route_question(question: str, registry: list[dict], route: str, client=None, model: str | None = None) -> list[str] | None:
    """Question -> list of doc_ids to search. route: none | rule | cascade | llm.

    rule is router.route_docs's rules as is. cascade/llm let the classifier decide only the document type;
    picking the year is done by rules (router.route_within_type): regular expressions are accurate enough for years.
    """
    from router import route_docs

    if route == "none":
        return None
    if route == "rule":
        return route_docs(question, registry)
    result, _ = classify(question, route, client, model)
    return route_docs(question, registry, result["doc_types"])