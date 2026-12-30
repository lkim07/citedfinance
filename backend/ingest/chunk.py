"""Parsed pages -> chunks (v2.1: merge short blocks, split long ones, attach table captions).

Usage: uv run --project backend python backend/ingest/chunk.py --doc amat-10k-fy2025 [--parser llamaparse|pymupdf] [--strategy v2|v1]
Reads:  data/parsed/<doc_id>/<parser>/page_*.json
Writes: data/chunks/<doc_id>/<parser>.jsonl  (v1: <parser>_v1.jsonl)

Rules (see docs/decisions.md 010):
- Heading blocks are not chunks. They become each chunk's `heading` and context header.
- Consecutive text/list blocks under the same heading are merged up to MERGE_TARGET tokens,
  across page boundaries.
- Tables are never merged with text. Long tables are split into row groups; every piece
  repeats the table's header row and the most recent section-label row.
- Long text/list blocks are split at sentence or line boundaries.
- Short captions right before a table (ending with ':' or '(In millions ...)') are attached
  to every piece of that table. Repeated boilerplate ('See accompanying Notes ...') is dropped.
"""

import collections
import json
import re
import statistics
from pathlib import Path

from registry import chunks_path, doc_label, doc_title, get_doc, parsed_dir


# Per-document values (name, exhibit start page) come from data/sources.json (decision 019)
MODEL_MAX_TOKENS = 512  # the most bge-small reads at once
EMBED_LIMIT = 500  # limit for embed_text (header included). Leaves room for the special tokens the model adds
MERGE_TARGET = 400  # target body (text) size when merging short blocks
MIN_TOKENS = 20  # a body shorter than this is reported as "too short"
SKIP_TYPES = {"header", "footer"}  # headers/footers that slipped past the noise filter
MAX_HEADING = 200  # characters. A "heading" longer than this is really a paragraph (Phase 9: Lam's 10-K had a 672-character one)
BOILERPLATE = ("See accompanying Notes",)  # text repeated under every financial statement
CAPTION_MAX_TOKENS = 40  # only a short description right before a table counts as its caption


class Chunker:
    """Receive blocks in document order and build chunks.

    Blocks being merged collect in buffer; when nothing more fits, flush() makes one chunk.
    """

    def __init__(self, count_tokens, doc: dict):
        self.count = count_tokens  # string -> token count function
        self.doc = doc
        self.title = doc_title(doc)  # 'Applied Materials FY2025 10-K'
        # Some documents have no exhibits (null means everything is body)
        self.exhibit_start = doc.get("exhibit_start_page") or 10**6
        self.chunks = []
        self.heading = None
        self.section = "body"
        self.buffer = []  # blocks being merged: [{"page", "bbox", "text", "type", "id"}]

    # ---------- Shared ----------

    def context(self, page: int) -> str:
        """Context header. Tells the embedding model where in the document the chunk came from."""
        return f"{self.title} | p{page} | {self.heading or ''}"

    def body_limit(self, page: int) -> int:
        """Tokens available for the body = overall limit - header length - newline margin."""
        return EMBED_LIMIT - self.count(self.context(page)) - 2

    def emit(self, parts: list[dict], text: str, chunk_type: str) -> None:
        """Make one chunk. parts are the source blocks that make it up (for location info)."""
        first_page = parts[0]["page"]
        self.chunks.append({
            # Prefix the document ID so chunk IDs from different documents never collide
            "chunk_id": f"{self.doc['doc_id']}:c{len(self.chunks):04d}",
            "doc_id": self.doc["doc_id"],
            "doc_label": doc_label(self.doc),
            "doc_type": self.doc["doc_type"],
            "fiscal_year": self.doc["fiscal_year"],
            "page": first_page,
            "section": "exhibit" if first_page >= self.exhibit_start else "body",
            "heading": self.heading,
            "type": chunk_type,
            # Merging can cross pages, so the location is a list of (page, bbox). Used for highlights
            "locations": [{"page": p["page"], "bbox": p["bbox"]} for p in parts],
            "source_ids": [p["id"] for p in parts],
            "text": text,
            "embed_text": f"{self.context(first_page)}\n{text}",
        })

    # ---------- Merge (text, list) ----------

    def flush(self) -> None:
        """Turn the blocks collected in buffer into one chunk."""
        if not self.buffer:
            return
        types = {b["type"] for b in self.buffer}
        chunk_type = types.pop() if len(types) == 1 else "text"
        text = "\n\n".join(b["text"] for b in self.buffer)
        self.emit(self.buffer, text, chunk_type)
        self.buffer = []

    def add_text(self, block: dict) -> None:
        limit = min(MERGE_TARGET, self.body_limit(block["page"]))
        n = self.count(block["text"])

        # A single block longer than the limit is split, and each piece goes in separately
        if n > limit:
            self.flush()
            for piece in split_text(block["text"], block["type"], limit, self.count):
                self.buffer = [{**block, "text": piece}]
                self.flush()
            return

        # If adding to the buffer now would pass the target, first turn what has been collected into a chunk
        current = sum(self.count(b["text"]) for b in self.buffer)
        if self.buffer and current + n > limit:
            self.flush()
        self.buffer.append(block)

    # ---------- Split (table) ----------

    def add_table(self, block: dict) -> None:
        # A short description right before a table ("... were as follows:", "(In millions)") is the table's caption.
        # Apart from the table both lose meaning, so take it off the end of buffer and attach it to every table piece
        captions = []
        while self.buffer and is_caption(self.buffer[-1]["text"], self.count):
            captions.insert(0, self.buffer.pop())
        self.flush()  # leftover text becomes its own chunk. Tables are never merged with plain text

        caption_text = "\n".join(c["text"] for c in captions)
        table_md = compact_table(block["text"])
        page = (captions[0] if captions else block)["page"]
        limit = self.body_limit(page) - (self.count(caption_text) + 1 if captions else 0)

        # Safety net: if any piece's actual embed_text exceeds the limit, lower the limit and split again
        for _ in range(5):
            texts = [f"{caption_text}\n{p}" if captions else p for p in split_table(table_md, limit, self.count)]
            longest = max(self.count(f"{self.context(page)}\n{t}") for t in texts)
            if longest <= EMBED_LIMIT:
                break
            limit -= longest - EMBED_LIMIT + 10

        for text in texts:
            self.emit(captions + [block], text, "table")

    # ---------- Entry point ----------

    def add(self, block: dict, page: int) -> None:
        # PyMuPDF blocks have no type: treat everything as plain text (it cannot tell headings or tables)
        block = {"type": "text", **block, "page": page}
        block_type = block["type"]

        # When moving from body to exhibits, do not merge with what came before or inherit the body's heading
        section = "exhibit" if page >= self.exhibit_start else "body"
        if section != self.section:
            self.flush()
            self.heading = None
            self.section = section

        if block_type in SKIP_TYPES or block["text"].startswith(BOILERPLATE):
            return
        if block_type == "heading" and len(clean_heading(block["text"])) > MAX_HEADING:
            # The parser misclassified a bold paragraph as a heading. Used as a heading, its content would drop out of the chunk
            block = {**block, "type": "text"}
            block_type = "text"
        if block_type == "heading":
            self.flush()  # when the heading changes, what was collected so far is a chunk under the previous heading
            self.heading = clean_heading(block["text"])
            return
        if block_type == "table":
            self.add_table(block)
        else:
            self.add_text(block)


def clean_heading(md: str) -> str:
    """'# <u>**CONSOLIDATED ...**</u>' -> 'CONSOLIDATED ...'"""
    text = md.lstrip("#").strip()
    text = re.sub(r"<[^>]+>", "", text)  # HTML tags
    return text.replace("*", "").strip()  # bold (**) and italic (*) marks


def split_text(text: str, block_type: str, limit: int, count) -> list[str]:
    """Split long text/list into pieces of at most limit tokens.

    Lists split by line (item), text by sentence. A single unit longer than limit stays as is (rare).
    """
    if block_type == "list":
        units = [line for line in text.split("\n") if line.strip()]
        joiner = "\n"
    else:
        # Split at the space after a period/question mark/exclamation mark. (?<=...) means "a position preceded by this"
        units = re.split(r"(?<=[.!?])\s+", text)
        joiner = " "

    pieces, current = [], []
    for unit in units:
        if current and count(joiner.join(current + [unit])) > limit:
            pieces.append(joiner.join(current))
            current = []
        current.append(unit)
    if current:
        pieces.append(joiner.join(current))
    return pieces


def is_caption(text: str, count) -> bool:
    """Is this a short description attached before a table: a sentence ending in ':', or an '(In millions ...)' unit note."""
    plain = text.strip().strip("*").strip()
    return count(plain) <= CAPTION_MAX_TOKENS and (plain.endswith(":") or plain.startswith("(In "))


def is_label_row(row: str) -> bool:
    """A row with only the first cell filled and the rest empty, like '| Weighted average number of shares: |  |  |  |'."""
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    return len(cells) > 1 and cells[0] != "" and all(c == "" for c in cells[1:])


def compact_table(md: str) -> str:
    """Shrink alignment spaces and long separator lines.

    Each '-' in '| ------------------ | ------- |' is a token, so a wide table spends over 100 tokens
    on separators alone. Content stays; the separator becomes '| --- | --- |'.
    """
    lines = []
    for line in md.split("\n"):
        if not line.strip():
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(set(c) <= set("-: ") and c for c in cells):  # separator row
            lines.append("| " + " | ".join("---" for _ in cells) + " |")
        else:
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def split_table(md: str, limit: int, count) -> list[str]:
    """Split a long markdown table into groups of rows.

    Each piece gets (1) the table's header row and separator and (2) the preceding section row again,
    so a single piece shows 'which year and which value' on its own.
    """
    lines = [line for line in md.split("\n") if line.strip()]
    if count(md) <= limit:
        return [md]

    # If the second line is a '| --- | --- |' separator, the first two lines are the header
    has_header = len(lines) > 1 and set(lines[1].replace("|", "").strip()) <= set("-: ")
    header = lines[:2] if has_header else []
    rows = lines[2:] if has_header else lines

    pieces, current, label = [], [], None
    for row in rows:
        # If adding this row would pass the limit, cut what has been collected so far into one piece
        if current and count("\n".join(header + current + [row])) > limit:
            # A piece ending in a section row would leave that row dangling with no content, so move it to the next piece
            carry = [current.pop()] if len(current) > 1 and is_label_row(current[-1]) else []
            pieces.append("\n".join(header + current))
            # Start a new piece. If there is a preceding section row, put it back at the front
            # (not if the row starting the piece is that section row itself)
            current = carry or ([label] if label and not is_label_row(row) else [])
        current.append(row)
        if is_label_row(row):
            label = row
    if current:
        pieces.append("\n".join(header + current))
    return pieces


def make_chunks(pages: list[dict], count_tokens, doc: dict) -> list[dict]:
    chunker = Chunker(count_tokens, doc)
    for page in pages:
        for block in page["blocks"]:
            chunker.add(block, page["page"])
    chunker.flush()  # whatever is left at the end
    return chunker.chunks


def make_chunks_v1(pages: list[dict], doc: dict) -> list[dict]:
    """v1 (before decision 010): one block = one chunk. Heading blocks become chunks too, and long blocks are not split.

    Kept to compare chunking strategies. Not used by the real pipeline.
    """
    chunks, heading = [], None
    exhibit_start = doc.get("exhibit_start_page") or 10**6
    for page in pages:
        section = "exhibit" if page["page"] >= exhibit_start else "body"
        for block in page["blocks"]:
            if block.get("type") == "heading":
                heading = clean_heading(block["text"])
            context = f"{doc_title(doc)} | p{page['page']} | {heading or ''}"
            chunks.append({
                "chunk_id": f"{doc['doc_id']}:c{len(chunks):04d}",
                "doc_id": doc["doc_id"],
                "doc_label": doc_label(doc),
                "doc_type": doc["doc_type"],
                "fiscal_year": doc["fiscal_year"],
                "page": page["page"],
                "section": section,
                "heading": heading,
                "type": block.get("type", "text"),
                "locations": [{"page": page["page"], "bbox": block["bbox"]}],
                "source_ids": [block["id"]],
                "text": block["text"],
                "embed_text": f"{context}\n{block['text']}",
            })
    return chunks


def report(chunks: list[dict], count_tokens) -> None:
    """Chunk statistics. Over 512 is measured on embed_text, too short on the body (text)."""
    embed_lengths = [count_tokens(c["embed_text"]) for c in chunks]
    text_lengths = [count_tokens(c["text"]) for c in chunks]

    print(f"chunks: {len(chunks)}")
    print("by type:", dict(collections.Counter(c["type"] for c in chunks)))
    print("cross-page chunks:", sum(len({loc['page'] for loc in c["locations"]}) > 1 for c in chunks))
    print(f"text tokens:  min {min(text_lengths)}, median {statistics.median(text_lengths)}, max {max(text_lengths)}")
    print(f"embed tokens: min {min(embed_lengths)}, median {statistics.median(embed_lengths)}, max {max(embed_lengths)}")

    too_long = [(c, n) for c, n in zip(chunks, embed_lengths) if n > MODEL_MAX_TOKENS]
    too_short = [(c, n) for c, n in zip(chunks, text_lengths) if n < MIN_TOKENS]

    print(f"\n> {MODEL_MAX_TOKENS} embed tokens (the end gets cut off): {len(too_long)}")
    for c, n in too_long:
        print(f"  {c['chunk_id']}  p{c['page']:<3} {c['type']:<6} {n}")

    print(f"\n< {MIN_TOKENS} text tokens (too short): {len(too_short)}")
    for c, n in too_short[:20]:
        print(f"  {c['chunk_id']}  p{c['page']:<3} {c['type']:<6} {n}  {c['text'][:50]!r}")


def save_jsonl(chunks: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"\nsaved {len(chunks)} chunks -> {path}")


def chunk_document(doc: dict, tokenizer, parser: str = "llamaparse") -> list[dict]:
    """Parsed pages -> chunk file. Shared by the upload pipeline and the CLI."""
    pages = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted(parsed_dir(doc, parser).glob("page_*.json"))]
    if not pages:
        raise RuntimeError(f"no parsed pages in {parsed_dir(doc, parser)}")

    def count_tokens(text: str) -> int:
        # Count without the special tokens ([CLS], [SEP]). EMBED_LIMIT leaves room for them
        return len(tokenizer.encode(text, add_special_tokens=False))

    chunks = make_chunks(pages, count_tokens, doc)
    save_jsonl(chunks, chunks_path(doc, parser))
    return chunks


if __name__ == "__main__":
    import argparse

    # Heavy libraries (including torch) are imported only when actually run.
    # That way tests and CI can import this file's pure functions cheaply.
    from sentence_transformers import SentenceTransformer

    parser = argparse.ArgumentParser(description="Parsed pages -> chunks")
    parser.add_argument("--doc", required=True, help="doc_id in data/sources.json")
    parser.add_argument("--parser", default="llamaparse", choices=["llamaparse", "pymupdf"])
    parser.add_argument("--strategy", default="v2", choices=["v2", "v1"])
    args = parser.parse_args()

    doc = get_doc(args.doc)
    pages = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted(parsed_dir(doc, args.parser).glob("page_*.json"))]
    if not pages:
        raise SystemExit(f"no parsed pages in {parsed_dir(doc, args.parser)}")

    model = SentenceTransformer("BAAI/bge-small-en-v1.5")
    tokenizer = model.tokenizer

    def count_tokens(text: str) -> int:
        # Count without the special tokens ([CLS], [SEP]). EMBED_LIMIT leaves room for them
        return len(tokenizer.encode(text, add_special_tokens=False))

    chunks = make_chunks(pages, count_tokens, doc) if args.strategy == "v2" else make_chunks_v1(pages, doc)
    report(chunks, count_tokens)
    save_jsonl(chunks, chunks_path(doc, args.parser, args.strategy))
