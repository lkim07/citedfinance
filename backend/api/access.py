"""Who can see and change which folder (Phase 11-3 step 3, docs/design/auth.md).

Every endpoint checks through this one module: when rules are scattered, the one place that forgets becomes the hole.

    Folder                owner_id    View              Change (upload, rename, delete, move, reprocess)
    Sample original       NULL        anyone signed in  admins only
    User folder           that user   that user         that user

Each user gets their own copy of the sample originals (samples.py, decision 060). So the same company does not appear twice,
lists (folders, documents) show originals to admins only (listed). Read access stays: public filings are not secret,
and links and tests that open them by id keep working.

Another user's folder answers 404, not 403: saying "it exists but you can't see it" lets people probe folder ids.
Admins cannot see other users' private folders either (they are operators, with no reason to read users' documents).
"""

from fastapi import HTTPException

import store


def can_read(company: dict, user: dict) -> bool:
    return company.get("owner_id") is None or company["owner_id"] == user["id"]


def listed(company: dict, user: dict) -> bool:
    """Folders to list: readable, and sample originals only for admins (regular users see their own copies)."""
    return can_read(company, user) and (company.get("owner_id") is not None or bool(user.get("is_admin")))


def can_write(company: dict, user: dict) -> bool:
    if company.get("owner_id") is None:
        return bool(user.get("is_admin"))
    return company["owner_id"] == user["id"]


def company_for(conn, user: dict, company_id: str, write: bool = False) -> dict:
    company = store.get_company(conn, company_id)
    if company is None or not can_read(company, user):
        raise HTTPException(404, f"unknown folder: {company_id}")
    if write and not can_write(company, user):
        raise HTTPException(403, "sample folders are read-only")
    return company


def document_for(conn, user: dict, doc_id: str, write: bool = False) -> dict:
    doc = store.get_document(conn, doc_id)
    if doc is None:
        raise HTTPException(404, f"unknown document: {doc_id}")
    try:
        company_for(conn, user, doc["company_id"], write)
    except HTTPException as e:
        if e.status_code == 404:  # asked by document id: answer that the document does not exist (do not reveal the folder name)
            raise HTTPException(404, f"unknown document: {doc_id}") from e
        raise
    return doc


def readable_company_ids(conn, user: dict) -> set[str]:
    return {c["company_id"] for c in store.list_companies(conn) if can_read(c, user)}


def describe(company: dict, user: dict) -> dict:
    """For the screen: whether this is a sample original and whether this user can change it. A copy has its original folder in sample_of."""
    return {**company, "shared": company.get("owner_id") is None, "read_only": not can_write(company, user)}
