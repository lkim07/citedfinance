"""Show exactly which chunks are on a given page of one document.

Before adding quote/alternatives to golden.jsonl, check how the chunk text actually writes them
(whether table rows are split by '|', whether '$' is attached, etc.).

Usage:
    python evals/show_chunks.py --doc amat-10k-fy2024 --page 82
    python evals/show_chunks.py --doc amat-10k-fy2024 --page 82 --grep Display
"""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--page", type=int, required=True)
    parser.add_argument("--parser", default="llamaparse")
    parser.add_argument("--grep", help="only chunks containing this text")
    args = parser.parse_args()

    path = Path("data/chunks") / args.doc / f"{args.parser}.jsonl"
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        chunk = json.loads(line)
        if chunk["page"] != args.page:
            continue
        if args.grep and args.grep not in chunk["text"]:
            continue
        print(f"=== {chunk['chunk_id']}  [{chunk['type']}]  {chunk.get('heading', '')}")
        print(chunk["text"])
        print()


if __name__ == "__main__":
    main()