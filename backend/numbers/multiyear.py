"""Several years of one company, and CAGR, computed by code (Phase 12-2b, decision 069).

A 10-K shows three fiscal years, so six years need several reports. Three rules make one series out of them:

1. Newest report first. Each (item, year) comes from the newest 10-K that shows it: later reports carry restated
   numbers (decisions 023, 067). FY2020 net income comes from the FY2022 10-K only because no newer report shows 2020.
2. Actual dollars. Values are converted with their own unit before they meet (AMAT reports millions, Lam thousands,
   and a company can switch).
3. Per-share numbers on one basis. After a stock split, later reports restate EPS and share counts, but a year no
   later report shows stays on the old basis (Broadcom 10:1 in July 2024: FY2020 EPS exists only pre-split, $6.33).
   The factor is read from a year both reports show (FY2022 diluted EPS: $26.53 in its own 10-K, $2.65 in the
   FY2024 10-K -> 10), checked against the share counts, and applied: per-share values divided, share counts
   multiplied. Without a shared year, or with a ratio that is not a clean split, per-share values of that report are
   left out with the reason, never guessed.

Net income for the series is common stock's share (decision: check question 34): the attributable line where the report
has one, otherwise net income when the report has no noncontrolling interests or preferred dividends that year.

    uv run --project backend python backend/numbers/multiyear.py --doc avgo-10k-fy2022 --doc avgo-10k-fy2025
"""

from metrics import to_usd

# Series the history offers: name -> (statement item, kind). kind decides how a split changes it
SERIES = {
    "revenue": ("net_revenue", "amount"),
    "gross_profit": ("gross_profit", "amount"),
    "operating_income": ("operating_income", "amount"),
    "net_income": ("net_income", "amount"),  # the whole group, before noncontrolling interests and preferred dividends
    "net_income_common": ("net_income_attributable", "amount"),  # common stock's share (default for CAGR)
    "eps_diluted": ("eps_diluted", "per_share"),
    "shares_diluted": ("shares_diluted", "shares"),
}
NO_SPLIT = 0.03  # EPS in two reports within 3% of each other: rounding or a small restatement, not a split
SPLIT_RATIOS = [2, 3, 4, 5, 10, 20, 1.5, 1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 10, 1 / 20]  # forward and reverse splits
SPLIT_TOLERANCE = 0.02  # an observed ratio must be within 2% of a clean split
SHARES_TOLERANCE = 0.05  # share counts must move by the same factor (within 5%: buybacks between reports)
COMMON_DEDUCTIONS = ("noncontrolling_interests", "preferred_dividends")


def annual(facts: list[dict]) -> dict:
    """{(item, year): fact} for full-year income statement facts of one report."""
    return {(f["item"], f["period"]): f for f in facts
            if f["statement"] == "income_statement" and f.get("months", 12) == 12}


def common_share(by_key: dict, year: int) -> dict | None:
    """Common stock's net income for one year of one report: the attributable line, or net income when nothing is deducted."""
    if ("net_income_attributable", year) in by_key:
        return by_key[("net_income_attributable", year)]
    if any((d, year) in by_key for d in COMMON_DEDUCTIONS):
        return None  # something is deducted but the common line is missing: do not pass net income off as it
    return by_key.get(("net_income", year))


def clean_split(ratio: float) -> float | None:
    """1 for no split, the split factor for a clean one, None for anything else."""
    if abs(ratio - 1) <= NO_SPLIT:
        return 1.0
    for s in SPLIT_RATIOS:
        if abs(ratio / s - 1) <= SPLIT_TOLERANCE:
            return float(s)
    return None


def split_factors(reports: list[tuple[dict, dict]]) -> tuple[dict, dict]:
    """{doc_id: factor to the newest report's basis}, {doc_id: reason it has none}. reports: newest first.

    factor = old EPS / new EPS for a shared year: divide old per-share values by it, multiply old share counts by it.
    Each older report is linked to any newer report that already has a factor (chained), through a shared year.
    """
    factors, why = {reports[0][0]["doc_id"]: 1.0}, {}
    for doc, by_key in reports[1:]:
        doc_id = doc["doc_id"]
        for newer, newer_key in reports:
            if newer["doc_id"] not in factors or newer["fiscal_year"] <= doc["fiscal_year"]:
                continue
            shared = sorted(y for (i, y) in by_key if i == "eps_diluted" and ("eps_diluted", y) in newer_key)
            if not shared:
                continue
            year = shared[-1]
            old, new = by_key[("eps_diluted", year)]["value"], newer_key[("eps_diluted", year)]["value"]
            if not new or old * new <= 0:
                continue
            split = clean_split(old / new)
            if split is None:
                why[doc_id] = f"EPS ratio {old / new:.2f} for FY{year} vs {newer['doc_id']} is not a clean split"
                break
            s_old, s_new = by_key.get(("shares_diluted", year)), newer_key.get(("shares_diluted", year))
            if s_old and s_new and abs(s_new["value"] / s_old["value"] / split - 1) > SHARES_TOLERANCE:
                why[doc_id] = (f"FY{year} EPS moved {split:g}x but diluted shares moved "
                               f"{s_new['value'] / s_old['value']:.2f}x vs {newer['doc_id']}")
                break
            factors[doc_id] = split * factors[newer["doc_id"]]
            why.pop(doc_id, None)
            break
        else:
            why.setdefault(doc_id, "no fiscal year shared with a newer report to check for a stock split")
    return factors, why


def history(docs_facts: list[tuple[dict, list[dict]]]) -> dict:
    """docs_facts: [(registry doc, its facts)] for one company's 10-Ks.

    Returns {"series": {name: {year: point}}, "notes": [...]}, point = {value, unit, doc_id, page, chunk_id, label,
    adjusted_by?}. Amounts in actual USD, EPS in USD per share, shares in millions.
    """
    reports = sorted(((d, annual(f)) for d, f in docs_facts if d.get("doc_type") == "10-K"),
                     key=lambda r: r[0]["fiscal_year"], reverse=True)
    if not reports:
        return {"series": {}, "notes": ["no 10-K with numbers"]}
    factors, why = split_factors(reports)
    series, notes = {name: {} for name in SERIES}, []
    for doc_id, reason in why.items():
        notes.append(f"per-share values from {doc_id} left out: {reason}")
    for doc, by_key in reports:  # newest first: a year already filled keeps the newer report's value
        factor = factors.get(doc["doc_id"])
        years = {y for (_, y) in by_key}
        for name, (item, kind) in SERIES.items():
            for year in years:
                if year in series[name]:
                    continue
                fact = common_share(by_key, year) if name == "net_income_common" else by_key.get((item, year))
                if fact is None:
                    continue
                point = {"unit": "USD", "doc_id": fact["doc_id"], "page": fact.get("page"),
                         "chunk_id": fact.get("chunk_id"), "label": fact.get("label"), "fiscal_year": year}
                if kind == "amount":
                    point["value"] = to_usd(fact["value"], fact.get("unit", ""))
                elif factor is None:
                    continue  # per-share value of a report with no checked basis (reason in notes)
                else:
                    point["unit"] = "USD_per_share" if kind == "per_share" else "shares_millions"
                    point["value"] = fact["value"] / factor if kind == "per_share" else fact["value"] * factor
                    if factor != 1:
                        point["adjusted_by"] = factor
                        point["reported"] = fact["value"]
                series[name][year] = point
    return {"series": {n: dict(sorted(s.items())) for n, s in series.items() if s}, "notes": notes}


def cagr(points: dict, first: int, last: int) -> dict:
    """Compound annual growth rate from first to last fiscal year. {value (percent), years, start, end} or {reason}."""
    if last <= first:
        return {"value": None, "reason": "the end year must be after the start year"}
    missing = [y for y in (first, last) if y not in points]
    if missing:
        return {"value": None, "reason": f"missing FY{', FY'.join(map(str, missing))}",
                "available": sorted(points)}
    start, end = points[first], points[last]
    if start["value"] <= 0 or end["value"] <= 0:
        return {"value": None, "reason": "not meaningful: the start or end value is zero or negative",
                "start": start, "end": end}
    n = last - first
    return {"value": round(((end["value"] / start["value"]) ** (1 / n) - 1) * 100, 1), "years": n,
            "start": start, "end": end}


def main() -> None:
    import argparse
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
    from bridge import load_facts
    from registry import get_doc

    parser = argparse.ArgumentParser(description="several years of one company, and CAGR")
    parser.add_argument("--doc", action="append", required=True, help="10-K doc_id (repeat)")
    parser.add_argument("--series", default="net_income_common", choices=sorted(SERIES))
    args = parser.parse_args()
    h = history([(get_doc(d), load_facts(d)) for d in args.doc])
    points = h["series"].get(args.series, {})
    for year, p in points.items():
        extra = f"  (reported {p['reported']:g}, /{p['adjusted_by']:g})" if "adjusted_by" in p else ""
        print(f"FY{year}  {p['value']:>18,.2f}  {p['doc_id']} p{p['page']}{extra}")
    if len(points) >= 2:
        print("CAGR", cagr(points, min(points), max(points)).get("value"), "%")
    for note in h["notes"]:
        print("note:", note)


if __name__ == "__main__":
    main()
