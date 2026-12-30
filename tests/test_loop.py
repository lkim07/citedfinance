"""The agent loop (Phase 10-3). A fake LLM that answers from a script instead of a real one: tests only the loop's rules.

- tool call -> run -> results sent on with previous_response_id
- the same call is not run again
- hitting the step limit or time budget turns tools off and makes it answer (partial)
- citations and numbers are checked in code
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "agent"))

import extract  # noqa: E402
import test_extract_lam as lam  # noqa: E402
import test_tools  # noqa: E402
import test_valero as vlo  # noqa: E402
from loop import AgentAnswer, Sentence, numbers_in, run_agent  # noqa: E402
from tools import Context  # noqa: E402


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    label_map = tmp_path_factory.mktemp("lm") / "label_map.json"
    v, _, _ = extract.extract_document(vlo.DOC, vlo.CHUNKS, vlo.fake_mapper(vlo.TRUTH), label_map_path=label_map)
    cf = [{**lam.chunk(i, t, page=pg), "heading": "(in thousands)"}
          for i, t, pg in [(178, lam.C178, 41), (179, lam.C179, 41), (180, lam.C180, 42)]]
    l, _, _ = extract.extract_document("lrcx-10k-fy2025", lam.CHUNKS + cf)
    facts = {"vlo-10k-fy2025": v, "lrcx-10k-fy2025": l}
    return Context(documents=test_tools.DOCS, load_facts=lambda d: facts.get(d, []),
                   search=test_tools.fake_search([]))


def call(name, args, call_id):
    return SimpleNamespace(type="function_call", name=name, arguments=json.dumps(args), call_id=call_id)


def say(*sentences, status="answered", missing="", unavailable=()):
    answer = AgentAnswer(status=status, missing=missing, unavailable=list(unavailable),
                         sentences=[Sentence(text=t, citations=c, inferred=i) for t, c, i in sentences])
    return SimpleNamespace(type="message"), answer


class FakeLLM:
    """Script: returns the responses in order. Response = a list of tool calls, or say(...)'s final answer."""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.responses = SimpleNamespace(parse=self.parse)

    def parse(self, **kwargs):
        self.requests.append(kwargs)
        n = len(self.requests)
        step = self.script.pop(0)
        if isinstance(step, tuple):  # final answer
            return SimpleNamespace(id=f"resp_{n}", output=[step[0]], output_parsed=step[1])
        return SimpleNamespace(id=f"resp_{n}", output=step, output_parsed=None)


COMPARE = {"company_ids": ["vlo", "lrcx"], "metrics": ["net_margin"]}
VLO_IS = "vlo-10k-fy2025:c0239"
LAM_IS = "lrcx-10k-fy2025:c0170"  # in the test chunks the revenue row is in this chunk too (the header row repeats)


def test_tool_call_then_answer(ctx):
    llm = FakeLLM([
        [call("compare_metrics", COMPARE, "call_1")],
        say(("Lam's FY2025 net margin was 29.1%, Valero's 1.9%.", [LAM_IS, VLO_IS], False),
            ("Their fiscal years end 6 months apart.", [VLO_IS], False)),
    ])
    out = run_agent("Who is more profitable?", ctx, llm, "m")
    assert out["status"] == "answered" and out["stopped"] is None
    assert [t["tool"] for t in out["trace"]] == ["compare_metrics"]
    assert out["problems"] == []
    # Second request: tool results only, continuing the previous response
    second = llm.requests[1]
    assert second["previous_response_id"] == "resp_1"
    assert second["input"][0]["call_id"] == "call_1"
    assert json.loads(second["input"][0]["output"])["max_offset_months"] == 6
    assert {t["name"] for t in llm.requests[0]["tools"]} >= {"compare_metrics", "explain_change"}


def test_repeated_call_is_not_run_again(ctx):
    llm = FakeLLM([
        [call("explain_change", {"company_id": "vlo", "fiscal_year": None}, "a")],
        [call("explain_change", {"fiscal_year": None, "company_id": "vlo"}, "b")],  # same input, different order
        say(("Valero's net income fell by 422.", [VLO_IS], False)),
    ])
    out = run_agent("Why did Valero's profit fall?", ctx, llm, "m")
    assert [t["repeated"] for t in out["trace"]] == [False, True]
    assert "already called" in json.loads(llm.requests[2]["input"][0]["output"])["note"]
    assert len(out["results"]) == 1  # the tool ran only once
    assert out["problems"] == []


def test_step_limit_turns_tools_off_and_marks_partial(ctx):
    loops = [[call("search_filing", {"company_id": "vlo", "query": f"margin {i}"}, f"c{i}")] for i in range(3)]
    llm = FakeLLM(loops + [say(("Refining margin decreased.", ["vlo:c0100"], False))])
    out = run_agent("Why?", ctx, llm, "m", max_steps=3)
    final = llm.requests[-1]
    assert final["tool_choice"] == "none" and "Stop calling tools" in final["instructions"]
    assert out["stopped"] == "stopped after 3 tool steps"
    assert out["status"] == "partial" and out["missing"] == "stopped after 3 tool steps"  # even if it says answered
    assert len(llm.requests) == 4


def test_time_budget(ctx):
    ticks = iter(range(0, 1000, 40))  # 40 seconds pass on every call
    llm = FakeLLM([[call("list_companies", {}, "x")], say(("Three companies are available.", [], True))])
    out = run_agent("What companies?", ctx, llm, "m", time_budget=60, clock=lambda: next(ticks))
    assert out["stopped"] == "stopped after 60 seconds"


def test_number_not_in_tool_results_is_flagged(ctx):
    llm = FakeLLM([
        [call("compare_metrics", COMPARE, "c")],
        say(("Valero's net margin was 1.9% on revenue of $122.69 billion.", [VLO_IS], False),  # written in a different unit: OK
            ("Lam's net margin was 31.2%.", [LAM_IS], False),  # the tool said 29.1
            ("Lam's margin is 27.2 points higher.", [LAM_IS, VLO_IS], True),  # 29.1 - 1.9: derivable
            ("Lam's margin is about 15 times Valero's.", [LAM_IS, VLO_IS], True),  # 29.1 / 1.9 = 15.3
            ("Lam is 3.0 times bigger by margin and earns 45.6% more.", [LAM_IS], True)),  # neither can be derived
    ])
    out = run_agent("Compare margins", ctx, llm, "m")
    assert out["problems"] == ["sentence 2: 31.2% is not in any tool result",
                               "sentence 5: 3.0 cannot be computed from tool results",
                               "sentence 5: 45.6% cannot be computed from tool results"]


def test_citation_must_come_from_a_tool_result(ctx):
    llm = FakeLLM([
        [call("get_metrics", {"company_id": "vlo", "metrics": ["revenue"], "fiscal_year": None}, "c")],
        say(("Valero's FY2025 revenue was $122.69B.", ["vlo-10k-fy2025:c9999"], False),
            ("It is a refiner.", [], False)),
    ])
    out = run_agent("Valero revenue?", ctx, llm, "m")
    assert out["problems"] == ["sentence 1: cites 'vlo-10k-fy2025:c9999', which no tool returned",
                               "sentence 2: no citation"]


def test_no_structured_answer_becomes_no_evidence(ctx):
    llm = FakeLLM([(SimpleNamespace(type="refusal"), None)])
    out = run_agent("?", ctx, llm, "m")
    assert out["status"] == "no_evidence" and out["sentences"] == []


def test_numbers_in_reads_units_and_skips_years_and_dates():
    assert numbers_in("In FY2025 revenue was $122.69 billion, up 4.4% from 2024 (3 segments).") == [
        ("$122.69 billion", 122.69e9, pytest.approx(0.01e9)), ("4.4%", 4.4, pytest.approx(0.1))]
    assert [n[:2] for n in numbers_in("Net income fell from 2,770 to 2,348 million.")] == [
        ("2,770", 2770.0), ("2,348 million", 2348e6)]
    assert numbers_in("Lam's FY2025 ended June 29, 2025, and Valero's December 31, 2025.") == []


def test_rounded_and_text_numbers_count_as_grounded(ctx):
    """False alarms from real runs: numbers in search result text, numbers written rounded."""
    llm = FakeLLM([
        [call("explain_change", {"company_id": "vlo", "fiscal_year": 2025}, "a")],
        [call("search_filing", {"company_id": "vlo", "query": "why"}, "b")],
        say(("The asset impairment loss of $1.1 billion weighed on results.", [VLO_IS], False),  # 1,131 million
            ("Revenue fell $7.2 billion.", [VLO_IS], False),  # 7,194 million
            ("Operating income fell by $574 million.", ["vlo:c0100"], False),  # in the search result text
            ("Renewable Diesel fell $663 million.", ["vlo:c0100"], False)),  # nowhere
    ])
    ctx.search, original = (lambda c, q, k: [{"doc_id": "vlo-10k-fy2025", "page": 40, "chunk_id": "vlo:c0100",
                                              "heading": "Results", "text": "Operating income decreased $574 million."}]
                            ), ctx.search
    try:
        out = run_agent("Why?", ctx, llm, "m")
    finally:
        ctx.search = original
    assert out["problems"] == ["sentence 4: $663 million is not in any tool result"]


def test_not_reported_and_period_end_are_citable(ctx):
    llm = FakeLLM([
        [call("compare_metrics", {"company_ids": ["lrcx", "vlo"], "metrics": ["rd_intensity"]}, "a")],
        say(("Valero does not report R&D.", [VLO_IS], False),
            ("Valero's FY2025 ended December 31, 2025.", ["vlo-10k-fy2025:document"], False)),
    ])
    out = run_agent("R&D?", ctx, llm, "m")
    assert out["problems"] == []
    vlo_block = json.loads(llm.requests[1]["input"][0]["output"])["companies"][1]
    assert vlo_block["metrics"][0]["checked"][0]["chunk_id"].startswith("vlo-10k-fy2025:")


def test_eval_failures_from_the_first_run(ctx):
    """Failures from the first eval run: an ISO date read as a number (c02), nothing to cite for a 'not here' sentence (t02),
    calling get_metrics per company and missing the period warning (c04)."""
    gm = lambda c, i: call("get_metrics", {"company_id": c, "metrics": ["net_margin"], "fiscal_year": None}, i)  # noqa: E731
    llm = FakeLLM([
        [gm("lrcx", "a"), gm("vlo", "b")],
        say(("Lam's net margin was 29.1% (FY ended 2025-06-29), Valero's 1.9% (2025-12-31).", [LAM_IS, VLO_IS], False),
            ("Marathon Petroleum is not available here.", ["registry"], False)),
    ])
    out = run_agent("Compare Lam, Valero and Marathon", ctx, llm, "m")
    assert out["problems"] == []
    assert len(out["notes"]) == 1 and "6 months apart" in out["notes"][0]


def test_no_period_note_when_the_answer_already_says_it(ctx):
    llm = FakeLLM([
        [call("compare_metrics", COMPARE, "a")],
        say(("Lam 29.1%, Valero 1.9%; their fiscal years end six months apart.", [LAM_IS, VLO_IS], False)),
    ])
    assert run_agent("?", ctx, llm, "m")["notes"] == []


def test_eval_failures_from_the_second_run(ctx):
    """Second eval run: the 10 in '10-K' read as a number (t03), a searched table's unit only in its title (t05), averages accepted as calculation."""
    hit = {"doc_id": "vlo-10k-fy2025", "page": 79, "chunk_id": "vlo:c0237",
           "heading": "(millions of dollars)", "text": "| Total Valero stockholders' equity | 23,725 | 24,512 |"}
    ctx.search, original = (lambda c, q, k: [hit]), ctx.search
    try:
        llm = FakeLLM([
            [call("search_filing", {"company_id": "vlo", "query": "equity"}, "a")],
            say(("Equity was $23,725 million at the end of 2025, per the 10-K.", ["vlo:c0237"], False),
                ("Average equity was $24,118.5 million.", ["vlo:c0237"], True)),
        ])
        out = run_agent("ROE?", ctx, llm, "m")
    finally:
        ctx.search = original
    assert out["problems"] == []


def test_unavailable_company_makes_the_answer_partial(ctx):
    llm = FakeLLM([
        [call("get_metrics", {"company_id": "vlo", "metrics": ["net_margin"], "fiscal_year": None}, "a")],
        say(("Valero's net margin was 1.9%.", [VLO_IS], False), unavailable=["Marathon Petroleum"]),
    ])
    out = run_agent("Compare Valero and Marathon", ctx, llm, "m")
    assert out["status"] == "partial" and out["unavailable"] == ["Marathon Petroleum"]
    assert out["missing"] == "not available here: Marathon Petroleum"


def test_progress_events_for_the_live_timeline(ctx):
    events = []
    llm = FakeLLM([
        [call("explain_change", {"company_id": "vlo", "fiscal_year": None}, "a"),
         call("search_filing", {"company_id": "vlo", "query": "why"}, "b")],
        say(("Valero's net income fell by 422.", [VLO_IS], False)),
    ])
    out = run_agent("Why?", ctx, llm, "m", on_event=events.append)
    assert [(e["type"], e.get("tool")) for e in events] == [
        ("thinking", None), ("tool_started", "explain_change"), ("tool_done", "explain_change"),
        ("tool_started", "search_filing"), ("tool_done", "search_filing"), ("thinking", None)]
    assert events[2]["step"] == 1 and events[2]["error"] is None and "ms" in events[2]
    assert [t["step"] for t in out["trace"]] == [1, 1]  # tools called together in one turn share a step