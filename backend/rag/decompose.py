"""Query decomposition: turns "why did net income change" into search queries per driver.

Flow:
    question -> is it about the change in net income? -> which report, which year's bridge?
         -> drivers up to cumulative contribution coverage (default 80%) (at least 1, at most 4)
         -> for each driver a query written like a report sentence (HyDE style)
    Search results are merged with merge_seats, and only a fixed number (budget) go to the LLM.

Numeric evidence (income statement rows) is not searched: the chunk_ids of the bridge's numbers are already known
(decision 022). Those chunks go in as fixed seats. Numbers from code, sentences from search.

Query templates use only accounting terms found in any 10-K.
Words found only in this report (specific amounts, law names) would overfit the eval set.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "numbers"))
from bridge import eps_bridge, load_facts, net_income_bridge  # noqa: E402
from router import one_company  # noqa: E402

# {dir}: "increased" if the item went up, "decreased" if it went down
DRIVER_QUERIES = {
    "tax_provision": "The effective tax rate {dir} compared to the prior year primarily due to changes in "
                     "tax credits, deferred tax assets and valuation allowances",
    "gross_profit": "Gross margin {dir} primarily due to changes in average selling prices, product mix, "
                    "and material and manufacturing costs",
    "other_income_net": "Interest and other income, net {dir} primarily due to gains or losses on investments "
                        "and interest income",
    "rd_e": "Research, development and engineering expenses {dir} primarily due to headcount and "
            "investments in product development",
    "general_admin": "General and administrative expenses {dir} primarily due to employee-related costs",
    "marketing_selling": "Marketing and selling expenses {dir} primarily due to employee-related costs",
    "sg_a": "Selling, general and administrative expenses {dir} primarily due to employee-related costs",
    "restructuring": "Restructuring charges related to workforce reduction and severance",
    "interest_expense": "Interest expense {dir} due to changes in outstanding debt and senior notes",
    # Companies without a gross profit line (Valero): revenue and cost of revenue are separate bars (bridge.NO_GROSS_PROFIT)
    "net_revenue": "Revenues {dir} primarily due to changes in sales volumes and market prices",
    "cost_of_products_sold": "Cost of sales {dir} primarily due to changes in the cost of materials, "
                             "feedstock prices and volumes",
    "impairment": "Impairment loss recognized on long-lived assets or goodwill",
    "depreciation_amortization": "Depreciation and amortization expense {dir} primarily due to "
                                 "changes in property, plant and equipment",
    "other_operating_expenses": "Other operating expenses {dir} compared to the prior year",
    "noncontrolling_interests": "Net income attributable to noncontrolling interests {dir}",
    "preferred_dividends": "Dividends on preferred stock {dir}",
    "discontinued_operations": "Loss from discontinued operations {dir}",
    # The share count effect in the EPS bridge
    "shares_diluted": "Weighted average shares outstanding {dir} primarily due to repurchases of common stock "
                      "under the stock repurchase program",
}

# Does it ask about the change in net income: "net income", "net earnings", "profit" + a change/cause word.
# EPS ("earnings per share") questions involve share counts and are not solved by this bridge -> excluded
PROFIT = re.compile(r"\b(net income|net earnings|net profit|profit)\b", re.IGNORECASE)
CHANGE = re.compile(r"\b(why|increase[ds]?|decrease[ds]?|decline[ds]?|change[ds]?|drop(ped)?|grow|grew)\b",
                    re.IGNORECASE)
EPS = re.compile(r"\b(eps|per share)\b", re.IGNORECASE)
# Decomposition only for questions asking "why": attached to "how much did it change" (numeric questions), fixed seats and driver queries
# take the original question's places (q50: 1.00 -> 0.00). The question type router (7-5) takes over this role later.
WHY = re.compile(r"\b(why|reasons?|explain\w*|drove|drivers?|driven|caused?|causes)\b", re.IGNORECASE)
YEAR = re.compile(r"\b(?:fy|fiscal(?:\s+year)?)\s?(20\d{2})\b", re.IGNORECASE)


def is_profit_change_question(question: str) -> bool:
    return bool(WHY.search(question) and PROFIT.search(question) and CHANGE.search(question)
                and not EPS.search(question))


def is_eps_change_question(question: str) -> bool:
    return bool(WHY.search(question) and EPS.search(question) and CHANGE.search(question))


def bridge_source(question: str, registry: list[dict]) -> tuple[str, int] | None:
    """(report to compute the bridge from, year). Rule: the year-Y change comes from the year-Y report (the same basis).

    Without a year, the latest year of the latest report. Without a year-Y report, use the comparison year of the year-Y+1 report.
    """
    one_company(registry)  # if two companies' FY2025 10-Ks mix, they overwrite the same slot
    # The bridge comes from financial statements: only 10-Ks (proxies also have fiscal_year 2025 and would overwrite if mixed)
    by_year = {d["fiscal_year"]: d["doc_id"] for d in registry if d.get("doc_type", "10-K") == "10-K"}
    if not by_year:  # a folder with only 10-Qs: no decomposition, answer with plain search (this used to be a 500 from max([]))
        return None
    years = [int(y) for y in YEAR.findall(question)]
    year = max(years) if years else max(by_year)
    if year in by_year:
        return by_year[year], year
    if year + 1 in by_year:
        return by_year[year + 1], year
    return None


def select_drivers(bridge: dict, coverage: float = 0.8, min_drivers: int = 1, max_drivers: int = 4) -> list[dict]:
    """In order of |contribution|, until the cumulative share reaches coverage.

    The denominator is the sum of |contributions|, not the change in net income: in a year like FY2025 where the net change (-179) is small
    and items offset each other (+911, -1,298), dividing by the net change makes the share meaningless.
    """
    drivers = [d for d in bridge["drivers"] if d["contribution"] != 0]
    total = sum(abs(d["contribution"]) for d in drivers)
    chosen, covered = [], 0.0
    for d in drivers:  # already sorted by |contribution|
        if len(chosen) >= max_drivers:
            break
        if len(chosen) >= min_drivers and covered / total >= coverage:
            break
        chosen.append(d)
        covered += abs(d["contribution"])
    return chosen


# An item without a template (a new bar from a new company) gets a query from that row's label: one query must not kill the whole question
GENERIC_QUERY = "{label} {dir} compared to the prior year primarily due to"


def driver_query(driver: dict) -> str:
    direction = "increased" if driver["current"] > driver["prior"] else "decreased"
    template = DRIVER_QUERIES.get(driver["item"])
    if template is None:
        label = str(driver.get("label") or driver["item"].replace("_", " ")).split(": ")[-1]
        return GENERIC_QUERY.format(label=label, dir=direction)
    return template.format(dir=direction)


def plan(question: str, registry: list[dict], coverage: float = 0.8, facts_loader=load_facts) -> dict | None:
    """The decomposition plan for this question. None if it does not apply.

    {"kind": "net_income" | "eps", "bridge_doc", "year",
     "drivers": [{"item", "contribution", "query"}...],
     "statement_chunks": [chunk ids where the bridge numbers came from = fixed seats]}
    """
    if is_eps_change_question(question):
        return eps_plan(question, registry, coverage, facts_loader)
    if not is_profit_change_question(question):
        return None
    source = bridge_source(question, registry)
    if source is None:
        return None
    doc_id, year = source
    facts = facts_loader(doc_id)
    if not facts:
        return None
    bridge = net_income_bridge(facts, year)
    drivers = select_drivers(bridge, coverage)
    statement_chunks = sorted({f["chunk_id"] for f in facts
                               if f.get("statement", "income_statement") == "income_statement"
                               and f["period"] in (year, year - 1)
                               and f["item"] in {"net_income", *(d["item"] for d in drivers)}})
    return {
        "kind": "net_income",
        "bridge_doc": doc_id,
        "year": year,
        "drivers": [{"item": d["item"], "contribution": d["contribution"], "query": driver_query(d)}
                    for d in drivers],
        "statement_chunks": statement_chunks,
    }


def eps_plan(question: str, registry: list[dict], coverage: float, facts_loader) -> dict | None:
    """EPS = net income / share count. Two kinds of causes.

    - Share count effect: share repurchases (cash flow statement, share count rows)
    - Net income effect: the single largest driver in the net income bridge (taxes, for FY2025)
    Fixed seats: income statement (EPS, share count, net income rows) + cash flow statement (repurchase row)
    """
    source = bridge_source(question, registry)
    if source is None:
        return None
    doc_id, year = source
    facts = facts_loader(doc_id)
    if not facts:
        return None
    eb = eps_bridge(facts, year)
    shares = {"item": "shares_diluted", "current": eb["shares"], "prior": eb["shares_prior"],
              "contribution": eb["effects"]["shares"]}
    ni_top = select_drivers(net_income_bridge(facts, year), coverage, max_drivers=1)
    drivers = [shares, *ni_top]
    return {
        "kind": "eps",
        "bridge_doc": doc_id,
        "year": year,
        "drivers": [{"item": d["item"], "contribution": d["contribution"], "query": driver_query(d)}
                    for d in drivers],
        "statement_chunks": eb["chunk_ids"],
    }


def merge_seats(original: list, per_driver: list[list], budget: int, key=lambda x: x,
                fixed: list | None = None, keep_original: int = 4) -> list:
    """Merge the search result lists and keep only budget of them. Duplicates are removed by key.

    Seat assignment order:
    1) Fixed seats: chunks the bridge numbers came from (numeric evidence settled without search)
    2) The top keep_original of the original question (so decomposition does not push out the original search)
    3) The top chunk for each driver (even small drivers get at least one seat)
    4) Remaining seats rotate one at a time through [original question, driver 1, driver 2, ...]
    """
    merged, seen = [], set()

    def take(item) -> bool:
        k = key(item)
        if k in seen:
            return False
        seen.add(k)
        merged.append(item)
        return True

    for h in fixed or []:
        if len(merged) >= budget:
            return merged
        take(h)

    for h in original[:keep_original]:
        if len(merged) >= budget:
            return merged
        take(h)

    for hits in per_driver:
        for h in hits:
            if len(merged) >= budget:
                return merged
            if take(h):
                break

    queues = [list(original), *[list(h) for h in per_driver]]
    while len(merged) < budget and any(queues):
        for q in queues:
            while q:
                if take(q.pop(0)):
                    break
            if len(merged) >= budget:
                break
    return merged