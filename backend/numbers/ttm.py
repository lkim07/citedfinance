"""TTM (trailing twelve months) numbers (Phase 10-6, decision 048).

    TTM = the latest 10-K's full year + the 10-Q's year-to-date - the 10-Q's same period last year

10-Qs have no fourth quarter (Q4 exists only inside the 10-K's full year). So the formula above is used instead of adding four quarters.
One 10-K and one 10-Q from the following year are enough, because the 10-Q carries last year's same period as a comparison column.

What it guards:
- Only total lines are computed. A 10-Q can 'reclassify last year's numbers the way this year reports them' (Valero 10-Q p9),
  so detail items (cost components, etc.) may be defined differently from the 10-K. Totals barely change under reclassification.
- The three numbers must share a unit. If any is missing, that item is not computed (not treated as 0).
- Computed TTMs are checked against each other (net income = pretax income - taxes, etc.). If they fail, something was reclassified or misread: TTM is not used.
- EPS is approximate: share counts differ by quarter, so the sum of EPS differs from 'annual net income / annual shares'.
  It is computed the industry way (sum of quarterly EPS) and labelled as such.
"""

from metrics import Metric, company_metrics

ITEMS = {
    "income_statement": ["net_revenue", "cost_of_products_sold", "gross_profit", "rd_e", "sg_a", "marketing_selling",
                         "general_admin", "operating_income", "interest_expense", "other_income_net", "pretax_income",
                         "tax_provision", "net_income", "noncontrolling_interests", "net_income_attributable",
                         "eps_basic", "eps_diluted"],
    "cash_flow": ["net_income", "depreciation_amortization", "share_based_compensation", "operating_cash_flow",
                  "capital_expenditures", "share_repurchases", "dividends_paid"],
}
# Share counts are not added or subtracted: use the weighted average shares of the latest quarter (3 months)
LATEST = {"income_statement": ["shares_basic", "shares_diluted"]}
EPS_NOTE = "TTM EPS = sum of quarterly EPS (an approximation: share counts change each quarter)"
CHECKS = [  # (result, [(sign, item)]): must hold among TTMs too
    ("net_income", [(1, "pretax_income"), (-1, "tax_provision")]),
    ("net_income_attributable", [(1, "net_income"), (-1, "noncontrolling_interests")]),
]


def _index(facts: list[dict]) -> dict:
    return {(f["statement"], f["item"], f["period"], f.get("months") or 12): f for f in facts}


def _ref(f: dict) -> dict:
    keys = ("doc_id", "item", "label", "period", "months", "period_end", "value", "unit", "page", "chunk_id")
    return {k: f.get(k) for k in keys}


def build_ttm(annual_facts: list[dict], annual_doc: dict, quarter_facts: list[dict], quarter_doc: dict) -> dict:
    """{'facts': TTM numbers, 'doc': document info for metric calculation, 'problems': reasons it cannot be used, 'months': 10-Q year-to-date months}.

    One TTM number = period (the 10-Q's fiscal year), months 12, period_end (the 10-Q's period end). sources holds the three inputs.
    """
    fy = quarter_doc["fiscal_year"]
    problems = []
    if annual_doc["fiscal_year"] != fy - 1:
        problems.append(f"needs the FY{fy - 1} 10-K; have FY{annual_doc['fiscal_year']}")
    q = _index(quarter_facts)
    a = _index(annual_facts)
    ytd = max((k[3] for k in q if k[0] == "income_statement" and k[3] != 12), default=None)
    if ytd is None:
        problems.append(f"{quarter_doc['doc_id']} has no year-to-date columns")
    if problems:
        return {"facts": [], "doc": None, "problems": problems, "months": ytd}

    out = []
    for statement, items in ITEMS.items():
        for item in items:
            year_total, now, before = (a.get((statement, item, fy - 1, 12)), q.get((statement, item, fy, ytd)),
                                       q.get((statement, item, fy - 1, ytd)))
            if not (year_total and now and before):
                continue
            if len({year_total["unit"], now["unit"], before["unit"]}) != 1:
                problems.append(f"{statement} {item}: units differ ({year_total['unit']}, {now['unit']})")
                continue
            value = year_total["value"] + now["value"] - before["value"]
            out.append({
                "doc_id": quarter_doc["doc_id"], "statement": statement, "item": item, "label": now["label"],
                "period": fy, "months": 12, "period_end": quarter_doc["period_end"],
                "value": round(value, 4) if now["unit"] == "USD_per_share" else value, "unit": now["unit"],
                "page": now["page"], "chunk_id": now["chunk_id"],  # highlight: that row in the latest document (the 10-Q)
                "sources": [_ref(year_total), _ref(now), _ref(before)],
                "note": EPS_NOTE if item.startswith("eps_") else None,
            })
    for statement, items in LATEST.items():
        for item in items:
            if f := q.get((statement, item, fy, 3)):
                out.append({**f, "months": 12, "period_end": quarter_doc["period_end"], "sources": [_ref(f)],
                            "note": "weighted-average shares of the latest quarter"})

    v = {(f["statement"], f["item"]): f["value"] for f in out if f["statement"] == "income_statement"}
    for total, parts in CHECKS:
        if ("income_statement", total) in v and all(("income_statement", i) in v for _, i in parts):
            computed = sum(sign * v[("income_statement", i)] for sign, i in parts)
            if abs(computed - v[("income_statement", total)]) > 2:
                problems.append(f"TTM {total} {v[('income_statement', total)]:,.0f} vs computed {computed:,.0f} "
                                "(prior-year figures may have been reclassified)")
    doc = {**quarter_doc, "fiscal_year": fy, "basis": "ttm"}
    return {"facts": out if not problems else [], "doc": doc if not problems else None,
            "problems": problems, "months": ytd}


NOT_FOR_TTM = {"revenue_growth": "needs the prior-year TTM (the 10-Q from a year earlier)",
               "eps_growth": "needs the prior-year TTM (the 10-Q from a year earlier)"}


def ttm_metrics(ttm: dict) -> dict[str, Metric]:
    """Metrics from TTM numbers. Growth rates are not computed without a TTM from a year earlier (only like periods are compared)."""
    metrics = company_metrics(ttm["facts"], ttm["doc"], ttm["doc"]["fiscal_year"])
    for name, why in NOT_FOR_TTM.items():
        if name in metrics:
            m = metrics[name]
            m.value, m.reason, m.note, m.inputs = None, "not_available", why, []
    for name in ("eps_diluted",):
        if name in metrics and metrics[name].value is not None:
            metrics[name].note = EPS_NOTE
    return metrics