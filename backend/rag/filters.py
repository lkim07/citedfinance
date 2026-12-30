"""Milvus filter expressions. Kept apart from answer.py so CI can test them without the embedding model."""


def build_filter(docs: list[str] | None = None, company: str | None = None) -> str:
    """Body only by default (decision 014). With docs, only those documents (decision 019).

    company is the company boundary (decision 033). Code always applies it, separately from the docs the router (possibly an LLM) picked:
    even if the router is wrong, another company's chunks never get in.
    """
    expr = 'section == "body"'
    if company:
        if not company.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"bad company id: {company!r}")  # it goes straight into the filter string, so block it
        expr += f' and company_id == "{company}"'
    if docs:
        expr += " and doc_id in [" + ", ".join(f'"{d}"' for d in docs) + "]"
    return expr