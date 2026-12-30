"""Answer history (Phase 10-7, decision 049).

    GET /answers?kind=ask&company_id=vlo     recent questions (without answer bodies). stale = documents changed since
    GET /answers/{id}                        the saved answer as is (the screen redraws it; no LLM call)
    DELETE /answers/{id}                     delete one record
    DELETE /answers?kind=ask&company_id=vlo  delete all records for that folder (compare: without company_id)

The server saves when /ask and /compare/stream send an answer (the screen does not send it separately, so the sent and saved answers
cannot differ). It saves exactly what was sent: highlight coordinates are coordinates in the PDF file, so without reprocessing the document
they stay correct. Recomputing at open time could highlight the wrong place if reprocessing changed chunk numbers.

History belongs to whoever asked (Phase 11-3): lists and opens show only the signed-in user's answers. Another user's answer id is 404.
"""

from contextlib import closing

from fastapi import APIRouter, Depends, HTTPException, Query

import store
from auth_api import current_user

router = APIRouter()


def save(kind: str, company_ids: list[str], question: str, response: dict, user_id: int | None = None) -> int | None:
    """Save an answer and return its id. If saving fails the answer is still sent (history is extra). History belongs to whoever asked."""
    try:
        with closing(store.connect()) as conn:
            return store.add_answer(conn, kind, company_ids, question, response, user_id=user_id)
    except Exception as e:  # noqa: BLE001
        print(f"[history] could not save the answer: {e}")
        return None


@router.get("/answers")
def list_answers(kind: str = Query(pattern="^(ask|compare)$"), company_id: str | None = None,
                 limit: int = Query(default=20, ge=1, le=100), user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        return store.list_answers(conn, kind, company_id, limit, user_id=user["id"])


@router.get("/answers/{answer_id}")
def get_answer(answer_id: int, user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        answer = store.get_answer(conn, answer_id, user_id=user["id"])
    if answer is None:
        raise HTTPException(404, f"unknown answer: {answer_id}")
    return answer

@router.delete("/answers/{answer_id}", status_code=204)
def delete_answer(answer_id: int, user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        if store.delete_answers(conn, user["id"], answer_id=answer_id) == 0:
            raise HTTPException(404, f"unknown answer: {answer_id}")


@router.delete("/answers")
def clear_answers(kind: str = Query(pattern="^(ask|compare)$"), company_id: str | None = None,
                  user: dict = Depends(current_user)):
    with closing(store.connect()) as conn:
        return {"deleted": store.delete_answers(conn, user["id"], kind=kind, company_id=company_id)}
