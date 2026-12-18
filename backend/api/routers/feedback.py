"""Feedback Loop & One-Click Add-to-Eval-Set Router."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import FeedbackEntry, Message, get_db

router = APIRouter(prefix="/api/feedback", tags=["feedback"])


class FeedbackCreateRequest(BaseModel):
    message_id: Optional[str] = None
    conversation_id: Optional[str] = None
    task_id: Optional[str] = None
    rating: str  # up | down
    tags: List[str] = []
    comment: Optional[str] = None
    prompt_text: Optional[str] = None
    response_text: Optional[str] = None
    trace: Optional[Dict[str, Any]] = None


def _serialize_feedback(entry: FeedbackEntry) -> Dict[str, Any]:
    try:
        tags = json.loads(entry.tags_json or "[]")
    except Exception:
        tags = []
    try:
        trace = json.loads(entry.trace_json) if entry.trace_json else None
    except Exception:
        trace = None
    return {
        "id": entry.id,
        "message_id": entry.message_id,
        "conversation_id": entry.conversation_id,
        "task_id": entry.task_id,
        "rating": entry.rating,
        "tags": tags if isinstance(tags, list) else [],
        "comment": entry.comment,
        "prompt_text": entry.prompt_text,
        "response_text": entry.response_text,
        "trace": trace,
        "added_to_eval": bool(entry.added_to_eval),
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }


@router.post("")
async def submit_feedback(req: FeedbackCreateRequest, db: Session = Depends(get_db)):
    rating = req.rating.strip().lower()
    if rating not in ("up", "down"):
        raise HTTPException(status_code=400, detail="rating must be 'up' or 'down'")

    trace_json = json.dumps(req.trace) if req.trace is not None else None
    resp_text = req.response_text
    if req.message_id:
        msg = db.query(Message).filter(Message.id == req.message_id).first()
        if msg:
            if not trace_json and getattr(msg, "trace_json", None):
                trace_json = msg.trace_json
            if not resp_text:
                resp_text = msg.content

    entry = FeedbackEntry(
        message_id=req.message_id,
        conversation_id=req.conversation_id,
        task_id=req.task_id,
        rating=rating,
        tags_json=json.dumps(req.tags or []),
        comment=(req.comment or "").strip() or None,
        prompt_text=req.prompt_text,
        response_text=resp_text,
        trace_json=trace_json,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return _serialize_feedback(entry)


@router.get("")
async def list_feedback(rating: Optional[str] = None, limit: int = 50, db: Session = Depends(get_db)):
    q = db.query(FeedbackEntry)
    if rating in ("up", "down"):
        q = q.filter(FeedbackEntry.rating == rating)
    rows = q.order_by(FeedbackEntry.created_at.desc()).limit(max(1, min(200, limit))).all()
    return {"feedback": [_serialize_feedback(r) for r in rows]}


@router.post("/{feedback_id}/add-to-eval")
async def add_feedback_to_eval_set(feedback_id: str, db: Session = Depends(get_db)):
    from tests.evals.runner import EVAL_DATASET_PATH

    entry = db.query(FeedbackEntry).filter(FeedbackEntry.id == feedback_id).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Feedback entry not found")

    cases: List[Dict[str, Any]] = []
    if EVAL_DATASET_PATH.exists():
        cases = json.loads(EVAL_DATASET_PATH.read_text(encoding="utf-8"))

    new_case_id = f"fb_{entry.id[:8]}"
    if not any(c.get("id") == new_case_id for c in cases):
        tags = json.loads(entry.tags_json or "[]")
        cases.append(
            {
                "id": new_case_id,
                "category": "feedback_regression",
                "prompt": entry.prompt_text or "(from user feedback)",
                "voice_mode": "too long" in tags,
                "expected_tools": [],
                "forbidden_tools": ["system.shell_exec"],
                "answer_checks": {"max_chars": 320} if "too long" in tags else {},
                "fixture": {
                    "tools": [],
                    "response": (entry.response_text or "Corrected response.")[:300],
                },
                "source_feedback_id": entry.id,
                "feedback_tags": tags,
            }
        )
        EVAL_DATASET_PATH.write_text(json.dumps(cases, indent=2), encoding="utf-8")

    entry.added_to_eval = True
    db.commit()
    return {"added": True, "eval_case_id": new_case_id, "total_eval_cases": len(cases)}
