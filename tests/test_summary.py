"""Dashboard summary tests: metric and waterfall calculations (no PDF or Milvus)."""
import pytest
from summary import kpis, pdf_text, waterfall, why_question
from test_eps import FACTS


def test_kpis_from_the_income_statement():
    cards = {c["item"]: c for c in kpis(FACTS, 2025)}
    assert cards["net_income"]["current"] == 6998 and cards["net_income"]["change"] == -179
    assert cards["net_income"]["change_pct"] == pytest.approx(-2.5)
    assert cards["gross_margin"]["current"] == 48.7 and cards["gross_margin"]["prior"] == 47.5  # same values as p30
    assert cards["gross_margin"]["computed"] is True
    assert cards["eps_diluted"]["change"] == pytest.approx(0.05)


def test_waterfall_walks_from_prior_to_current_net_income():
    wf = waterfall(FACTS, 2025)
    bars = wf["bars"]
    assert bars[0]["kind"] == "total" and bars[0]["end"] == 7177
    assert bars[-1]["kind"] == "total" and bars[-1]["end"] == 6998
    for before, after in zip(bars[1:-2], bars[2:-1]):
        assert after["start"] == before["end"]  # steps: starts where the previous bar ended
    assert bars[-2]["end"] == pytest.approx(6998)  # the last driver bar lands exactly on this year's net income
    tax = bars[1]
    assert (tax["item"], tax["kind"], tax["start"], tax["end"]) == ("tax_provision", "down", 7177, 5879)
    assert tax["fact"]["chunk_id"] == "amat-10k-fy2025:c0155"


def test_restructuring_bar_points_at_this_years_row():
    bar = next(b for b in waterfall(FACTS, 2025)["bars"] if b["item"] == "restructuring")
    assert bar["fact"]["value"] == 181 and bar["kind"] == "down"


def test_pdf_text_matches_how_the_statement_prints_numbers():
    assert pdf_text(2273.0, "USD_millions") == "2,273"
    assert pdf_text(-792.0, "USD_millions") == "792"
    assert pdf_text(8.66, "USD_per_share") == "8.66"


def test_why_question():
    d = {"label": "Operating expenses: Research, development and engineering", "current": 3570, "prior": 3233}
    assert why_question(d, 2025) == "Why did research, development and engineering increase in fiscal 2025?"


def test_units_travel_with_the_numbers():
    """The screen reads the unit and turns it into '$7.0B'. The number itself stays as printed in the PDF (for highlight search)."""
    cards = {c["item"]: c for c in kpis(FACTS, 2025)}
    assert cards["net_income"]["unit"] == "USD_millions" and cards["net_income"]["current"] == 6998
    assert cards["eps_diluted"]["unit"] == "USD_per_share"
    assert cards["gross_margin"]["unit"] == "percent"
    assert waterfall(FACTS, 2025)["unit"] == "USD_millions"