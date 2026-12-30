"""LLM that maps never-seen statement labels to common keys (Phase 10-1b, decision 043).

The LLM does one thing: 'which key is this label' (or 'none'). It reads no numbers.
extract.py decides whether to accept: key word check (KEY_HINTS) -> arithmetic checks -> missing item check.

Experiment (compared with a hand-made answer mapping):
    uv run --project backend python backend/numbers/label_map.py --doc vlo-10k-fy2025 --truth evals/label_truth_vlo.json
"""

import argparse
import json
import os
import sys
from pathlib import Path

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract  # noqa: E402

INSTRUCTIONS = """You map row labels from a company's {statement} (a 10-K financial statement) to canonical keys.

Rules:
- Use only the keys listed. If no key fits, answer null. Most cash flow rows have no key: that is expected.
- A label can come with a section prefix ("Cost of sales: Depreciation ..."). The section tells you where the row
  sits. A section prefix can also be wrong (a repeated section line after a page break): judge by the row itself.
- Never map two labels to the same key, except cost_component.
- Values are shown only to help you tell rows apart (for example a total vs one of its parts). Do not compute.
"""


class Mapping(BaseModel):
    label: str
    key: str | None


class Mappings(BaseModel):
    mappings: list[Mapping]


def describe(rows: dict[str, dict], keys: dict[str, str]) -> str:
    key_lines = "\n".join(f"- {k}: {desc}" for k, desc in keys.items())
    row_lines = "\n".join(
        f"- {label!r}: " + ", ".join(f"{p}: {v:,.2f}" for p, v in sorted(values.items(), reverse=True))
        for label, values in rows.items())
    return f"Keys:\n{key_lines}\n\nRows (label: values by year):\n{row_lines}"


def llm_mapper(llm=None, model: str | None = None):
    """Build the function passed to extract_document(mapper=...). The server passes its existing OpenAI client."""
    if llm is None:
        from openai import OpenAI
        llm = OpenAI()
    model = model or os.environ.get("LABEL_MAP_MODEL") or os.environ["OPENAI_MODEL"]

    def mapper(statement: str, rows: dict[str, dict], keys: dict[str, str]) -> dict[str, str | None]:
        response = llm.responses.parse(
            model=model,
            instructions=INSTRUCTIONS.format(statement=statement.replace("_", " ")),
            input=describe(rows, keys),
            text_format=Mappings,
        )
        answer = {m.label: m.key for m in response.output_parsed.mappings}
        return {label: answer.get(label) for label in rows}  # if the LLM rewrote a label, that line is dropped

    return mapper


# --- Experiment ------------------------------------------------------------------------------------

def compare(proposals: dict[str, dict], truth: dict[str, dict]) -> dict:
    """LLM suggestions vs the answer key. For labels not in the answer key, 'no key (null)' is correct."""
    result = {"correct": 0, "total": 0, "wrong": []}
    for statement, mapping in proposals.items():
        expected = truth.get(statement, {})
        for label, key in mapping.items():
            want = expected.get(label)
            result["total"] += 1
            if key == want:
                result["correct"] += 1
            else:
                result["wrong"].append(f"{statement}: '{label}' -> {key} (truth: {want})")
    return result


def experiment(doc_id: str, truth_path: Path, parser: str = "llamaparse") -> None:
    from registry import chunks_path, get_doc

    chunks = extract.load_chunks(chunks_path(get_doc(doc_id), parser))
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    empty = {s: {} for s in extract.STATEMENTS}  # no learned mappings: start from the dictionary alone
    _, unknown, _ = extract.extract_all(chunks, doc_id, empty)

    mapper = llm_mapper()
    proposals = {s: mapper(s, rows, extract.CANONICAL[s]) for s, rows in unknown.items() if rows}
    raw = compare(proposals, truth)
    print(f"LLM raw: {raw['correct']}/{raw['total']} labels match the truth")
    for w in raw["wrong"]:
        print(f"  [wrong] {w}")

    accepted, rejected = extract.screen(proposals)
    print(f"keyword guard rejected {len(rejected)}")
    for r in rejected:
        print(f"  [rejected] {r}")

    for name, mapping in [("LLM (after guard)", accepted), ("truth", truth)]:
        facts, _, conflicts = extract.extract_all(chunks, doc_id, mapping)
        errors, gaps = extract.evaluate(facts, conflicts)
        print(f"{name}: checks {'OK' if not errors else f'{len(errors)} failed'}, "
              f"coverage {'OK' if not gaps else '; '.join(gaps)}")
        for e in errors[:5]:
            print(f"  [check] {e}")

    # What the checks cannot catch: deliberately swap two lines in the answer key
    swapped = {s: dict(m) for s, m in truth.items()}
    inc = swapped["income_statement"]
    ga = next(k for k, v in inc.items() if v == "general_admin")
    other = next(k for k, v in inc.items() if v == "other_operating_expenses")
    inc[ga], inc[other] = "other_operating_expenses", "general_admin"
    facts, _, conflicts = extract.extract_all(chunks, doc_id, swapped)
    errors, gaps = extract.evaluate(facts, conflicts)
    _, guard = extract.screen(swapped)
    print(f"swap G&A <-> other opex: checks {'OK' if not errors else 'failed'}, keyword guard rejected {len(guard)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--truth", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
    experiment(args.doc, args.truth)


if __name__ == "__main__":
    main()