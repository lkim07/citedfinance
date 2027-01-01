"""Net income bridge (waterfall): splits the change in net income into contributions by line item. The EPS bridge is here too.

    Change in net income = Σ sign × (this year − last year)
    Expense items have sign −: a higher expense lowers net income.

Rule: both years' values come from the same report (the year-Y report), so they are compared on the same (restated) basis.

Usage:
    uv run --project backend python backend/numbers/bridge.py --doc amat-10k-fy2025
    uv run --project backend python backend/numbers/bridge.py --doc amat-10k-fy2024
"""

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from paths import NUMBERS_DB as DB_PATH  # noqa: E402 - same file as extract.py (Phase 11-2)

# (sign, item): the contributions of these items must add up exactly to the change in net income
NET_INCOME_BRIDGE = [
    (+1, "gross_profit"),
    (-1, "rd_e"),
    (-1, "marketing_selling"),
    (-1, "general_admin"),
    (-1, "sg_a"),  # companies that report SG&A on one line (Lam). AMAT uses the two lines above
    (-1, "restructuring"),
    (-1, "impairment"),  # the three below are Valero (Phase 10-1b)
    (-1, "depreciation_amortization"),
    (-1, "other_operating_expenses"),
    (-1, "interest_expense"),
    (+1, "other_income_net"),
    (-1, "tax_provision"),
    (+1, "discontinued_operations"),  # Broadcom FY2020 (1)
    (-1, "noncontrolling_interests"),  # the two below only when the target is 'attributable to common stock' (bridge_items)
    (-1, "preferred_dividends"),  # Broadcom until FY2022: paid before common stockholders
]
ATTRIBUTABLE_ONLY = {"noncontrolling_interests", "preferred_dividends"}
# Companies without a gross profit line (Valero): two bars, revenue and cost of revenue, instead of a gross profit bar
NO_GROSS_PROFIT = [(+1, "net_revenue"), (-1, "cost_of_products_sold")]
# 0 in a year without the row (or for a company without it). No bar if both years lack it.
# Why it is safe to leave out: below, the sum of contributions is checked against the change in net income
OPTIONAL = {"rd_e", "restructuring", "marketing_selling", "general_admin", "sg_a", "interest_expense",
            "impairment", "depreciation_amortization", "other_operating_expenses", "discontinued_operations"} | ATTRIBUTABLE_ONLY


def target_item(by_key: dict, year: int, prev: int) -> str:
    """The net income the bridge explains. For companies with noncontrolling interests, 'attributable to the parent' (also EPS's numerator)."""
    if ("net_income_attributable", year) in by_key and ("net_income_attributable", prev) in by_key:
        return "net_income_attributable"
    return "net_income"


def bridge_items(by_key: dict, year: int, prev: int) -> list[tuple[int, str]]:
    items = list(NET_INCOME_BRIDGE)
    if not (("gross_profit", year) in by_key and ("gross_profit", prev) in by_key):
        items = NO_GROSS_PROFIT + items[1:]
    if target_item(by_key, year, prev) == "net_income":
        items = [(s, i) for s, i in items if i not in ATTRIBUTABLE_ONLY]
    return items


def load_facts(doc_id: str, db_path: Path = DB_PATH) -> list[dict]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM facts WHERE doc_id = ?", (doc_id,)).fetchall()
    return [dict(r) for r in rows]


def statement(facts: list[dict], name: str) -> list[dict]:
    """Numbers from one statement only. Net income appears on both the income statement and the cash flow statement."""
    return [f for f in facts if f.get("statement", "income_statement") == name]


def latest_quarter(facts: list[dict]) -> list[dict]:
    """From a 10-Q income statement, only the quarter (shortest period, usually 3 months) columns: this year's quarter and the same quarter last year.

    A 10-Q shows the same year twice (3 months, 9 months year-to-date). Passed as is to code that looks up (item, year),
    one silently overwrites the other. Year-to-date length differs by quarter (3, 6, 9 months), so it cannot be compared across documents (decision 062).
    """
    income = statement(facts, "income_statement")
    if not income:
        return []
    shortest = min(f.get("months") or 12 for f in income)
    return [f for f in income if (f.get("months") or 12) == shortest]


def net_income_bridge(facts: list[dict], year: int | None = None) -> dict:
    """facts: the numbers of one report. year: this year (default: that report's latest year)."""
    facts = statement(facts, "income_statement")
    by_key = {(f["item"], f["period"]): f for f in facts}
    year = year or max(f["period"] for f in facts)
    prev = year - 1

    def value(item, period):
        if (item, period) in by_key:
            return by_key[(item, period)]["value"]
        if item in OPTIONAL:
            return 0.0
        raise KeyError(f"missing {item} {period}")

    drivers = []
    target = target_item(by_key, year, prev)
    for sign, item in bridge_items(by_key, year, prev):
        if item in OPTIONAL and (item, year) not in by_key and (item, prev) not in by_key:
            continue
        current, before = value(item, year), value(item, prev)
        fact = by_key.get((item, year)) or by_key.get((item, prev))
        drivers.append({
            "item": item,
            "label": fact["label"] if fact else item,
            "current": current,
            "prior": before,
            "contribution": sign * (current - before) + 0.0,  # + 0.0 turns -0.0 into 0.0
            "page": fact["page"] if fact else None,
            "chunk_id": fact["chunk_id"] if fact else None,
        })

    ni_now, ni_before = value(target, year), value(target, prev)
    total = sum(d["contribution"] for d in drivers)
    change = ni_now - ni_before
    if abs(total - change) > 1.0:  # rounding tolerance of 1
        raise ValueError(f"bridge does not add up: drivers {total:,.0f} vs net income change {change:,.0f}")

    return {
        "doc_id": facts[0]["doc_id"],
        "year": year,
        "prior_year": prev,
        "target": target,  # 'net_income' or 'net_income_attributable'
        "net_income": ni_now,
        "net_income_prior": ni_before,
        "change": change,
        # By size of contribution: the biggest driver first (regardless of sign)
        "drivers": sorted(drivers, key=lambda d: abs(d["contribution"]), reverse=True),
    }


def eps_bridge(facts: list[dict], year: int | None = None) -> dict:
    """Change in diluted EPS = net income effect + share count effect.

    Net income effect: the EPS change when net income changes and the share count is held fixed
    Share count effect: the EPS change when the share count changes and net income is held fixed
    The split depends on which changes first (because of the cross term where the two changes multiply).
    So the average of both orders is used (Shapley decomposition): the result does not depend on order.
    """
    income = statement(facts, "income_statement")
    by_key = {(f["item"], f["period"]): f for f in income}
    cash = {(f["item"], f["period"]): f for f in statement(facts, "cash_flow")}
    year = year or max(f["period"] for f in income)
    prev = year - 1

    def get(item, period):
        if (item, period) not in by_key:
            raise KeyError(f"missing {item} {period}")
        return by_key[(item, period)]["value"]

    target = target_item(by_key, year, prev)  # EPS's numerator is net income attributable to the parent
    ni1, ni0 = get(target, year), get(target, prev)
    s1, s0 = get("shares_diluted", year), get("shares_diluted", prev)

    ni_first = (ni1 - ni0) / s0, ni1 / s1 - ni1 / s0          # net income first, share count second
    shares_first = ni0 / s1 - ni0 / s0, (ni1 - ni0) / s1      # share count first, net income second
    ni_effect = (ni_first[0] + shares_first[1]) / 2
    share_effect = (ni_first[1] + shares_first[0]) / 2
    computed = ni1 / s1 - ni0 / s0
    reported = get("eps_diluted", year) - get("eps_diluted", prev)
    # Reported EPS is rounded to cents and share counts to millions: allow up to 0.02
    if abs(computed - reported) > 0.02:
        raise ValueError(f"EPS bridge does not match reported EPS: computed {computed:+.3f} vs reported {reported:+.2f}")

    repurchases = cash.get(("share_repurchases", year))
    used = [by_key[(i, p)] for i in (target, "shares_diluted", "eps_diluted") for p in (year, prev)]
    return {
        "doc_id": income[0]["doc_id"], "year": year, "prior_year": prev,
        "eps": get("eps_diluted", year), "eps_prior": get("eps_diluted", prev),
        "reported_change": reported, "computed_change": computed,
        "target": target, "net_income": ni1, "net_income_prior": ni0, "shares": s1, "shares_prior": s0,
        "effects": {
            "net_income": ni_effect,
            "shares": share_effect,
            "net_income_first": {"net_income": ni_first[0], "shares": ni_first[1]},
            "shares_first": {"net_income": shares_first[1], "shares": shares_first[0]},
        },
        "repurchases": -repurchases["value"] if repurchases else None,  # the cash flow statement writes outflows as (negative)
        "chunk_ids": sorted({f["chunk_id"] for f in used} | ({repurchases["chunk_id"]} if repurchases else set())),
        "pages": sorted({f["page"] for f in used} | ({repurchases["page"]} if repurchases else set())),
    }


def report_differences(facts_a: list[dict], facts_b: list[dict]) -> list[str]:
    """Report when a (statement, item, year) printed in two reports has different values = a sign of a restatement (recast)."""
    b = {(f.get("statement"), f["item"], f["period"]): f["value"] for f in facts_b}
    diffs = []
    for f in facts_a:
        key = (f.get("statement"), f["item"], f["period"])
        if key in b and abs(b[key] - f["value"]) > 1.0:
            diffs.append(f"{f['item']} {f['period']}: {f['value']:,.0f} vs {b[key]:,.0f}")
    return diffs


def show(bridge: dict) -> None:
    print(f"\n{bridge['doc_id']}: net income {bridge['prior_year']} {bridge['net_income_prior']:,.0f}"
          f" -> {bridge['year']} {bridge['net_income']:,.0f}  ({bridge['change']:+,.0f})")
    # Bar length: the largest contribution = 40 cells. Same shape regardless of unit (millions/thousands of dollars)
    biggest = max((abs(d["contribution"]) for d in bridge["drivers"]), default=0) or 1
    for d in bridge["drivers"]:
        bar = ("+" if d["contribution"] > 0 else "-") * round(abs(d["contribution"]) / biggest * 40)
        print(f"  {d['contribution']:+12,.0f}  {d['item']:<20} {d['prior']:>12,.0f} -> {d['current']:>12,.0f}"
              f"  p{d['page']}  {bar}")


def show_eps(b: dict) -> None:
    e = b["effects"]
    print(f"\n{b['doc_id']}: diluted EPS {b['prior_year']} {b['eps_prior']:.2f} -> {b['year']} {b['eps']:.2f}"
          f"  (reported {b['reported_change']:+.2f}, computed {b['computed_change']:+.3f})")
    print(f"  {e['net_income']:+.3f}  net income effect   {b['net_income_prior']:,.0f} -> {b['net_income']:,.0f}")
    print(f"  {e['shares']:+.3f}  share count effect  {b['shares_prior']:,.0f} -> {b['shares']:,.0f}")
    print(f"  order check: net income first {e['net_income_first']['net_income']:+.3f} / {e['net_income_first']['shares']:+.3f},"
          f" shares first {e['shares_first']['net_income']:+.3f} / {e['shares_first']['shares']:+.3f}")
    if b["repurchases"] is not None:
        print(f"  share repurchases (cash flow): {b['repurchases']:,.0f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--year", type=int)
    parser.add_argument("--compare-with", help="another doc_id: report values that differ between the two reports")
    args = parser.parse_args()

    facts = load_facts(args.doc)
    if not facts:
        raise SystemExit(f"no facts for {args.doc}. run backend/numbers/extract.py first")
    show(net_income_bridge(facts, args.year))
    show_eps(eps_bridge(facts, args.year))

    if args.compare_with:
        diffs = report_differences(facts, load_facts(args.compare_with))
        print(f"\nsame item/year in {args.doc} vs {args.compare_with}: "
              + ("all equal" if not diffs else f"{len(diffs)} differ"))
        for d in diffs:
            print(f"  {d}")


if __name__ == "__main__":
    main()