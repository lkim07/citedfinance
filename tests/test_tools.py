"""Tools for the comparison agent (Phase 10-2). No LLM: what the tools return and how they answer bad input.

Numbers are real extraction results: the Valero and Lam test chunks (real LlamaParse output) are read with extract.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "agent"))

import extract  # noqa: E402
import test_extract_lam as lam  # noqa: E402
import test_valero as vlo  # noqa: E402
import tools  # noqa: E402
from tools import Context, call_tool, tool_schemas  # noqa: E402


@pytest.fixture(scope="module")
def facts(tmp_path_factory):
    label_map = tmp_path_factory.mktemp("lm") / "label_map.json"
    v, errors, _ = extract.extract_document(vlo.DOC, vlo.CHUNKS, vlo.fake_mapper(vlo.TRUTH), label_map_path=label_map)
    assert errors == []
    cf = [{**lam.chunk(i, t, page=pg), "heading": "(in thousands)"}
          for i, t, pg in [(178, lam.C178, 41), (179, lam.C179, 41), (180, lam.C180, 42)]]
    l, errors, _ = extract.extract_document("lrcx-10k-fy2025", lam.CHUNKS + cf)
    assert errors == []
    return {"vlo-10k-fy2025": v, "lrcx-10k-fy2025": l}


DOCS = [
    {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "company": "Valero Energy", "doc_type": "10-K",
     "fiscal_year": 2025, "period_end": "2025-12-31"},
    {"doc_id": "vlo-def14a-2026", "company_id": "vlo", "company": "Valero Energy", "doc_type": "DEF 14A",
     "fiscal_year": 2026, "period_end": None},
    {"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "company": "Lam Research", "doc_type": "10-K",
     "fiscal_year": 2025, "period_end": "2025-06-29"},
    # A company uploaded but whose number extraction failed
    {"doc_id": "mpc-10k-fy2025", "company_id": "mpc", "company": "Marathon Petroleum", "doc_type": "10-K",
     "fiscal_year": 2025, "period_end": "2025-12-31"},
]


def fake_search(calls):
    def search(company_id, query, k):
        calls.append((company_id, query, k))
        return [{"doc_id": f"{company_id}-10k-fy2025", "page": 40, "chunk_id": f"{company_id}:c0100",
                 "heading": "Results of Operations", "text": "Refining margin decreased. " * 200}]
    return search


@pytest.fixture
def ctx(facts):
    calls = []
    c = Context(documents=DOCS, load_facts=lambda doc_id: facts.get(doc_id, []), search=fake_search(calls))
    c.calls = calls
    return c


def by_name(block):
    return {m["name"]: m for m in block["metrics"]}


def test_list_companies_shows_which_reports_have_numbers(ctx):
    out = call_tool(ctx, "list_companies", "{}")
    companies = {c["company_id"]: c for c in out["companies"]}
    assert set(companies) == {"vlo", "lrcx", "mpc"}
    assert [d["has_numbers"] for d in companies["vlo"]["documents"]] == [False, True]  # newest (the proxy) first
    assert companies["mpc"]["documents"][0]["has_numbers"] is False
    assert "gross_margin" in out["metrics"]


def test_missing_value_is_returned_with_its_reason_not_dropped(ctx):
    out = call_tool(ctx, "get_metrics", {"company_id": "vlo", "metrics": ["rd_intensity", "gross_margin"],
                                        "fiscal_year": None})
    m = by_name(out)
    assert m["rd_intensity"]["value"] is None and m["rd_intensity"]["reason"] == "not_reported"
    assert m["gross_margin"]["value"] == 4.4 and "cost" in m["gross_margin"]["note"]
    assert {s["page"] for s in m["gross_margin"]["sources"]} == {77}  # the source follows all the way to the PDF page
    assert out["doc_id"] == "vlo-10k-fy2025" and out["period_end"] == "2025-12-31"  # the 10-K, not the proxy


def test_bad_inputs_come_back_as_errors_with_hints(ctx):
    out = call_tool(ctx, "get_metrics", {"company_id": "amat", "metrics": ["revenue"], "fiscal_year": None})
    assert out["error"] == "unknown company 'amat'" and out["known_companies"] == ["lrcx", "mpc", "vlo"]
    out = call_tool(ctx, "get_metrics", {"company_id": "vlo", "metrics": ["pe_ratio"], "fiscal_year": None})
    assert "pe_ratio" in out["error"] and "free_cash_flow" in out["known_metrics"]
    out = call_tool(ctx, "get_metrics", {"company_id": "vlo", "metrics": ["revenue"], "fiscal_year": 2019})
    assert "FY2019" in out["error"] and out["available_fiscal_years"] == [2025]
    out = call_tool(ctx, "get_metrics", {"company_id": "mpc", "metrics": ["revenue"], "fiscal_year": None})
    assert "no annual report with numbers" in out["error"]


def test_compare_flags_fiscal_years_that_end_months_apart(ctx):
    out = call_tool(ctx, "compare_metrics", {"company_ids": ["vlo", "lrcx"], "metrics": ["net_margin", "revenue"]})
    assert [c["company_id"] for c in out["companies"]] == ["vlo", "lrcx"]
    assert out["max_offset_months"] == 6 and "growth rates cover different months" in out["period_warning"]
    lam_margin = by_name(out["companies"][1])["net_margin"]["value"]
    assert lam_margin == round(5358217 / 18435591 * 100, 1)
    assert by_name(out["companies"][0])["net_margin"]["value"] == round(2348 / 122687 * 100, 1)  # attributable to the parent


def test_compare_keeps_going_when_one_company_has_no_numbers(ctx):
    out = call_tool(ctx, "compare_metrics", {"company_ids": ["vlo", "lrcx", "mpc"], "metrics": ["revenue"]})
    assert len(out["companies"]) == 2
    assert out["unavailable"][0]["company_id"] == "mpc"


def test_compare_needs_two_companies(ctx):
    out = call_tool(ctx, "compare_metrics", {"company_ids": ["vlo", "vlo"], "metrics": ["revenue"]})
    assert "2 to 5 companies" in out["error"]


def test_explain_change_adds_up_and_puts_the_biggest_driver_first(ctx):
    out = call_tool(ctx, "explain_change", {"company_id": "vlo", "fiscal_year": None})
    assert out["explains"] == "net_income_attributable" and out["change"] == 2348 - 2770
    assert sum(d["contribution"] for d in out["drivers"]) == pytest.approx(out["change"])
    assert out["drivers"][0]["item"] == "cost_of_products_sold"  # +7,821
    assert all(d["contribution"] != 0 for d in out["drivers"])  # interest (0) is left out
    assert out["eps_diluted"]["reported_change"] == pytest.approx(-1.01)
    assert out["unit"] == "USD_millions"


def test_search_stays_inside_the_company_and_trims_text(ctx):
    out = call_tool(ctx, "search_filing", {"company_id": "vlo", "query": "why refining margin fell"})
    assert ctx.calls == [("vlo", "why refining margin fell", 5)]
    assert len(out["results"][0]["text"]) == tools.SEARCH_TEXT_CHARS
    out = call_tool(ctx, "search_filing", {"company_id": "xom", "query": "margin"})
    assert "unknown company" in out["error"] and len(ctx.calls) == 1  # it never gets as far as search


def test_schemas_are_strict_and_list_only_known_companies(ctx):
    schemas = {t["name"]: t for t in tool_schemas(ctx)}
    assert set(schemas) == set(tools.SPECS)
    for t in schemas.values():
        p = t["parameters"]
        assert t["strict"] is True and p["additionalProperties"] is False
        assert set(p["required"]) == set(p["properties"])  # strict mode: optional inputs are required + nullable
    assert schemas["get_metrics"]["parameters"]["properties"]["company_id"]["enum"] == ["lrcx", "mpc", "vlo"]
    assert schemas["get_metrics"]["parameters"]["properties"]["fiscal_year"]["type"] == ["integer", "null"]
    no_search = Context(documents=DOCS, load_facts=lambda d: [])
    assert "search_filing" not in {t["name"] for t in tool_schemas(no_search)}


def test_call_tool_never_raises(ctx):
    assert "unknown tool" in call_tool(ctx, "delete_company", "{}")["error"]
    assert "not valid JSON" in call_tool(ctx, "get_metrics", "{company_id: vlo")["error"]
    assert "missing argument" in call_tool(ctx, "get_metrics", {"company_id": "vlo"})["error"]
    json.dumps(call_tool(ctx, "explain_change", {"company_id": "lrcx", "fiscal_year": None}))  # the result serializes to JSON


def test_ebitda_is_computed_by_code_and_labeled(ctx):
    """Eval t03: the LLM assembled EBITDA from 4 searches. Now the tool computes it and marks it 'not a reported number'."""
    out = call_tool(ctx, "compare_metrics", {"company_ids": ["vlo", "lrcx"], "metrics": ["ebitda", "ebitda_margin"]})
    vlo_m, lam_m = by_name(out["companies"][0]), by_name(out["companies"][1])
    assert vlo_m["ebitda"]["value"] == (3181 + 3158) * 1e6  # depreciation from the cash flow statement (including the part inside costs)
    assert lam_m["ebitda"]["value"] == (5900968 + 386277) * 1e3
    assert lam_m["ebitda_margin"]["value"] == round((5900968 + 386277) / 18435591 * 100, 1)
    assert "not reported" in vlo_m["ebitda"]["note"]
    assert {s["item"] for s in vlo_m["ebitda"]["sources"]} == {"operating_income", "depreciation_amortization"}