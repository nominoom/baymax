"""Persistent Long-Term Memory Manager with Hybrid FTS5+Vector RRF Retrieval, LLM Extraction & Consolidation."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.agents.context import resolve_time_expression
from backend.core.config import logger, settings
from backend.core.settings_cache import get_cached_setting, invalidate_settings_cache
from backend.db.database import AppSetting, MemoryRecord, utc_now
from backend.services.notifications import create_notification

EXTRACTION_MODEL = "gpt-5.4-nano"
OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"
LOCAL_EMBEDDING_MODEL = "local-hash-256"
LOCAL_EMBEDDING_DIM = 256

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

VALID_CATEGORIES = frozenset(
    {"preferences", "projects", "academic", "dates", "tasks", "technical", "context", "custom"}
)

SENSITIVE_PATTERN = re.compile(
    r"\b(password|passwd|secret|api[_\s-]?key|token|ssn|social security|credit card|cvv|routing number|bank account|private key)\b",
    re.IGNORECASE,
)

# Word-boundary regexes (fixes substring bugs like 'am' in 'I am', 'port' in 'important', 'like' in 'likely')
_CAT_ACADEMIC_RE = re.compile(
    r"\b(class|classes|course|courses|exam|exams|midterm|final|semester|professor|university|college|canvas|eecs|homework|assignment|lecture|major|gpa)\b",
    re.IGNORECASE,
)
_CAT_DATES_RE = re.compile(
    r"(?:\b(deadline|deadlines|due\s+on|due\s+date|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|schedule|birthday|anniversary)\b|\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b)",
    re.IGNORECASE,
)
_CAT_TECHNICAL_RE = re.compile(
    r"\b(python|fastapi|sqlite|tauri|react|windows|docker|ollama|gpu|cpu|port|server|config|neoforge|minecraft|linux|git|vscode|typescript|vite)\b",
    re.IGNORECASE,
)
_CAT_PROJECTS_RE = re.compile(
    r"\b(project|projects|baymax|milestone|milestones|repo|repository|architecture|roadmap)\b",
    re.IGNORECASE,
)
_CAT_TASKS_RE = re.compile(
    r"\b(todo|to-do|task|tasks|finish|submit|remind|reminder|follow\s+up)\b",
    re.IGNORECASE,
)
_CAT_PREFERENCES_RE = re.compile(
    r"\b(prefer|prefers|preferred|favorite|favourite|dislike|always\s+use|never\s+use|my\s+style)\b",
    re.IGNORECASE,
)

_EXPIRY_HINT_RE = re.compile(
    r"\b(tomorrow|next\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"this\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"in\s+\d+\s+(?:day|days|week|weeks))\b",
    re.IGNORECASE,
)

_TRIVIAL_TURN_RE = re.compile(
    r"^(?:hi|hello|hey|thanks|thank you|thx|ok|okay|cool|got it|sounds good|yes|no|yep|nope|stop|bye|good morning|good night)[\s!.,?]*$",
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
    norm = CATEGORY_ALIASES.get(category.strip().lower(), category.strip().lower())
    return norm if norm in VALID_CATEGORIES else "custom"


def _infer_category(content: str, fallback: Optional[str] = None) -> str:
    """Infer a memory category using word-boundary regexes so substrings never mis-categorize."""
    if fallback:
        return normalize_category(fallback)
    txt = content or ""
    if _CAT_ACADEMIC_RE.search(txt):
        return "academic"
    if _CAT_DATES_RE.search(txt):
        return "dates"
    if _CAT_TECHNICAL_RE.search(txt):
        return "technical"
    if _CAT_PROJECTS_RE.search(txt):
        return "projects"
    if _CAT_TASKS_RE.search(txt):
        return "tasks"
    if _CAT_PREFERENCES_RE.search(txt):
        return "preferences"
    return "custom"


def infer_expiry_from_text(
    content: str,
    now_override: Optional[datetime] = None,
) -> Optional[datetime]:
    """Infer a date-bound expires_at timestamp (UTC) from phrases like 'exam Thursday' or 'due tomorrow'."""
    txt = (content or "").strip()
    if not txt:
        return None
    # Only infer expiry for clearly time-bound events/deadlines/reminders
    if not re.search(r"\b(exam|quiz|test|midterm|final|due|deadline|meeting|appointment|submit|tomorrow|presentation|interview)\b", txt, re.IGNORECASE):
        return None
    m = _EXPIRY_HINT_RE.search(txt)
    if not m:
        return None
    expr = m.group(1).strip()
    low = expr.lower()
    if low in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"):
        expr = f"this {low}"
    resolved = resolve_time_expression(settings.timezone, expr, now_override=now_override)
    iso_val = resolved.get("resolved_iso")
    if not iso_val:
        return None
    try:
        dt = datetime.fromisoformat(iso_val)
        # Keep memory active through the event day + 1 day buffer
        end_of_next_day = dt.replace(hour=23, minute=59, second=59, microsecond=0) + timedelta(days=1)
        return end_of_next_day.astimezone(timezone.utc)
    except Exception:
        return None


def _parse_iso_dt(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# FTS5 Synchronization & Expiration
# ---------------------------------------------------------------------------

def sync_memory_fts(db: Session, record: MemoryRecord) -> None:
    """Keep SQLite FTS5 index synchronized with active (approved & non-superseded) MemoryRecord state."""
    try:
        db.execute(text("DELETE FROM memories_fts WHERE memory_id = :mid"), {"mid": record.id})
        if record.approved and not getattr(record, "superseded_by", None):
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
    """Immediately remove deleted or superseded memory from active FTS5 retrieval index."""
    try:
        db.execute(text("DELETE FROM memories_fts WHERE memory_id = :mid"), {"mid": memory_id})
    except Exception as exc:
        logger.warning(f"FTS5 delete warning: {exc}")


def purge_expired_memories(db: Session) -> int:
    """Delete records whose retention window (7_days / 30_days) or explicit expires_at has elapsed."""
    now = utc_now()
    removed = 0
    candidates = db.query(MemoryRecord).all()
    for rec in candidates:
        expired = False
        if rec.retention in ("7_days", "30_days") and rec.created_at:
            days = 7 if rec.retention == "7_days" else 30
            created = rec.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if now - created > timedelta(days=days):
                expired = True
        exp = getattr(rec, "expires_at", None)
        if exp is not None:
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if now >= exp:
                expired = True
        if expired:
            remove_memory_fts(db, rec.id)
            db.delete(rec)
            removed += 1
    if removed:
        db.commit()
    return removed


# ---------------------------------------------------------------------------
# Embeddings & Hybrid Reciprocal Rank Fusion (RRF) Retrieval
# ---------------------------------------------------------------------------

def pack_embedding(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-8:
        arr = arr / norm
    return arr.tobytes()


def unpack_embedding(blob: Optional[bytes]) -> Optional[np.ndarray]:
    if not blob:
        return None
    try:
        arr = np.frombuffer(blob, dtype=np.float32)
        return arr if arr.size > 0 else None
    except Exception:
        return None


def compute_local_embedding(text_str: str, dim: int = LOCAL_EMBEDDING_DIM) -> np.ndarray:
    """Deterministic local normalized word + char-trigram vector (zero network cost, works offline)."""
    vec = np.zeros(dim, dtype=np.float32)
    tokens = re.findall(r"[a-z0-9_]+", (text_str or "").lower())
    for tok in tokens:
        if len(tok) < 2 or tok in STOPWORDS:
            continue
        h = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).hexdigest(), 16)
        vec[h % dim] += 2.0
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                tri = tok[i : i + 3]
                th = int(hashlib.blake2b(tri.encode("utf-8"), digest_size=4).hexdigest(), 16)
                vec[th % dim] += 0.5
    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec /= norm
    return vec


async def compute_embedding_async(db: Session, text_str: str) -> Tuple[Optional[bytes], Optional[str]]:
    """Compute an embedding using configured provider (`openai` text-embedding-3-small | `local` | `off`)."""
    provider = str(get_cached_setting(db, "memory_embedding_provider", "openai") or "openai").strip().lower()
    if provider == "off" or not (text_str or "").strip():
        return None, None

    if provider == "openai":
        try:
            from backend.ai.openai_client import (
                BudgetExceededError,
                enforce_budget_limit,
                get_openai_api_key,
                openai_engine,
                record_openai_usage,
            )

            api_key = get_openai_api_key()
            if api_key:
                enforce_budget_limit(db)
                client = await openai_engine.get_client(api_key, timeout_seconds=15.0)
                resp = await client.embeddings.create(
                    model=OPENAI_EMBEDDING_MODEL,
                    input=text_str.strip()[:4000],
                )
                usage = getattr(resp, "usage", None)
                in_tok = int(getattr(usage, "prompt_tokens", 0) or max(1, len(text_str) // 4))
                record_openai_usage(
                    db=db,
                    model=OPENAI_EMBEDDING_MODEL,
                    input_tokens=in_tok,
                    output_tokens=0,
                    conversation_id=None,
                    status="embedding",
                )
                emb = resp.data[0].embedding
                return pack_embedding(np.asarray(emb, dtype=np.float32)), OPENAI_EMBEDDING_MODEL
        except BudgetExceededError:
            logger.debug("Budget cutoff active; falling back to local memory embedding.")
        except Exception as exc:
            logger.debug(f"OpenAI embedding unavailable ({exc}); falling back to local embedding.")

    return pack_embedding(compute_local_embedding(text_str)), LOCAL_EMBEDDING_MODEL


def ensure_local_embedding(record: MemoryRecord) -> None:
    """Synchronously populate a local embedding blob if the record does not have one yet."""
    if not getattr(record, "embedding_blob", None) and record.content:
        record.embedding_blob = pack_embedding(compute_local_embedding(record.content))
        record.embedding_model = LOCAL_EMBEDDING_MODEL


def reciprocal_rank_fusion(
    fts_ids: List[str],
    vec_ids: List[str],
    k: int = 60,
) -> Dict[str, float]:
    """Fuse two ranked ID lists using Reciprocal Rank Fusion: score = sum(1 / (k + rank))."""
    scores: Dict[str, float] = {}
    for rank, mid in enumerate(fts_ids, start=1):
        scores[mid] = scores.get(mid, 0.0) + 1.0 / (k + rank)
    for rank, mid in enumerate(vec_ids, start=1):
        scores[mid] = scores.get(mid, 0.0) + 1.0 / (k + rank)
    return scores


def _rank_by_cosine_similarity(
    records: List[MemoryRecord],
    query_vec: np.ndarray,
    model_filter: Optional[str] = None,
    min_score: float = 0.05,
) -> List[str]:
    scored: List[Tuple[float, str]] = []
    q_norm = float(np.linalg.norm(query_vec))
    if q_norm <= 1e-8:
        return []
    q_unit = query_vec / q_norm

    for rec in records:
        if model_filter and getattr(rec, "embedding_model", None) != model_filter:
            continue
        vec = unpack_embedding(getattr(rec, "embedding_blob", None))
        if vec is None or vec.shape != q_unit.shape:
            continue
        sim = float(np.dot(q_unit, vec))
        if sim >= min_score:
            scored.append((sim, rec.id))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [mid for _, mid in scored]


def retrieve_relevant_memories(
    db: Session,
    query_text: str,
    limit: int = 6,
    update_access: bool = True,
    query_embedding: Optional[np.ndarray] = None,
    query_embedding_model: Optional[str] = None,
) -> List[MemoryRecord]:
    """Hybrid retrieval: fuse FTS5 bm25 and vector cosine ranks via RRF, then re-rank by importance & recency decay.

    Note: Does NOT run purge_expired_memories on the hot path (handled by daily APScheduler job).
    """
    now = utc_now()
    active_records = (
        db.query(MemoryRecord)
        .filter(
            MemoryRecord.approved == True,
            MemoryRecord.superseded_by.is_(None),
        )
        .all()
    )
    # Exclude any date-expired memories from active retrieval without mutating DB on read path
    valid_records: List[MemoryRecord] = []
    for rec in active_records:
        exp = getattr(rec, "expires_at", None)
        if exp is not None:
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if now >= exp:
                continue
        valid_records.append(rec)

    if not valid_records:
        return []

    by_id = {r.id: r for r in valid_records}

    # 1. FTS5 bm25 ranking
    tokens = [
        t for t in re.findall(r"[a-zA-Z0-9_]+", (query_text or "").lower())
        if len(t) >= 2 and t not in STOPWORDS
    ]
    fts_ids: List[str] = []
    if tokens:
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])
        try:
            rows = db.execute(
                text(
                    "SELECT m.id FROM memories_fts f "
                    "JOIN memories m ON m.id = f.memory_id "
                    "WHERE memories_fts MATCH :q AND m.approved = 1 AND m.superseded_by IS NULL "
                    "ORDER BY bm25(memories_fts) ASC "
                    "LIMIT :lim"
                ),
                {"q": fts_query, "lim": max(limit * 3, 20)},
            ).fetchall()
            fts_ids = [r[0] for r in rows if r[0] in by_id]
        except Exception as exc:
            logger.warning(f"FTS5 query fallback: {exc}")

    # 2. Vector cosine similarity ranking
    vec_ids: List[str] = []
    if query_embedding is not None:
        vec_ids = _rank_by_cosine_similarity(valid_records, query_embedding, model_filter=query_embedding_model)
    elif (query_text or "").strip():
        local_q = compute_local_embedding(query_text)
        # Ensure local vectors exist in memory for cosine scoring even if record has no blob yet
        scored_local: List[Tuple[float, str]] = []
        for rec in valid_records:
            vec = (
                unpack_embedding(rec.embedding_blob)
                if getattr(rec, "embedding_model", None) == LOCAL_EMBEDDING_MODEL and rec.embedding_blob
                else compute_local_embedding(rec.content)
            )
            if vec is not None and vec.shape == local_q.shape:
                sim = float(np.dot(local_q, vec))
                if sim >= 0.08:
                    scored_local.append((sim, rec.id))
        scored_local.sort(key=lambda item: item[0], reverse=True)
        vec_ids = [mid for _, mid in scored_local[: max(limit * 3, 20)]]

    # 3. Reciprocal Rank Fusion + Importance & Recency Decay Re-ranking
    rrf_scores = reciprocal_rank_fusion(fts_ids, vec_ids, k=60)
    reranked: List[Tuple[float, MemoryRecord]] = []
    for mid, base_rrf in rrf_scores.items():
        rec = by_id.get(mid)
        if not rec:
            continue
        imp = max(1, min(5, int(rec.importance or 3)))
        importance_boost = 1.0 + 0.12 * (imp - 3)
        ref_dt = rec.last_accessed_at or rec.updated_at or rec.created_at or now
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=timezone.utc)
        age_days = max(0.0, (now - ref_dt).total_seconds() / 86400.0)
        recency_decay = math.exp(-age_days / 90.0)
        final_score = base_rrf * importance_boost * (0.65 + 0.35 * recency_decay)
        reranked.append((final_score, rec))

    reranked.sort(key=lambda item: item[0], reverse=True)
    results = [rec for _, rec in reranked[:limit]]

    # Supplement with up to 2 highest-importance active memories if slot budget remains
    if len(results) < limit:
        existing_ids = {r.id for r in results}
        high_imp = sorted(
            [r for r in valid_records if r.id not in existing_ids and int(r.importance or 0) >= 4],
            key=lambda r: (int(r.importance or 0), r.updated_at or now),
            reverse=True,
        )
        for r in high_imp[: min(2, limit - len(results))]:
            results.append(r)

    if update_access and results:
        for r in results:
            r.last_accessed_at = now
        db.commit()

    return results[:limit]


def build_memory_context_block(
    db: Session,
    query_text: str = "",
    limit: int = 6,
) -> str:
    """Retrieve contextually relevant approved memories for per-turn prompt injection."""
    memories = retrieve_relevant_memories(db, query_text=query_text, limit=limit, update_access=True)
    if not memories:
        return ""

    lines = [f"- [{m.category.upper()}] {m.content}" for m in memories]
    return "\n\nVerified Relevant User Memory Context:\n" + "\n".join(lines)


# ---------------------------------------------------------------------------
# Core Profile Sync & Supersede Helper
# ---------------------------------------------------------------------------

def sync_core_profile_from_memory(db: Session, record: MemoryRecord) -> bool:
    """If an approved memory is tagged 'core', append it to the static core_profile setting."""
    if not record.approved or getattr(record, "superseded_by", None):
        return False
    try:
        tags = json.loads(record.tags_json or "[]")
    except Exception:
        tags = []
    if not any(str(t).strip().lower() == "core" for t in tags):
        return False

    row = db.query(AppSetting).filter(AppSetting.key == "core_profile").first()
    existing_text = ""
    if row:
        try:
            existing_text = str(json.loads(row.value_json) or "")
        except Exception:
            existing_text = ""

    clean_fact = record.content.strip()
    if not clean_fact or clean_fact.lower() in existing_text.lower():
        return False

    new_line = f"- {clean_fact}"
    updated = f"{existing_text.rstrip()}\n{new_line}".strip() if existing_text.strip() else new_line
    if row:
        row.value_json = json.dumps(updated)
        row.updated_at = utc_now()
    else:
        db.add(AppSetting(key="core_profile", value_json=json.dumps(updated), category="ai"))
    invalidate_settings_cache()
    return True


def apply_supersede(db: Session, old_memory_id: Optional[str], new_memory: MemoryRecord) -> bool:
    """Mark an older memory record as superseded by a newly approved memory and remove it from FTS5."""
    if not old_memory_id or old_memory_id == new_memory.id:
        return False
    old_rec = db.query(MemoryRecord).filter(MemoryRecord.id == old_memory_id).first()
    if not old_rec or old_rec.superseded_by:
        return False
    old_rec.superseded_by = new_memory.id
    old_rec.updated_at = utc_now()
    remove_memory_fts(db, old_rec.id)
    return True


# ---------------------------------------------------------------------------
# Explicit Pattern Extraction + Background LLM Extraction
# ---------------------------------------------------------------------------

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
    auto_approve_enabled = bool(get_cached_setting(db, "memory_auto_approve_non_sensitive", False))

    for pattern, explicit_cat, importance in REMEMBER_PATTERNS:
        match = pattern.search(text_msg)
        if match:
            extracted_body = match.group(1).strip() if match.lastindex else match.group(0).strip()
            candidate_text = extracted_body.rstrip(".")
            if len(candidate_text) < 4:
                candidate_text = text_msg
            is_sensitive = bool(SENSITIVE_PATTERN.search(candidate_text))
            category = _infer_category(candidate_text, explicit_cat)
            expires_at = infer_expiry_from_text(candidate_text)

            existing = (
                db.query(MemoryRecord)
                .filter(MemoryRecord.content == candidate_text, MemoryRecord.superseded_by.is_(None))
                .first()
            )
            if not existing:
                should_approve = auto_approve_enabled and not is_sensitive
                rec = MemoryRecord(
                    content=candidate_text,
                    category=category,
                    source="conversation_candidate",
                    source_conversation_id=conversation_id,
                    retention="permanent",
                    approved=should_approve,
                    sensitivity="sensitive" if is_sensitive else "standard",
                    importance=importance,
                    expires_at=expires_at,
                    tags_json=json.dumps(["auto-detected", "sensitive"] if is_sensitive else ["auto-detected"]),
                )
                ensure_local_embedding(rec)
                db.add(rec)
                db.commit()
                db.refresh(rec)
                if should_approve:
                    sync_memory_fts(db, rec)
                    sync_core_profile_from_memory(db, rec)
                    db.commit()
                created_candidates.append(
                    {
                        "id": rec.id,
                        "content": rec.content,
                        "category": rec.category,
                        "sensitivity": rec.sensitivity,
                        "approved": rec.approved,
                        "expires_at": rec.expires_at.isoformat() if rec.expires_at else None,
                    }
                )
                if not should_approve:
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


def is_trivial_turn(user_message: str) -> bool:
    clean = (user_message or "").strip()
    if len(clean) < 15:
        return True
    if _TRIVIAL_TURN_RE.match(clean):
        return True
    return False


def parse_extraction_payload(
    raw_json: str,
    now_override: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Parse and validate structured JSON candidates returned by the LLM extractor."""
    if not raw_json or not raw_json.strip():
        return []
    try:
        data = json.loads(raw_json)
    except Exception:
        return []

    raw_items = data.get("candidates") if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        return []

    parsed: List[Dict[str, Any]] = []
    for item in raw_items[:5]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if len(content) < 6:
            continue
        is_sens_regex = bool(SENSITIVE_PATTERN.search(content))
        raw_sens = str(item.get("sensitivity") or "standard").strip().lower()
        sensitivity = "sensitive" if (is_sens_regex or raw_sens == "sensitive") else "standard"

        raw_cat = item.get("category")
        category = normalize_category(raw_cat) if raw_cat else _infer_category(content)
        try:
            importance = max(1, min(5, int(item.get("importance", 3))))
        except Exception:
            importance = 3

        expires_at = _parse_iso_dt(item.get("expires_at"))
        if expires_at is None:
            expires_at = infer_expiry_from_text(content, now_override=now_override)

        supersedes_id = item.get("supersedes_id")
        if supersedes_id is not None:
            supersedes_id = str(supersedes_id).strip() or None

        raw_tags = item.get("tags")
        tags = [str(t).strip().lower() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
        if "llm-extracted" not in tags:
            tags.append("llm-extracted")
        if sensitivity == "sensitive" and "sensitive" not in tags:
            tags.append("sensitive")

        parsed.append(
            {
                "content": content[:500],
                "category": category,
                "importance": importance,
                "expires_at": expires_at,
                "sensitivity": sensitivity,
                "supersedes_id": supersedes_id,
                "tags": tags,
            }
        )
    return parsed


async def extract_memories_llm(
    db: Session,
    user_message: str,
    assistant_message: str,
    conversation_id: str,
) -> List[Dict[str, Any]]:
    """Background LLM memory extractor using the cheapest model (gpt-5.4-nano) with structured JSON."""
    if not bool(get_cached_setting(db, "auto_extract_memory_candidates", True)):
        return []
    if is_trivial_turn(user_message):
        return []

    from backend.ai.openai_client import (
        BudgetExceededError,
        enforce_budget_limit,
        get_openai_api_key,
        openai_engine,
        record_openai_usage,
    )

    api_key = get_openai_api_key()
    if not api_key:
        return []
    try:
        enforce_budget_limit(db)
    except BudgetExceededError:
        return []

    # Provide concise existing approved memories so the extractor can spot contradictions (supersedes_id)
    existing_active = (
        db.query(MemoryRecord)
        .filter(MemoryRecord.approved == True, MemoryRecord.superseded_by.is_(None))
        .order_by(MemoryRecord.importance.desc(), MemoryRecord.updated_at.desc())
        .limit(25)
        .all()
    )
    existing_ctx = "\n".join(f"- id={m.id} [{m.category}]: {m.content[:140]}" for m in existing_active)
    today_info = resolve_time_expression(settings.timezone)

    prompt = (
        f"Current local date: {today_info['weekday']}, {today_info['date']} ({today_info['timezone']}).\n"
        "Extract durable personal facts, preferences, academic info, project details, or upcoming dates worth remembering "
        "from the user's message below. Return JSON: {\"candidates\": [{content, category, importance, expires_at, sensitivity, supersedes_id, tags}]}.\n"
        "- category: one of preferences, projects, academic, dates, tasks, technical, context, custom\n"
        "- importance: integer 1-5\n"
        "- expires_at: ISO-8601 UTC timestamp if date-bound (e.g. 'exam Thursday' -> day after Thursday), else null\n"
        "- sensitivity: 'sensitive' if credentials/passwords/secrets/financial/PII, else 'standard'\n"
        "- supersedes_id: existing memory id if this directly updates/contradicts an existing memory below, else null\n"
        "- tags: list of short lowercase tags (include 'core' ONLY for stable identity/school/standing preferences)\n"
        "- Return {\"candidates\": []} if nothing is worth saving long-term.\n\n"
        f"Existing memories:\n{existing_ctx or '(none)'}\n\n"
        f"User message:\n{user_message.strip()[:1200]}\n\n"
        f"Assistant reply:\n{(assistant_message or '').strip()[:600]}"
    )

    try:
        client = await openai_engine.get_client(api_key, timeout_seconds=20.0)
        resp = await client.chat.completions.create(
            model=EXTRACTION_MODEL,
            messages=[
                {"role": "system", "content": "You extract structured long-term memory candidates as valid JSON."},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=450,
        )
        usage = getattr(resp, "usage", None)
        if usage:
            record_openai_usage(
                db=db,
                model=EXTRACTION_MODEL,
                input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                cached_tokens=int(getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0),
                conversation_id=conversation_id,
                status="memory_extraction",
            )
        raw_content = resp.choices[0].message.content if resp.choices else ""
    except Exception as exc:
        logger.debug(f"Background LLM memory extraction skipped: {exc}")
        return []

    candidates = parse_extraction_payload(raw_content)
    if not candidates:
        return []

    auto_approve_enabled = bool(get_cached_setting(db, "memory_auto_approve_non_sensitive", False))
    created: List[Dict[str, Any]] = []

    for c in candidates:
        dup = (
            db.query(MemoryRecord)
            .filter(MemoryRecord.content == c["content"], MemoryRecord.superseded_by.is_(None))
            .first()
        )
        if dup:
            continue

        # Safety invariant: NEVER auto-approve sensitive memories
        is_sensitive = c["sensitivity"] == "sensitive" or bool(SENSITIVE_PATTERN.search(c["content"]))
        should_approve = auto_approve_enabled and not is_sensitive

        emb_blob, emb_model = await compute_embedding_async(db, c["content"])
        rec = MemoryRecord(
            content=c["content"],
            category=c["category"],
            source="llm_extractor",
            source_conversation_id=conversation_id,
            retention="permanent",
            approved=should_approve,
            sensitivity="sensitive" if is_sensitive else "standard",
            importance=c["importance"],
            expires_at=c["expires_at"],
            tags_json=json.dumps(c["tags"]),
            embedding_blob=emb_blob,
            embedding_model=emb_model,
        )
        ensure_local_embedding(rec)
        db.add(rec)
        db.commit()
        db.refresh(rec)

        if should_approve:
            if c["supersedes_id"]:
                apply_supersede(db, c["supersedes_id"], rec)
            sync_memory_fts(db, rec)
            sync_core_profile_from_memory(db, rec)
            db.commit()
        else:
            # Store supersedes_id in tags metadata if pending approval so it can be applied on approval
            if c["supersedes_id"]:
                tags_list = list(c["tags"])
                tags_list.append(f"supersedes:{c['supersedes_id']}")
                rec.tags_json = json.dumps(tags_list)
                db.commit()
            create_notification(
                category="memory_approval",
                title="Memory Inbox: New Suggestion",
                message=f"[{rec.category}] {rec.content[:140]}",
                severity="warning" if is_sensitive else "info",
                dedupe_key=f"mem_cand_{rec.id}",
                source_type="memory",
                source_id=rec.id,
                db=db,
            )

        created.append(
            {
                "id": rec.id,
                "content": rec.content,
                "category": rec.category,
                "approved": rec.approved,
                "sensitivity": rec.sensitivity,
                "expires_at": rec.expires_at.isoformat() if rec.expires_at else None,
                "supersedes_id": c["supersedes_id"],
            }
        )

    return created


def approve_memory_record(db: Session, record: MemoryRecord) -> MemoryRecord:
    """Approve a pending memory, applying any pending supersedes tag, syncing FTS5 and core_profile."""
    record.approved = True
    record.updated_at = utc_now()
    ensure_local_embedding(record)

    try:
        tags = json.loads(record.tags_json or "[]")
    except Exception:
        tags = []
    for t in tags:
        if isinstance(t, str) and t.startswith("supersedes:"):
            old_id = t.split(":", 1)[1].strip()
            apply_supersede(db, old_id, record)

    sync_memory_fts(db, record)
    sync_core_profile_from_memory(db, record)
    db.commit()
    db.refresh(record)
    return record


# ---------------------------------------------------------------------------
# Nightly Consolidation & Weekly Digest
# ---------------------------------------------------------------------------

def _token_set(txt: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]+", (txt or "").lower()) if len(t) >= 2 and t not in STOPWORDS}


def consolidate_memories(
    db: Session,
    force_weekly_digest: bool = False,
) -> Dict[str, Any]:
    """Nightly consolidation: expire stale items, merge near-duplicates, clean superseded FTS,
    and send a weekly 'What I learned this week' notification."""
    now = utc_now()
    expired_count = purge_expired_memories(db)

    active = (
        db.query(MemoryRecord)
        .filter(MemoryRecord.approved == True, MemoryRecord.superseded_by.is_(None))
        .order_by(MemoryRecord.importance.desc(), MemoryRecord.created_at.desc())
        .all()
    )

    merged_count = 0
    seen_winners: List[Tuple[MemoryRecord, set[str], Optional[np.ndarray]]] = []

    for rec in active:
        rec_tokens = _token_set(rec.content)
        rec_vec = unpack_embedding(rec.embedding_blob)
        if rec_vec is None:
            rec_vec = compute_local_embedding(rec.content)
        duplicate_of: Optional[MemoryRecord] = None

        for winner, w_tokens, w_vec in seen_winners:
            # Check token Jaccard similarity
            jaccard = 0.0
            if rec_tokens and w_tokens:
                union = rec_tokens | w_tokens
                if union:
                    jaccard = len(rec_tokens & w_tokens) / len(union)
            cos_sim = 0.0
            if w_vec is not None and rec_vec is not None and w_vec.shape == rec_vec.shape:
                cos_sim = float(np.dot(w_vec, rec_vec))

            if jaccard >= 0.80 or cos_sim >= 0.92:
                duplicate_of = winner
                break

        if duplicate_of is not None:
            rec.superseded_by = duplicate_of.id
            rec.updated_at = now
            remove_memory_fts(db, rec.id)
            merged_count += 1
        else:
            seen_winners.append((rec, rec_tokens, rec_vec))

    # Ensure any already-superseded records are absent from FTS5
    superseded_rows = db.query(MemoryRecord).filter(MemoryRecord.superseded_by.isnot(None)).all()
    for sr in superseded_rows:
        remove_memory_fts(db, sr.id)

    db.commit()

    # Weekly digest notification (Sundays in local timezone, or when forced)
    digest_sent = False
    local_now = datetime.now(ZoneInfo(settings.timezone))
    if force_weekly_digest or local_now.weekday() == 6:
        week_ago = now - timedelta(days=7)
        recent_learned = (
            db.query(MemoryRecord)
            .filter(
                MemoryRecord.approved == True,
                MemoryRecord.superseded_by.is_(None),
                MemoryRecord.created_at >= week_ago,
            )
            .order_by(MemoryRecord.importance.desc(), MemoryRecord.created_at.desc())
            .limit(8)
            .all()
        )
        if recent_learned:
            iso_year, iso_week, _ = local_now.isocalendar()
            bullet_summary = "; ".join(f"[{m.category}] {m.content[:70]}" for m in recent_learned[:5])
            create_notification(
                category="memory_approval",
                title="What I Learned This Week",
                message=f"Saved {len(recent_learned)} memories this week: {bullet_summary}",
                severity="info",
                dedupe_key=f"weekly_memory_digest_{iso_year}_w{iso_week}",
                source_type="memory",
                db=db,
            )
            digest_sent = True

    return {
        "expired_removed": expired_count,
        "duplicates_merged": merged_count,
        "active_count": len(seen_winners),
        "weekly_digest_sent": digest_sent,
    }
