"""Tools for the comparison agent (Phase 10-2, decision 044).

Tool = (name, description, input schema, function). The agent loop (10-3) calls the tool the LLM picked through call_tool().

Rules:
- Tools compute the numbers (decision 042). The LLM never gets raw facts wholesale: given them, it tries to recompute.
- Inputs are narrowed with enums. Company ids are only the registered companies; metrics only the 13 in metrics.DEFINITIONS.
- Errors are results too: instead of raising, return {"error": ..., hints to fix it}. The LLM can read them and call again.
- Every number carries its source (doc_id, page, chunk_id). Answer highlights come from here.

These functions are pure: data comes in through Context (tests use a fake Context, the server a real DB and search).
"""

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "numbers"))
from bridge import eps_bridge, latest_quarter, net_income_bridge  # noqa: E402
from metrics import DEFINITIONS, as_dict, company_metrics, compare_periods  # noqa: E402
from ttm import build_ttm, ttm_metrics  # noqa: E402

BASES = ["auto", "ttm", "fiscal_year", "quarter"]

MAX_COMPANIES = 5
SEARCH_TEXT_CHARS = 1200  # max length of one search result chunk: long chunks fill the LLM input (tokens) fast


@dataclass
class Context:
    """Data the tools read. The company boundary (decisions 033/036) is enforced here too: a company not in documents does not exist."""

    documents: list[dict]  # ready documents: doc_id, company_id, company, doc_type, fiscal_year, period_end
    load_facts: Callable[[str], list[dict]]  # doc_id -> that document's numbers
    search: Callable[[str, str, int], list[dict]] | None = None  # (company_id, query, k) -> chunks

    def company_ids(self) -> list[str]:
        return sorted({d["company_id"] for d in self.documents})


class ToolError(Exception):
    """An error returned to the LLM. Carries a message and hints to fix it (known, etc.)."""

    def __init__(self, message: str, **hints):
        super().__init__(message)
        self.payload = {"error": message, **hints}


# --- Shared -------------------------------------------------------------------------------------

def check_company(ctx: Context, company_id: str) -> None:
    if company_id not in ctx.company_ids():
        raise ToolError(f"unknown company '{company_id}'", known_companies=ctx.company_ids())


def annual_report(ctx: Context, company_id: str, fiscal_year: int | None) -> dict:
    """The company's 10-K. Without a year, the latest. Skips 10-Ks with no numbers (extraction failed)."""
    check_company(ctx, company_id)
    reports = sorted((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-K"),
                     key=lambda d: d["fiscal_year"] or 0, reverse=True)
    if fiscal_year is not None:
        reports = [d for d in reports if d["fiscal_year"] == fiscal_year]
    for doc in reports:
        if ctx.load_facts(doc["doc_id"]):
            return doc
    available = sorted({d["fiscal_year"] for d in ctx.documents
                        if d["company_id"] == company_id and d["doc_type"] == "10-K"})
    hint = None
    if not available and latest_10q(ctx, company_id):  # only 10-Qs: say what would make it work
        hint = (f"{company_id} has only a 10-Q here. Upload its 10-K for a fiscal-year comparison, or compare "
                "on basis 'quarter' if every company has a 10-Q.")
    raise ToolError(f"no annual report with numbers for {company_id}"
                    + (f" FY{fiscal_year}" if fiscal_year else ""), available_fiscal_years=available,
                    **({"hint": hint} if hint else {}))


def check_metrics(metrics: list[str]) -> list[str]:
    unknown = [m for m in metrics if m not in DEFINITIONS]
    if unknown or not metrics:
        raise ToolError(f"unknown metrics: {unknown}" if unknown else "no metrics requested",
                        known_metrics=list(DEFINITIONS))
    return list(dict.fromkeys(metrics))  # keep order, drop duplicates


def document_ref(doc_id: str) -> str:
    """Citation id for the document itself. Source of cover-page facts such as period end and fiscal year (not a chunk)."""
    return f"{doc_id}:document"


def metric_view(m, statement_chunks: list[str] | None = None) -> dict:
    """One metric as shown to the LLM. Missing values stay as null with a reason (not dropped: dropped values get filled from memory)."""
    d = as_dict(m)
    out = {"name": d["name"], "value": d["value"], "unit": d["unit"]}
    if d["reason"]:
        out["reason"] = d["reason"]
    if d["note"]:
        out["note"] = d["note"]
    # TTM numbers expand into their three inputs (10-K full year, 10-Q this year-to-date, 10-Q last year-to-date) so the source reaches the PDF
    inputs = [src for f in d["inputs"] for src in (f.get("sources") or [f])]
    out["sources"] = [{"item": f["item"], "fiscal_year": f["period"], "months": f.get("months") or 12,
                       "value": f["value"], "unit": f["unit"], "page": f["page"], "chunk_id": f["chunk_id"]}
                      for f in inputs]
    if d["reason"] == "not_reported" and statement_chunks:
        # Evidence for 'not reported': the income statement without that line. It can be cited, and the screen shows that table
        out["checked"] = [{"chunk_id": c, "what": "income statement, no such line"} for c in statement_chunks]
    return out


def latest_10q(ctx: Context, company_id: str) -> dict | None:
    """The latest 10-Q with numbers (None if there is none)."""
    quarters = sorted((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-Q"
                       and ctx.load_facts(d["doc_id"])), key=lambda d: d["period_end"] or "", reverse=True)
    return quarters[0] if quarters else None


def has_annual(ctx: Context, company_id: str) -> bool:
    return any(d["company_id"] == company_id and d["doc_type"] == "10-K" and ctx.load_facts(d["doc_id"])
               for d in ctx.documents)


def ttm_for(ctx: Context, company_id: str) -> dict:
    """The company's TTM: the latest 10-Q with numbers + the 10-K of the prior fiscal year. {'ttm': ..., 'why': reason it cannot be used}."""
    check_company(ctx, company_id)
    quarters = sorted((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-Q"
                       and ctx.load_facts(d["doc_id"])), key=lambda d: d["period_end"] or "", reverse=True)
    if not quarters:
        return {"ttm": None, "why": "no 10-Q with numbers"}
    q = quarters[0]
    annual = next((d for d in ctx.documents if d["company_id"] == company_id and d["doc_type"] == "10-K"
                   and d["fiscal_year"] == q["fiscal_year"] - 1 and ctx.load_facts(d["doc_id"])), None)
    if annual is None:
        return {"ttm": None, "why": f"needs the FY{q['fiscal_year'] - 1} 10-K to go with {q['doc_id']}"}
    t = build_ttm(ctx.load_facts(annual["doc_id"]), annual, ctx.load_facts(q["doc_id"]), q)
    if t["problems"]:
        return {"ttm": None, "why": "; ".join(t["problems"])}
    return {"ttm": {**t, "annual": annual, "quarter": q}, "why": None}


def company_block(ctx: Context, company_id: str, metrics: list[str], fiscal_year: int | None,
                  basis: str = "fiscal_year"):
    """basis: 'ttm' (last twelve months), 'fiscal_year' (one 10-K year), 'quarter' (latest 10-Q quarter vs the same quarter last year).

    resolve_basis picks it.
    """
    if basis == "quarter":
        check_company(ctx, company_id)
        q = latest_10q(ctx, company_id)
        if q is None:
            raise ToolError(f"no 10-Q with numbers for {company_id}", try_basis="fiscal_year")
        facts = latest_quarter(ctx.load_facts(q["doc_id"]))  # three-month columns only, so they do not mix with nine-month year-to-date
        months = facts[0].get("months") or 12
        computed = company_metrics(facts, q)
        statement_chunks = sorted({f["chunk_id"] for f in facts})
        return {"company_id": company_id, "company": q.get("company"), "basis": "quarter",
                "period": f"{months} months to {q['period_end']} vs the same {months} months a year earlier "
                          "(10-Q, unaudited; cash flow metrics are not available on this basis)",
                "doc_id": q["doc_id"], "fiscal_year": q["fiscal_year"], "period_end": q["period_end"],
                "period_source": document_ref(q["doc_id"]),
                "metrics": [metric_view(computed[m], statement_chunks) for m in metrics if m in computed]}, computed
    if basis == "ttm":
        found = ttm_for(ctx, company_id)
        if not found["ttm"]:
            raise ToolError(f"no TTM for {company_id}: {found['why']}", try_basis="fiscal_year")
        t = found["ttm"]
        computed = ttm_metrics(t)
        statement_chunks = sorted({f["chunk_id"] for f in t["facts"] if f["statement"] == "income_statement"})
        q, annual = t["quarter"], t["annual"]
        return {"company_id": company_id, "company": q.get("company"), "basis": "ttm",
                "period": f"TTM to {q['period_end']} (FY{annual['fiscal_year']} 10-K + {t['months']} months "
                          f"FY{q['fiscal_year']} - {t['months']} months FY{annual['fiscal_year']})",
                "doc_id": q["doc_id"], "fiscal_year": q["fiscal_year"], "period_end": q["period_end"],
                "period_source": document_ref(q["doc_id"]),
                "metrics": [metric_view(computed[m], statement_chunks) for m in metrics if m in computed]}, computed
    doc = annual_report(ctx, company_id, fiscal_year)
    facts = ctx.load_facts(doc["doc_id"])
    computed = company_metrics(facts, doc, fiscal_year)
    statement_chunks = sorted({f["chunk_id"] for f in facts if f["statement"] == "income_statement"})
    year = next(iter(computed.values())).fiscal_year if computed else doc["fiscal_year"]
    block = {"company_id": company_id, "company": doc.get("company"), "basis": "fiscal_year",
             "period": f"FY{year}" + (f" (ends {doc['period_end']})" if doc.get("period_end") else ""),
             "doc_id": doc["doc_id"], "fiscal_year": year,
             "period_end": doc.get("period_end"), "period_source": document_ref(doc["doc_id"]),
             "metrics": [metric_view(computed[m], statement_chunks) for m in metrics if m in computed]}
    return block, computed


def resolve_basis(ctx: Context, company_ids: list[str], basis: str | None,
                  fiscal_year: int | None = None) -> tuple[str, str | None]:
    """(basis to use, explanation). A comparison needs the same basis for every company (TTM and fiscal year never mixed).

    auto: TTM if every company has TTM; if any lacks it, fiscal year for all (decision 048, the rule set in 10-1).
    A given year means fiscal year.
    """
    basis = basis or "auto"
    if basis not in BASES:
        raise ToolError(f"unknown basis '{basis}'", known_bases=BASES)
    if fiscal_year is not None or basis == "fiscal_year":
        return "fiscal_year", None
    if basis in ("ttm", "quarter"):
        return basis, None
    missing = {c: ttm_for(ctx, c)["why"] for c in company_ids}
    missing = {c: why for c, why in missing.items() if why}
    if not missing:
        return "ttm", "Compared on trailing twelve months (latest 10-Q)."
    # Order: TTM -> fiscal year -> latest quarter (decision 062). Numbers covering different lengths of time are never mixed
    no_annual = [c for c in company_ids if not has_annual(ctx, c)]
    if no_annual and all(latest_10q(ctx, c) for c in company_ids):
        return "quarter", (f"{', '.join(no_annual)} {'has' if len(no_annual) == 1 else 'have'} no 10-K here, so all "
                           "companies are compared on their latest quarter (3 months, 10-Q, unaudited) against "
                           "the same quarter a year earlier.")
    # List the companies that have it and those that don't separately, so it is not read as 'none have it' (the model really copied it that way)
    have = [c for c in company_ids if c not in missing]
    lacking = "; ".join(f"{c} ({why})" for c, why in missing.items())
    head = f"TTM is available for {', '.join(have)} but not for {lacking}" if have else f"TTM is not available for {lacking}"
    return "fiscal_year", f"{head}, so all companies are compared by fiscal year."


# --- Tools -------------------------------------------------------------------------------------

def list_companies(ctx: Context) -> dict:
    companies = {}
    for d in sorted(ctx.documents, key=lambda d: (d["company_id"], -(d["fiscal_year"] or 0))):
        c = companies.setdefault(d["company_id"], {"company_id": d["company_id"], "company": d.get("company"),
                                                   "documents": []})
        c["documents"].append({"doc_id": d["doc_id"], "doc_type": d["doc_type"], "fiscal_year": d["fiscal_year"],
                               "period_end": d.get("period_end"),
                               "has_numbers": d["doc_type"] in ("10-K", "10-Q") and bool(ctx.load_facts(d["doc_id"]))})
    return {"companies": list(companies.values()), "metrics": {k: v[1] for k, v in DEFINITIONS.items()}}


def get_metrics(ctx: Context, company_id: str, metrics: list[str], fiscal_year: int | None = None,
                basis: str | None = None) -> dict:
    metrics = check_metrics(metrics)
    check_company(ctx, company_id)
    chosen, note = resolve_basis(ctx, [company_id], basis, fiscal_year)
    block, _ = company_block(ctx, company_id, metrics, fiscal_year, chosen)
    if note and chosen == "ttm":
        block["basis_note"] = note
    return block


def compare_metrics(ctx: Context, company_ids: list[str], metrics: list[str], basis: str | None = None) -> dict:
    """Compute the same metric for each company on the same basis (TTM or fiscal year) and judge period mismatches in one place.

    Calling get_metrics per company gives the same numbers. Why a separate tool: it picks the basis identically for every company,
    and attaches the period warning (compare_periods) to the result so the LLM does not forget it.
    """
    metrics = check_metrics(metrics)
    company_ids = list(dict.fromkeys(company_ids))
    if not 2 <= len(company_ids) <= MAX_COMPANIES:
        raise ToolError(f"compare needs 2 to {MAX_COMPANIES} companies, got {len(company_ids)}")
    for c in company_ids:
        check_company(ctx, c)
    chosen, note = resolve_basis(ctx, company_ids, basis)
    blocks, sets, failed = [], [], []
    for c in company_ids:
        try:
            block, computed = company_block(ctx, c, metrics, None, chosen)
        except ToolError as e:  # show the rest even if one company is missing, along with what is missing
            failed.append({"company_id": c, **e.payload})
            continue
        blocks.append(block)
        sets.append(computed)
    periods = compare_periods(sets) if sets else {"periods": [], "max_offset_months": 0, "warning": None}
    out = {"basis": chosen, "basis_note": note, "companies": blocks, "period_warning": periods["warning"],
           "max_offset_months": periods["max_offset_months"]}
    if failed:
        out["unavailable"] = failed
    return out


def explain_change(ctx: Context, company_id: str, fiscal_year: int | None = None) -> dict:
    """Why net income changed from the prior year: contribution of each income statement line (sum = change in net income). Diluted EPS breakdown too."""
    doc = annual_report(ctx, company_id, fiscal_year)
    facts = ctx.load_facts(doc["doc_id"])
    try:
        b = net_income_bridge(facts, fiscal_year)
    except (KeyError, ValueError) as e:
        raise ToolError(f"cannot build the bridge for {doc['doc_id']}: {e}") from e
    drivers = sorted(b["drivers"], key=lambda d: -abs(d["contribution"]))
    out = {
        "company_id": company_id, "doc_id": doc["doc_id"], "fiscal_year": b["year"], "prior_year": b["prior_year"],
        "unit": next((f["unit"] for f in facts if f["item"] == b["target"]), None),
        "explains": b["target"],  # net_income or net_income_attributable (the parent's share)
        "net_income": b["net_income"], "net_income_prior": b["net_income_prior"], "change": b["change"],
        "drivers": [{"item": d["item"], "label": d["label"], "prior": d["prior"], "current": d["current"],
                     "contribution": d["contribution"], "page": d["page"], "chunk_id": d["chunk_id"]}
                    for d in drivers if d["contribution"] != 0],
        "note": "contribution > 0 raised net income. Contributions add up to the change.",
    }
    try:
        e = eps_bridge(facts, b["year"])
        out["eps_diluted"] = {"current": e["eps"], "prior": e["eps_prior"], "reported_change": e["reported_change"],
                              "net_income_effect": round(e["effects"]["net_income"], 3),
                              "share_count_effect": round(e["effects"]["shares"], 3),
                              "shares_diluted": e["shares"], "shares_diluted_prior": e["shares_prior"]}
    except (KeyError, ValueError):
        pass  # the EPS breakdown is extra: the bridge works without it
    return out


def search_filing(ctx: Context, company_id: str, query: str, k: int = 5) -> dict:
    """Find sentence evidence in the company's documents (management's explanation in MD&A, etc.). get_metrics is more accurate for numbers."""
    check_company(ctx, company_id)
    if ctx.search is None:
        raise ToolError("search is not available")
    hits = ctx.search(company_id, query, k)
    return {"company_id": company_id, "query": query,
            "results": [{"doc_id": h["doc_id"], "page": h["page"], "chunk_id": h["chunk_id"],
                         "heading": h.get("heading"), "text": h["text"][:SEARCH_TEXT_CHARS]} for h in hits]}


# --- Schema shown to the LLM -----------------------------------------------------------------------
# Written by hand: OpenAI strict mode needs every property required and additionalProperties false.
# Optional inputs use a nullable type ("type": ["integer", "null"]).

def _metric_list() -> dict:
    return {"type": "array", "items": {"type": "string", "enum": list(DEFINITIONS)},
            "description": "Metric names. " + "; ".join(f"{k}: {v[1]}" for k, v in DEFINITIONS.items())}


def _year() -> dict:
    return {"type": ["integer", "null"], "description": "Fiscal year of the annual report. null = the latest."}


def _basis() -> dict:
    return {"type": "string", "enum": BASES,
            "description": "ttm = trailing twelve months (latest 10-K + latest 10-Q year to date - same period a year "
                           "earlier); fiscal_year = one fiscal year from a 10-K; quarter = the latest 10-Q quarter "
                           "(3 months) vs the same quarter a year earlier, unaudited, no cash flow metrics; auto = "
                           "ttm when every company has it, else fiscal_year when every company has a 10-K, else "
                           "quarter when every company has a 10-Q. Use fiscal_year when the user names a fiscal "
                           "year or asks about the annual report; ttm or auto for 'latest', 'current', 'now'."}


def _object(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


SPECS = {
    "list_companies": (
        "List the companies and filings (10-K, 10-Q, proxy) available, with fiscal years and period end dates, and the metric "
        "names. Use it when the user names a company you cannot match to a company_id.",
        lambda ids: _object({}),
        lambda ctx, a: list_companies(ctx),
    ),
    "get_metrics": (
        "Metrics for ONE company, computed by code from the financial statements: trailing twelve months (10-K + "
        "10-Q), one fiscal year (10-K) or the latest quarter (10-Q), see basis. Each value comes with its period and source pages. "
        "value null means not available; read 'reason'.",
        lambda ids: _object({"company_id": {"type": "string", "enum": ids}, "metrics": _metric_list(),
                             "fiscal_year": _year(), "basis": _basis()}),
        lambda ctx, a: get_metrics(ctx, a["company_id"], a["metrics"], a.get("fiscal_year"), a.get("basis")),
    ),
    "compare_metrics": (
        "Compare the same metrics across 2 to 5 companies on the same basis (TTM, fiscal year or quarter). Always use this "
        "(not get_metrics per company) to compare companies: it picks one basis for all and reports when periods "
        "end months apart.",
        lambda ids: _object({"company_ids": {"type": "array", "items": {"type": "string", "enum": ids}},
                             "metrics": _metric_list(), "basis": _basis()}),
        lambda ctx, a: compare_metrics(ctx, a["company_ids"], a["metrics"], a.get("basis")),
    ),
    "explain_change": (
        "Why net income changed vs the prior year, for ONE company: the contribution of each income statement "
        "line (revenue, costs, expenses, taxes, ...), adding up exactly to the change, plus the diluted EPS split.",
        lambda ids: _object({"company_id": {"type": "string", "enum": ids}, "fiscal_year": _year()}),
        lambda ctx, a: explain_change(ctx, a["company_id"], a.get("fiscal_year")),
    ),
    "search_filing": (
        "Search ONE company's filings for text evidence: management's explanations, risks, segments, guidance. "
        "Use for 'why' and qualitative questions. For numbers prefer get_metrics or explain_change.",
        lambda ids: _object({"company_id": {"type": "string", "enum": ids},
                             "query": {"type": "string", "description": "What to look for, in English."}}),
        lambda ctx, a: search_filing(ctx, a["company_id"], a["query"]),
    ),
}


def tool_schemas(ctx: Context) -> list[dict]:
    """The tools argument for the OpenAI Responses API. The company id enum is rebuilt from the registered companies each time."""
    ids = ctx.company_ids()
    tools = []
    for name, (description, schema, _) in SPECS.items():
        if name == "search_filing" and ctx.search is None:
            continue
        tools.append({"type": "function", "name": name, "description": description,
                      "parameters": schema(ids), "strict": True})
    return tools


def call_tool(ctx: Context, name: str, arguments: str | dict) -> dict:
    """Call the tool the LLM picked. Always returns a dict, whatever happens (so the loop never stops)."""
    if name not in SPECS:
        return {"error": f"unknown tool '{name}'", "known_tools": list(SPECS)}
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
    except json.JSONDecodeError as e:
        return {"error": f"arguments are not valid JSON: {e}"}
    try:
        return SPECS[name][2](ctx, args)
    except ToolError as e:
        return e.payload
    except KeyError as e:
        return {"error": f"missing argument {e}"}