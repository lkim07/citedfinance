"""Citation -> rectangles on the PDF (decision 030).

Two levels of highlight:
- block: the chunk's locations (block rectangles saved in Phase 2). Always present. Light.
- exact: where the answer sentence's numbers are found inside that block, plus the whole table 'row' holding each number. Strong.
  A table chunk's block is the whole table, so highlighting only the block does not show where to look.

Coordinates are PDF points with the origin at top left (PyMuPDF). On screen just multiply: px = pt * (screen width / page width).
These functions take a "word list" so they can be tested without a PDF. Only locate() opens a PDF.
"""

import re

# Numbers to look for in the answer: amounts with commas, decimals, percents, integers of three or more digits. Years and form names (10-K) excluded.
# One- or two-digit integers ("4 regions") are everywhere on a page and would highlight the wrong place
NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+(?=\s?%)|\d{3,}")
FORM_NAMES = re.compile(r"\b(?:\d{1,2}-[KQ]|DEF\s?14A)\b", re.IGNORECASE)
YEARLIKE = re.compile(r"^(19|20)\d{2}$")


def search_terms(text: str) -> list[str]:
    """Numbers to find in the PDF, returned as written ("2,273", "24.5"), because the PDF writes them that way."""
    terms = []
    for m in NUMBER.findall(FORM_NAMES.sub(" ", text)):
        if not YEARLIKE.match(m.replace(",", "")) and m not in terms:
            terms.append(m)
    return terms


def computed_terms(computed_text: str) -> list[str]:
    """Only numbers actually printed in the PDF from a computed source: both values of 'A -> B'. Contributions (+911, etc.) are not in the PDF."""
    terms = []
    for left, right in re.findall(r"([\d,.]+) -> ([\d,.]+)", computed_text):
        for t in (left.rstrip(",."), right.rstrip(",.")):  # punctuation comes attached, like "2,273,"
            # The first line's "fiscal 2024 -> 2025" has the same shape: finding the years highlights the table header
            if NUMBER.fullmatch(t) and not YEARLIKE.match(t.replace(",", "")) and t not in terms:
                terms.append(t)
    return terms


def inside(rect, area, margin: float = 2.0) -> bool:
    x0, y0, x1, y1 = rect
    a0, b0, a1, b1 = area
    return x0 >= a0 - margin and y0 >= b0 - margin and x1 <= a1 + margin and y1 <= b1 + margin


def row_band(hit, words: list, area, tolerance: float = 2.0) -> list[float]:
    """The rectangle of the whole 'row' holding one number.

    hit: the number's rectangle. words: the page's words [(x0, y0, x1, y1, text), ...].
    area: where to look for the row (the chunk's block). Collects words whose vertical center is within hit's height.
    """
    top, bottom = hit[1] - tolerance, hit[3] + tolerance
    row = [w for w in words if top <= (w[1] + w[3]) / 2 <= bottom and inside(w[:4], area)]
    if not row:
        return list(hit)
    return [min(w[0] for w in row), min(w[1] for w in row), max(w[2] for w in row), max(w[3] for w in row)]


def block_highlights(locations: list[dict]) -> list[dict]:
    return [{"page": loc["page"], "bbox": [round(v, 1) for v in loc["bbox"]], "level": "block"} for loc in locations]


def locate(pdf, locations: list[dict], terms: list[str], max_hits: int = 6) -> list[dict]:
    """pdf: an open PyMuPDF document. locations: the chunk's blocks. terms: numbers to find.

    Numbers are searched only inside the chunk's blocks: the same number elsewhere on the page is not highlighted.
    """
    highlights = block_highlights(locations)
    seen = set()
    for loc in locations:
        if len([h for h in highlights if h["level"] == "exact"]) >= max_hits:
            break
        page = pdf[loc["page"] - 1]
        words = [tuple(w[:5]) for w in page.get_text("words")]
        for term in terms:
            for rect in page.search_for(term, clip=loc["bbox"]):
                band = row_band(list(rect), words, loc["bbox"])
                key = (loc["page"], tuple(round(v) for v in band))
                if key not in seen:
                    seen.add(key)
                    highlights.append({"page": loc["page"], "bbox": [round(v, 1) for v in band], "level": "exact"})
    return highlights