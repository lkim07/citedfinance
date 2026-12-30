"""Comparable metrics for one company-year, computed by code (Phase 10-1, decision 042).

Why code and not the LLM: amounts come in different units (AMAT USD millions, Lam USD thousands),
LLM arithmetic on big numbers slips, and the answer's number check (decision 024) can only verify a
ratio that a tool returned. So every metric carries its value, its unit, the period it covers and the
statement facts it was computed from (for highlights and grounding).

Periods: each metric uses one 10-K, fiscal year Y and Y-1 from the same report (decision 023).
`period_end` comes from the registry. Comparing companies whose fiscal years end months apart is
allowed but flagged (`compare_periods`). TTM from 10-Qs: ttm.py (Phase 10-6).

    uv run --project backend python backend/numbers/metrics.py --doc amat-10k-fy2025 --doc lrcx-10k-fy2025
"""

from dataclasses import asdict, dataclass, field
from datetime import date

SCALE = {"USD_millions": 1e6, "USD_thousands": 1e3, "USD_billions": 1e9}
OFFSET_WARN_MONTHS = 3  # fiscal year ends further apart than this add a warning to comparisons

# Name, unit, description. The screen and the agent see the same definitions
DEFINITIONS = {
    "revenue": ("USD", "Revenue (net sales) for the fiscal year"),
    "revenue_growth": ("percent", "Revenue change vs the prior fiscal year, same report"),
    "gross_margin": ("percent", "Gross profit / revenue (revenue minus cost of revenue when no gross profit line)"),
    "operating_margin": ("percent", "Operating income / revenue"),
    "net_margin": ("percent", "Net income attributable to shareholders / revenue"),
    "ebitda": ("USD", "Operating income plus depreciation and amortization (from the cash flow statement). "
                      "Not a GAAP measure: computed here, not reported; a company's own adjusted EBITDA may differ"),
    "ebitda_margin": ("percent", "EBITDA / revenue"),
    "rd_intensity": ("percent", "Research and development expense / revenue"),
    "effective_tax_rate": ("percent", "Income tax expense / income before taxes"),
    "eps_diluted": ("USD_per_share", "Diluted earnings per share"),
    "eps_growth": ("percent", "Diluted EPS change vs the prior fiscal year"),
    "free_cash_flow": ("USD", "Cash from operations minus capital expenditures"),
    "fcf_margin": ("percent", "Free cash flow / revenue"),
    "shareholder_returns": ("USD", "Share repurchases plus dividends paid"),
    "returns_to_fcf": ("percent", "Shareholder returns / free cash flow"),
}


@dataclass
class Metric:
    name: str
    value: float | None  # None means the reason is in reason
    unit: str  # 'USD' (actual dollars), 'percent', 'USD_per_share'
    company_id: str
    doc_id: str
    fiscal_year: int
    period_end: str | None
    inputs: list[dict] = field(default_factory=list)  # statement numbers used in the calculation (with chunk ids)
    reason: str | None = None  # 'not_reported' | 'missing' | 'not_meaningful'
    note: str | None = None  # when the definition differs by company (e.g. no gross profit line, so revenue - cost of revenue)


def to_usd(value: float, unit: str) -> float:
    """Statement units -> actual dollars. Ratios and per-share amounts stay as is."""
    return value * SCALE.get(unit, 1)


def _pct(num: float, den: float) -> float | None:
    return None if not den else round(num / den * 100, 1)


class _Facts:
    def __init__(self, facts: list[dict]):
        self.by = {}
        for f in facts:
            self.by[(f["statement"], f["item"], f["period"])] = f

    def get(self, item: str, year: int, statement: str = "income_statement") -> dict | None:
        return self.by.get((statement, item, year))


def company_metrics(facts: list[dict], doc: dict, year: int | None = None) -> dict[str, Metric]:
    """Compute every metric from one document's (10-K's) numbers. Without year, the report's latest year."""
    years = sorted({f["period"] for f in facts if f["statement"] == "income_statement"})
    if not years:
        return {}
    year = year or years[-1]
    fx = _Facts(facts)
    base = {"company_id": doc.get("company_id"), "doc_id": doc["doc_id"], "fiscal_year": year,
            "period_end": doc.get("period_end") if year == doc.get("fiscal_year") else None}
    out: dict[str, Metric] = {}

    def put(name, value, inputs, reason=None, note=None):
        unit = DEFINITIONS[name][0]
        used = [f for f in inputs if f]
        if value is None and reason is None:
            reason = "missing"
        out[name] = Metric(name, value, unit, inputs=[_fact_ref(f) for f in used], reason=reason, note=note, **base)

    rev, rev0 = fx.get("net_revenue", year), fx.get("net_revenue", year - 1)
    R = rev and to_usd(rev["value"], rev["unit"])
    put("revenue", R, [rev])
    put("revenue_growth", rev and rev0 and _pct(rev["value"] - rev0["value"], rev0["value"]), [rev, rev0])

    gp, cost = fx.get("gross_profit", year), fx.get("cost_of_products_sold", year)
    if rev and gp:
        put("gross_margin", _pct(gp["value"], rev["value"]), [gp, rev])
    elif rev and cost:
        # Companies without a gross profit line (refiners, etc.): revenue - reported cost of revenue. What the cost includes differs by company
        put("gross_margin", _pct(rev["value"] - cost["value"], rev["value"]), [rev, cost],
            note="computed as revenue minus reported cost of revenue; cost definitions differ by company")
    else:
        put("gross_margin", None, [rev], reason="not_reported")

    op = fx.get("operating_income", year)
    put("operating_margin", rev and op and _pct(op["value"], rev["value"]), [op, rev])

    # EBITDA: a metric not reported in the 10-K (non-GAAP). Users ask for it often (eval t03): instead of letting the LLM assemble it from search,
    # code computes it. Depreciation is a cash flow statement line: companies that split it inside costs, like refiners, still have the total
    da = fx.get("depreciation_amortization", year, "cash_flow")
    note = "computed as operating income plus depreciation and amortization; not reported in the 10-K"
    ebitda = to_usd(op["value"], op["unit"]) + to_usd(da["value"], da["unit"]) if op and da else None
    put("ebitda", ebitda, [op, da], note=note if ebitda is not None else None)
    put("ebitda_margin", _pct(ebitda, R) if ebitda is not None and R else None, [op, da, rev],
        note=note if ebitda is not None else None)

    # Net income attributable to shareholders: companies with minority interests use the attributable line (Valero)
    ni = fx.get("net_income_attributable", year) or fx.get("net_income", year)
    put("net_margin", rev and ni and _pct(ni["value"], rev["value"]), [ni, rev])

    rd = fx.get("rd_e", year)
    if rd is None:
        put("rd_intensity", None, [], reason="not_reported")  # not treated as 0: it was not reported
    else:
        put("rd_intensity", rev and _pct(rd["value"], rev["value"]), [rd, rev])

    tax, pre = fx.get("tax_provision", year), fx.get("pretax_income", year)
    put("effective_tax_rate", tax and pre and _pct(tax["value"], pre["value"]), [tax, pre])

    eps, eps0 = fx.get("eps_diluted", year), fx.get("eps_diluted", year - 1)
    put("eps_diluted", eps and eps["value"], [eps])
    if eps and eps0 and eps0["value"] <= 0:
        put("eps_growth", None, [eps, eps0], reason="not_meaningful")  # growth from a loss is meaningless
    else:
        put("eps_growth", eps and eps0 and _pct(eps["value"] - eps0["value"], eps0["value"]), [eps, eps0])

    cfo = fx.get("operating_cash_flow", year, "cash_flow")
    capex = fx.get("capital_expenditures", year, "cash_flow")
    fcf = None
    if cfo and capex:  # on the cash flow statement capital expenditures are negative (parentheses)
        fcf = to_usd(cfo["value"], cfo["unit"]) - abs(to_usd(capex["value"], capex["unit"]))
        put("free_cash_flow", fcf, [cfo, capex])
    else:
        put("free_cash_flow", None, [cfo, capex])
    put("fcf_margin", _pct(fcf, R) if fcf is not None and R else None, [cfo, capex, rev])

    buy = fx.get("share_repurchases", year, "cash_flow")
    div = fx.get("dividends_paid", year, "cash_flow")
    if buy and div:
        ret = abs(to_usd(buy["value"], buy["unit"])) + abs(to_usd(div["value"], div["unit"]))
        put("shareholder_returns", ret, [buy, div])
        if fcf is not None and fcf > 0:
            put("returns_to_fcf", _pct(ret, fcf), [buy, div, cfo, capex])
        else:
            put("returns_to_fcf", None, [buy, div, cfo, capex], reason="not_meaningful" if fcf is not None else None)
    else:
        put("shareholder_returns", None, [buy, div])
        put("returns_to_fcf", None, [buy, div])
    return out


def _fact_ref(f: dict) -> dict:
    ref = {k: f.get(k) for k in ("doc_id", "item", "label", "period", "months", "value", "unit", "page", "chunk_id")}
    if f.get("sources"):  # a TTM number: its inputs (10-K full year, 10-Q this year-to-date, 10-Q last year-to-date)
        ref["sources"] = f["sources"]
    return ref


def months_between(a: str, b: str) -> int:
    da, db = date.fromisoformat(a), date.fromisoformat(b)
    return abs((da.year - db.year) * 12 + (da.month - db.month))


def compare_periods(metric_sets: list[dict[str, Metric]]) -> dict:
    """How far apart the companies' periods are. Over 3 months returns a warning sentence (the agent puts it in the answer)."""
    ends = []
    for ms in metric_sets:
        m = next(iter(ms.values()), None)
        if m:
            ends.append({"company_id": m.company_id, "fiscal_year": m.fiscal_year, "period_end": m.period_end})
    known = [e for e in ends if e["period_end"]]
    offset = max((months_between(a["period_end"], b["period_end"]) for a in known for b in known), default=0)
    warning = None
    if offset > OFFSET_WARN_MONTHS:
        listed = ", ".join(f"{e['company_id']} FY{e['fiscal_year']} ends {e['period_end']}" for e in known)
        warning = (f"Fiscal years end up to {offset} months apart ({listed}). Ratios are comparable; "
                   "growth rates cover different months.")
    return {"periods": ends, "max_offset_months": offset, "warning": warning}


def as_dict(m: Metric) -> dict:
    return asdict(m)


def main() -> None:
    import argparse
    import sqlite3
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
    from paths import APP_DB, NUMBERS_DB

    parser = argparse.ArgumentParser(description="comparable metrics per 10-K")
    parser.add_argument("--doc", action="append", required=True)
    parser.add_argument("--numbers-db", default=str(NUMBERS_DB))
    parser.add_argument("--app-db", default=str(APP_DB))
    args = parser.parse_args()
    facts_db, app_db = sqlite3.connect(args.numbers_db), sqlite3.connect(args.app_db)
    facts_db.row_factory = app_db.row_factory = sqlite3.Row
    sets = []
    for doc_id in args.doc:
        doc = app_db.execute("SELECT doc_id, company_id, fiscal_year, period_end FROM documents WHERE doc_id = ?",
                             (doc_id,)).fetchone()
        facts = [dict(r) for r in facts_db.execute("SELECT * FROM facts WHERE doc_id = ?", (doc_id,))]
        if not doc or not facts:
            print(f"{doc_id}: no document or no facts")
            continue
        ms = company_metrics(facts, dict(doc))
        sets.append(ms)
        print(f"\n{doc_id} (FY{doc['fiscal_year']}, ends {doc['period_end']})")
        for m in ms.values():
            shown = ("—" if m.value is None else f"{m.value:,.1f}%" if m.unit == "percent"
                     else f"${m.value:,.2f}" if m.unit == "USD_per_share" else f"${m.value / 1e9:,.2f}B")
            extra = f"  ({m.reason})" if m.reason else (f"  [{m.note}]" if m.note else "")
            print(f"  {m.name:<20} {shown:>12}{extra}")
    if len(sets) > 1:
        print("\n" + (compare_periods(sets)["warning"] or "fiscal years end within 3 months"))


if __name__ == "__main__":
    main()