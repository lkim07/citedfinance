"""Report summary: key metrics and the net income waterfall (Phase 8-4).

Every number comes from the number tables (decision 022) and the bridge (decision 023). No LLM.
These functions are pure (tested without Milvus or PDFs). service.report_summary() adds the highlights.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "numbers"))
from bridge import net_income_bridge, statement  # noqa: E402

KPIS = [  # (item, display name, kind)
    ("net_revenue", "Net revenue", "usd"),
    ("gross_margin", "Gross margin", "pct"),
    ("operating_income", "Operating income", "usd"),
    ("net_income", "Net income", "usd"),
    ("eps_diluted", "Diluted EPS", "per_share"),
]


def pdf_text(value: float, unit: str) -> str:
    """As printed in the PDF: 2,273 / 8.66. Negatives are printed in parentheses, so search for the absolute value."""
    return f"{abs(value):.2f}" if unit == "USD_per_share" else f"{abs(value):,.0f}"


def kpis(facts: list[dict], year: int) -> list[dict]:
    income = {(f["item"], f["period"]): f for f in statement(facts, "income_statement")}
    out = []
    for item, name, kind in KPIS:
        if item == "gross_margin":  # a ratio not on the income statement: computed in code
            margins = [gross_margin(income, y) for y in (year, year - 1)]
            if None in margins:  # if either year is missing, dropping the card beats showing 0%
                continue
            (cur, used), (prev, _) = margins
            out.append({"item": item, "name": name, "kind": kind, "unit": "percent", "current": round(cur, 1),
                        "prior": round(prev, 1), "change": round(cur - prev, 1), "computed": True, "facts": used})
            continue
        source = item
        if item == "net_income" and ("net_income_attributable", year) in income \
                and ("net_income_attributable", year - 1) in income:
            source = "net_income_attributable"  # companies with noncontrolling interests: the shareholders' share (same basis as EPS)
        cur, prev = income[(source, year)], income[(source, year - 1)]
        change = cur["value"] - prev["value"]
        # The unit travels with the number (AMAT in millions, Lam in thousands of dollars). Only the screen converts it for display,
        # because highlighting in the PDF has to search for the original number ("18,435,591") (decision 038)
        out.append({"item": item, "name": name, "kind": kind, "unit": cur["unit"],
                    "current": cur["value"], "prior": prev["value"],
                    "change": round(change, 2),
                    "change_pct": round(change / abs(prev["value"]) * 100, 1) if prev["value"] else None,
                    "computed": False, "facts": [cur]})
    return out


def gross_margin(income: dict, year: int) -> tuple[float, list[dict]] | None:
    """Gross profit / revenue. Without a gross profit line, (revenue - cost of revenue) / revenue (Valero)."""
    rev = income.get(("net_revenue", year))
    if not rev or not rev["value"]:
        return None
    if gp := income.get(("gross_profit", year)):
        return gp["value"] / rev["value"] * 100, [gp, rev]
    if cost := income.get(("cost_of_products_sold", year)):
        return (rev["value"] - cost["value"]) / rev["value"] * 100, [rev, cost]
    return None


def waterfall(facts: list[dict], year: int) -> dict:
    """Compute each bar's start and end height (cumulative). The screen only draws them."""
    b = net_income_bridge(facts, year)
    income = {(f["item"], f["period"]): f for f in statement(facts, "income_statement")}
    target = b["target"]  # with noncontrolling interests, 'net income attributable to shareholders' is at both ends
    bars = [{"item": target, "label": f"FY{b['prior_year']} net income", "kind": "total",
             "start": 0, "end": b["net_income_prior"], "value": b["net_income_prior"],
             "fact": income[(target, b["prior_year"])]}]
    running = b["net_income_prior"]
    # Bars are ordered by size of contribution (the bridge's sort order): the biggest driver comes first on the left
    for d in b["drivers"]:
        if d["contribution"] == 0:
            continue
        fact = income.get((d["item"], year)) or income.get((d["item"], year - 1))
        if d["current"] == 0 and (d["item"], year - 1) in income:  # if this year is — (0), find the row by last year's value
            fact = income[(d["item"], year - 1)]
        bars.append({"item": d["item"], "label": d["label"].split(": ")[-1], "kind": "up" if d["contribution"] > 0 else "down",
                     "start": running, "end": running + d["contribution"], "value": d["contribution"],
                     "current": d["current"], "prior": d["prior"], "fact": fact,
                     "question": why_question(d, year)})
        running += d["contribution"]
    bars.append({"item": target, "label": f"FY{year} net income", "kind": "total",
                 "start": 0, "end": b["net_income"], "value": b["net_income"],
                 "fact": income[(target, year)]})
    return {"year": year, "prior_year": b["prior_year"], "change": b["change"], "bars": bars,
            "unit": income[(target, year)]["unit"]}


def why_question(driver: dict, year: int) -> str:
    """The question the "Why?" button next to a bar passes to the Ask tab. It asks for that item's cause, not the bridge breakdown."""
    label = driver["label"].split(": ")[-1]
    direction = "increase" if driver["current"] > driver["prior"] else "decrease"
    return f"Why did {label[0].lower() + label[1:]} {direction} in fiscal {year}?"