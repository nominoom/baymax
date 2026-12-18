"""Persistent Long-Term Memory Manager with SQLite FTS5 retrieval, retention, and explicit commands."""
import json
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.core.config import logger
from backend.db.database import MemoryRecord, utc_now
from backend.services.notifications import create_notification

CATEGORY_ALIASES = {
    "preference": "preferences",
    "preferences": "preferences",
    "project": "projects",
    "projects": "projects",
    "coursework": "academic",
    "academic": "academic",
    "date": "dates",
    "dates": "dates",
    "task": "tasks",
    "tasks": "tasks",
    "technical": "technical",
    "context": "context",
    "fact": "custom",
    "note": "custom",
    "general": "custom",
    "custom": "custom",
}

SENSITIVE_PATTERN = re.compile(
    r"\b(password|passwd|secret|api[_\s-]?key|token|ssn|social security|credit card|cvv|routing number|bank account|private key)\b",
    re.IGNORECASE,
)

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "what", "when",
    "where", "which", "who", "how", "are", "was", "were", "will", "would", "could",
    "should", "about", "into", "your", "mine", "my", "please", "baymax", "can", "you",
}

REMEMBER_PATTERNS = [
    (re.compile(r"\b(?:remember that|please remember|don't forget that|note that)\s+(.+)", re.IGNORECASE), None, 4),
    (re.compile(r"\b(?:remember this project configuration|remember my project setup|remember this setup)[:\s]*(.+)", re.IGNORECASE), "projects", 5),
    (re.compile(r"\b(?:remember this|save to memory)[:\s]+(.+)", re.IGNORECASE), "custom", 4),
    (re.compile(r"\b(?:my name is|i am studying|my major is|i go to)\s+(.+)", re.IGNORECASE), "academic", 4),
    (re.compile(r"\b(?:i prefer|always use|my favorite)\s+(.+)", re.IGNORECASE), "preferences", 3),
    (re.compile(r"\b(?:my class starts|my exam is|assignment due|project deadline is)\s+(.+)", re.IGNORECASE), "dates", 5),
]

FORGET_PATTERN = re.compile(
    r"\b(?:forget(?: the)?(?: information| memory| details| everything)? about|remove memory about|delete memory about)\s+(.+)",
    re.IGNORECASE,
)


def normalize_category(category: Optional[str]) -> str:
    if not category:
        return "custom"
    return CATEGORY_ALIASES.get(category.strip().lower(), category.strip().lower())


def _infer_category(content: str, fallback: Optional[str] = None) -> str:
    if fallback:
        return normalize_category(fallback)
    low = content.lower()
    if any(w in low for w in ("class", "course", "exam", "semester", "professor", "university", "canvas", "eecs", "homework", "assignment")):
        return "academic"
    if any(w in low for w in ("deadline", "due on", "tomorrow", "monday", "tuesday", "wednesday", "thursday", "friday", "am", "pm", "schedule", "birthday")):
        return "dates"
    if any(w in low for w in ("python", "fastapi", "sqlite", "tauri", "react", "windows", "docker", "ollama", "gpu", "cpu", "port", "server", "config")):
        return "technical"
    if any(w in low for w in ("project", "baymax", "milestone", "repo", "architecture")):
        return "projects"
    if any(w in low for w in ("todo", "task", "finish", "submit", "remind")):
        return "tasks"
    if any(w in low for w in ("prefer", "favorite", "like", "always", "never", "style")):
        return "preferences"
    return "custom"


def sync_memory_fts(db: Session, record: MemoryRecord) -> None:
    """Keep SQLite FTS5 index synchronized with approved MemoryRecord state."""
    try:
        db.execute(text("DELETE FROM memories_fts WHERE memory_id = :mid"), {"mid": record.id})
        if record.approved:
            db.execute(
                text(
                    "INSERT INTO memories_fts(memory_id, content, category, tags) "
                    "VALUES (:mid, :content, :category, :tags)"
                ),
                {
                    "mid": record.id,
                    "content": record.content,
                    "category": record.category,
                    "tags": record.tags_json or "[]",
                },
            )
    except Exception as exc:
        logger.warning(f"FTS5 sync warning: {exc}")


def remove_memory_fts(db: Session, memory_id: str) -> None:
    """Immediately remove deleted memory from active FTS5 retrieval index."""
    try:
        db.execute(text("DELETE FROM memories_fts WHERE memory_id = :mid"), {"mid": memory_id})
    except Exception as exc:
        logger.warning(f"FTS5 delete warning: {exc}")


def purge_expired_memories(db: Session) -> int:
    """Delete records whose retention window (7_days or 30_days) has elapsed."""
    now = utc_now()
    removed = 0
    for rec in db.query(MemoryRecord).filter(MemoryRecord.retention.in_(["7_days", "30_days"])).all():
        days = 7 if rec.retention == "7_days" else 30
        created = rec.created_at
        if created.tzinfo is None:
            from datetime import timezone
            created = created.replace(tzinfo=timezone.utc)
        if now - created > timedelta(days=days):
            remove_memory_fts(db, rec.id)
            db.delete(rec)
            removed += 1
    if removed:
        db.commit()
    return removed


def extract_memory_candidates_from_message(
    db: Session,
    user_message: str,
    conversation_id: str,
) -> Dict[str, Any]:
    """Handle explicit Remember/Forget commands and candidate extraction with approval gating."""
    created_candidates: List[Dict[str, Any]] = []
    forget_candidates: List[Dict[str, Any]] = []
    text_msg = user_message.strip()

    if len(text_msg) < 6 or len(text_msg) > 1200:
        return {"created_candidates": created_candidates, "forget_candidates": forget_candidates}

    # 1. Check explicit "Forget ... about <topic>" command
    forget_match = FORGET_PATTERN.search(text_msg)
    if forget_match:
        topic = re.sub(r"[^\w\s-]", " ", forget_match.group(1)).strip()
        tokens = [t for t in topic.lower().split() if len(t) >= 2 and t not in STOPWORDS]
        if tokens:
            matched = retrieve_relevant_memories(db, topic, limit=5, update_access=False)
            for m in matched:
                forget_candidates.append(
                    {
                        "id": m.id,
                        "content": m.content,
                        "category": m.category,
                    }
                )
        return {"created_candidates": created_candidates, "forget_candidates": forget_candidates}

    # 2. Check explicit Remember / preference patterns
    for pattern, explicit_cat, importance in REMEMBER_PATTERNS:
        match = pattern.search(text_msg)
        if match:
            extracted_body = match.group(1).strip() if match.lastindex else match.group(0).strip()
            candidate_text = extracted_body.rstrip(".")
            if len(candidate_text) < 4:
                candidate_text = text_msg
            is_sensitive = bool(SENSITIVE_PATTERN.search(candidate_text))
            category = _infer_category(candidate_text, explicit_cat)

            existing = (
                db.query(MemoryRecord)
                .filter(MemoryRecord.content == candidate_text)
                .first()
            )
            if not existing:
                rec = MemoryRecord(
                    content=candidate_text,
                    category=category,
                    source="conversation_candidate",
                    source_conversation_id=conversation_id,
                    retention="permanent",
                    approved=False,  # Always require explicit user approval before active injection
                    sensitivity="sensitive" if is_sensitive else "standard",
                    importance=importance,
                    tags_json=json.dumps(["auto-detected", "sensitive"] if is_sensitive else ["auto-detected"]),
                )
                db.add(rec)
                db.commit()
                db.refresh(rec)
                created_candidates.append(
                    {
                        "id": rec.id,
                        "content": rec.content,
                        "category": rec.category,
                        "sensitivity": rec.sensitivity,
                    }
                )
                create_notification(
                    category="memory_approval",
                    title="Memory Approval Requested",
                    message=f"[{category}] {candidate_text[:140]}",
                    severity="warning" if is_sensitive else "info",
                    dedupe_key=f"mem_cand_{rec.id}",
                    source_type="memory",
                    source_id=rec.id,
                    db=db,
                )
            break

    return {"created_candidates": created_candidates, "forget_candidates": forget_candidates}


def retrieve_relevant_memories(
    db: Session,
    query_text: str,
    limit: int = 6,
    update_access: bool = True,
) -> List[MemoryRecord]:
    """Retrieve relevant approved memories using SQLite FTS5 + keyword/importance ranking."""
    purge_expired_memories(db)

    tokens = [
        t for t in re.findall(r"[a-zA-Z0-9_]+", (query_text or "").lower())
        if len(t) >= 2 and t not in STOPWORDS
    ]

    selected_ids: List[str] = []
    if tokens:
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:10])
        try:
            rows = db.execute(
                text(
                    "SELECT m.id FROM memories_fts f "
                    "JOIN memories m ON m.id = f.memory_id "
                    "WHERE memories_fts MATCH :q AND m.approved = 1 "
                    "ORDER BY bm25(memories_fts) ASC, m.importance DESC "
                    "LIMIT :lim"
                ),
                {"q": fts_query, "lim": limit},
            ).fetchall()
            selected_ids = [r[0] for r in rows]
        except Exception as exc:
            logger.warning(f"FTS5 query fallback: {exc}")

    results: List[MemoryRecord] = []
    if selected_ids:
        records = (
            db.query(MemoryRecord)
            .filter(MemoryRecord.id.in_(selected_ids), MemoryRecord.approved == True)
            .all()
        )
        by_id = {r.id: r for r in records}
        results = [by_id[mid] for mid in selected_ids if mid in by_id]

    # Supplement with up to 2 highest-importance core memories if slot budget remains
    if len(results) < limit:
        existing_ids = {r.id for r in results}
        fallback_rows = (
            db.query(MemoryRecord)
            .filter(MemoryRecord.approved == True, MemoryRecord.importance >= 4)
            .order_by(MemoryRecord.importance.desc(), MemoryRecord.updated_at.desc())
            .limit(max(0, min(2, limit - len(results))))
            .all()
        )
        for r in fallback_rows:
            if r.id not in existing_ids:
                results.append(r)

    if update_access and results:
        now = utc_now()
        for r in results:
            r.last_accessed_at = now
        db.commit()

    return results[:limit]


def build_memory_context_block(
    db: Session,
    query_text: str = "",
    limit: int = 6,
) -> str:
    """Retrieve only contextually relevant approved memories for model prompt injection."""
    memories = retrieve_relevant_memories(db, query_text=query_text, limit=limit, update_access=True)
    if not memories:
        return ""

    lines = [f"- [{m.category.upper()}] {m.content}" for m in memories]
    return "\n\nVerified Relevant User Memory Context:\n" + "\n".join(lines)
