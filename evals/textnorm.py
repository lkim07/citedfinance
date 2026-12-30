"""Normalization used to compare quotes and chunks. eval_retrieval.py and validate.py must use the same rules.

(If validate.py checked with different rules, "validation passes but the eval cannot find it" would happen.)
"""
import re


def norm(text: str) -> str:
    """Erase notation differences between the two parsers: markdown/HTML symbols, table |, special spaces, '7 %' vs '7%', '$ 507' vs '$507'."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[*#|]", " ", text)
    text = text.replace("\\", " ")  # remove markdown escapes (\*)
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+%", "%", text)
    text = re.sub(r"\$\s+", "$", text)  # "$ 507" (PyMuPDF) vs "$507" (some LlamaParse tables): the same number
    return re.sub(r"\s+", " ", text).strip().lower()