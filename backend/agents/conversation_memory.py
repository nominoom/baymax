"""Durable conversational context: per-tool compactors, tool activity memos, attachment refs,
rolling conversation summaries, and FTS5 summary search."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.core.config import logger
from backend.db.database import Conversation, Message, utc_now

SUMMARY_MODEL = "gpt-5.4-nano"
SUMMARY_TRIGGER_TURNS = 12       # Trigger rolling summary once > 12 turns (24 messages)
SUMMARY_KEEP_RECENT_TURNS = 10   # Keep last ~10 turns (20 messages) in full
SUMMARY_TRIGGER_TOKENS = 6000    # Or once unsummarized history exceeds ~6k tokens

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_LOG_PRIORITY_RE = re.compile(r"\b(ERROR|WARN|FATAL|EXCEPTION|OVERLOAD|JOINED|LEFT|DIED|CRASH|TPS)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 1. Per-Tool Result Compactors (Always Valid JSON + Truncation Hints)
# ---------------------------------------------------------------------------

def _trim_str(val: Any, limit: int) -> Tuple[str, bool]:
    s = str(val if val is not None else "")
    if len(s) <= limit:
        return s, False
    return s[: max(1, limit - 3)] + "...", True


def _compact_calendar(tool_id: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, str]:
    truncated = False
    if tool_id == "calendar.list_events":
        events = payload.get("events") or []
        max_items = 20
        if len(events) > max_items:
            truncated = True
        compact_events = []
        for ev in events[:max_items]:
            if not isinstance(ev, dict):
                continue
            compact_events.append(
                {
                    "id": ev.get("id"),
                    "title": ev.get("summary") or ev.get("title") or "(No Title)",
                    "start": ev.get("start"),
                    "end": ev.get("end"),
                    "location": ev.get("location") or "",
                    "status": ev.get("status") or "",
                }
            )
        out = {
            "count": payload.get("count", len(events)),
            "shown": len(compact_events),
            "events": compact_events,
        }
        return out, truncated, "Narrow days_ahead, add a query filter, or increase max_results to see more events."

    if tool_id == "calendar.list_calendars":
        cals = payload.get("calendars") or []
        compact_cals = [
            {"id": c.get("id"), "summary": c.get("summary"), "primary": bool(c.get("primary"))}
            for c in cals[:20]
            if isinstance(c, dict)
        ]
        return {"count": len(cals), "calendars": compact_cals}, len(cals) > 20, "Specify calendar_id directly."

    return payload, False, "Narrow days_ahead to inspect specific time windows."


def _compact_gmail(tool_id: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, str]:
    truncated = False
    if tool_id == "gmail.search_messages":
        msgs = payload.get("messages") or []
        max_items = 15
        if len(msgs) > max_items:
            truncated = True
        compact = []
        for m in msgs[:max_items]:
            if not isinstance(m, dict):
                continue
            snippet, snip_t = _trim_str(m.get("snippet") or "", 220)
            truncated = truncated or snip_t
            compact.append(
                {
                    "id": m.get("id"),
                    "thread_id": m.get("thread_id") or m.get("threadId"),
                    "from": m.get("from") or m.get("sender") or "",
                    "subject": m.get("subject") or "(No Subject)",
                    "date": m.get("date") or "",
                    "snippet": snippet,
                }
            )
        return (
            {"count": payload.get("count", len(msgs)), "shown": len(compact), "messages": compact},
            truncated,
            "Call gmail.get_message(message_id=...) for full body or refine the Gmail search query.",
        )

    if tool_id == "gmail.get_message":
        raw_body = payload.get("body_untrusted") or payload.get("body") or payload.get("snippet") or ""
        body, body_t = _trim_str(raw_body, 3500)
        return (
            {
                "id": payload.get("id"),
                "thread_id": payload.get("thread_id") or payload.get("threadId"),
                "from": payload.get("from") or payload.get("sender") or "",
                "subject": payload.get("subject") or "",
                "date": payload.get("date") or "",
                "snippet": str(payload.get("snippet") or "")[:240],
                "body": body,
            },
            body_t,
            "Call gmail.get_thread(thread_id=...) or search for specific terms to inspect more of this message.",
        )

    if tool_id == "gmail.get_thread":
        msgs = payload.get("messages") or []
        max_items = 8
        if len(msgs) > max_items:
            truncated = True
        compact = []
        for m in msgs[-max_items:]:
            if not isinstance(m, dict):
                continue
            body, body_t = _trim_str(m.get("body_untrusted") or m.get("body") or m.get("snippet") or "", 900)
            truncated = truncated or body_t
            compact.append(
                {
                    "id": m.get("id"),
                    "from": m.get("from") or "",
                    "subject": m.get("subject") or "",
                    "date": m.get("date") or "",
                    "snippet": body,
                }
            )
        return (
            {"thread_id": payload.get("thread_id"), "total_messages": len(msgs), "messages": compact},
            truncated,
            "Call gmail.get_message(message_id=...) on a specific message_id for full text.",
        )

    return payload, False, "Refine your Gmail query or request a specific message_id."


def _compact_canvas(tool_id: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, str]:
    truncated = False
    if tool_id == "canvas.list_assignments":
        items = payload.get("assignments") or []
        max_items = 25
        if len(items) > max_items:
            truncated = True
        compact = [
            {
                "id": a.get("id"),
                "course": a.get("course_name") or a.get("course_id") or "",
                "name": a.get("name") or a.get("title") or "",
                "due_at": a.get("due_at") or a.get("due_at_utc"),
                "status": a.get("workflow_state") or a.get("submission_state") or "",
            }
            for a in items[:max_items]
            if isinstance(a, dict)
        ]
        return (
            {"count": payload.get("count", len(items)), "shown": len(compact), "assignments": compact},
            truncated,
            "Filter canvas.list_assignments by course_id or bucket ('upcoming', 'overdue', 'unsubmitted').",
        )

    if tool_id == "canvas.list_courses":
        items = payload.get("courses") or []
        compact = [
            {
                "id": c.get("id"),
                "name": c.get("name") or c.get("course_code") or "",
                "grade": c.get("current_score") or c.get("current_grade"),
            }
            for c in items[:25]
            if isinstance(c, dict)
        ]
        return (
            {"count": len(items), "courses": compact},
            len(items) > 25,
            "Pass a specific course_id to canvas.list_assignments.",
        )

    if tool_id == "canvas.list_announcements":
        items = payload.get("announcements") or []
        max_items = 15
        if len(items) > max_items:
            truncated = True
        compact = []
        for a in items[:max_items]:
            if not isinstance(a, dict):
                continue
            msg, mt = _trim_str(a.get("message") or a.get("body") or "", 260)
            truncated = truncated or mt
            compact.append(
                {
                    "id": a.get("id"),
                    "course": a.get("course_name") or a.get("context_code") or "",
                    "title": a.get("title") or "",
                    "posted_at": a.get("posted_at"),
                    "preview": msg,
                }
            )
        return (
            {"count": len(items), "announcements": compact},
            truncated,
            "Reduce days_back on canvas.list_announcements to focus on recent posts.",
        )

    if tool_id == "canvas.academic_overview":
        raw_a = payload.get("upcoming_assignments") or payload.get("assignments") or []
        if isinstance(raw_a, dict):
            raw_a = list(raw_a.values())
        max_items = 15
        truncated = len(raw_a) > max_items
        compact_a = [
            {
                "id": a.get("id"),
                "course": a.get("course_name") or "",
                "name": a.get("name") or "",
                "due_at": a.get("due_at") or a.get("due_at_utc"),
                "status": a.get("workflow_state") or "",
            }
            for a in raw_a[:max_items]
            if isinstance(a, dict)
        ]
        courses = payload.get("courses") or []
        if isinstance(courses, dict):
            courses = list(courses.values())
        return (
            {
                "courses_count": len(courses),
                "upcoming_assignments": compact_a,
                "overdue_count": len(payload.get("overdue_assignments") or []),
            },
            truncated,
            "Call canvas.list_assignments(course_id=..., bucket='upcoming'|'overdue') for full details.",
        )

    return payload, False, "Use course_id or bucket filters to narrow Canvas results."


def _compact_logs(tool_id: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, str]:
    truncated = False
    raw_logs = payload.get("logs") or payload.get("recent_logs") or []
    max_lines = 40
    if isinstance(raw_logs, list) and len(raw_logs) > max_lines:
        truncated = True
        # Keep priority error/warn lines plus the last 25 tail lines
        tail = raw_logs[-25:]
        tail_set = set(range(len(raw_logs) - 25, len(raw_logs)))
        priority = [
            raw_logs[i]
            for i in range(len(raw_logs) - 25)
            if _LOG_PRIORITY_RE.search(str(raw_logs[i]))
        ][-15:]
        selected_logs = priority + tail
    else:
        selected_logs = raw_logs

    out = dict(payload)
    if "logs" in out:
        out["logs"] = selected_logs
        out["total_log_lines"] = len(raw_logs) if isinstance(raw_logs, list) else 0
    elif "recent_logs" in out:
        out["recent_logs"] = selected_logs
    return (
        out,
        truncated,
        "Call minecraft.read_logs(max_lines=...) or files.read on latest.log with start_line/max_lines for more log lines.",
    )


def _generic_shrink(obj: Any, max_str: int = 1200, max_list: int = 25, depth: int = 0) -> Tuple[Any, bool]:
    if depth > 6:
        return "...", True
    if isinstance(obj, str):
        return _trim_str(obj, max_str)
    if isinstance(obj, list):
        truncated = len(obj) > max_list
        items = []
        for item in obj[:max_list]:
            val, t = _generic_shrink(item, max_str=max_str, max_list=max_list, depth=depth + 1)
            truncated = truncated or t
            items.append(val)
        return items, truncated
    if isinstance(obj, dict):
        truncated = False
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            val, t = _generic_shrink(v, max_str=max_str, max_list=max_list, depth=depth + 1)
            truncated = truncated or t
            out[str(k)] = val
        return out, truncated
    return obj, False


def compact_tool_result(tool_id: str, payload: Any, max_chars: int = 8000) -> str:
    """Compact any tool result into guaranteed valid JSON with `truncated: true` + hint when trimmed."""
    hint = "Narrow your query parameters or pass a specific ID / line range to retrieve more detail."
    truncated = False
    compact_obj: Any = payload

    if isinstance(payload, dict):
        if tool_id.startswith("calendar."):
            compact_obj, truncated, hint = _compact_calendar(tool_id, payload)
        elif tool_id.startswith("gmail."):
            compact_obj, truncated, hint = _compact_gmail(tool_id, payload)
        elif tool_id.startswith("canvas."):
            compact_obj, truncated, hint = _compact_canvas(tool_id, payload)
        elif tool_id in ("minecraft.read_logs", "minecraft.diagnose"):
            compact_obj, truncated, hint = _compact_logs(tool_id, payload)
        elif tool_id in ("files.read", "files.search_contents"):
            hint = "Call files.read with a targeted start_line and max_lines, or refine your search query."

    # Check serialized size; progressively shrink if still over max_chars (never slice raw JSON!)
    serialized = json.dumps(compact_obj, default=str)
    if len(serialized) > max_chars:
        for str_lim, list_lim in ((1500, 20), (600, 12), (240, 6), (120, 4)):
            shrunk, did_t = _generic_shrink(compact_obj, max_str=str_lim, max_list=list_lim)
            truncated = truncated or did_t or True
            if isinstance(shrunk, dict):
                shrunk["truncated"] = True
                shrunk["truncation_hint"] = hint
            else:
                shrunk = {"data": shrunk, "truncated": True, "truncation_hint": hint}
            serialized = json.dumps(shrunk, default=str)
            if len(serialized) <= max_chars:
                return serialized
        # Hard fallback: guaranteed valid JSON under max_chars
        preview, _ = _trim_str(serialized, max(200, max_chars - 240))
        return json.dumps(
            {
                "truncated": True,
                "truncation_hint": hint,
                "preview": preview,
            }
        )

    if truncated:
        if isinstance(compact_obj, dict):
            compact_obj = dict(compact_obj)
            compact_obj["truncated"] = True
            compact_obj["truncation_hint"] = hint
        else:
            compact_obj = {"data": compact_obj, "truncated": True, "truncation_hint": hint}
        return json.dumps(compact_obj, default=str)

    return serialized


# ---------------------------------------------------------------------------
# 2. Tool Activity Persistence & Entity ID Extraction
# ---------------------------------------------------------------------------

def extract_entity_ids(tool_id: str, params: Dict[str, Any], result: Any) -> Dict[str, List[str]]:
    """Extract key entity IDs (event_id, message_id, thread_id, file_id, etc.) for follow-up resolution."""
    found: Dict[str, List[str]] = {}

    def _add(kind: str, val: Any) -> None:
        if val is None:
            return
        s = str(val).strip()
        if not s:
            return
        bucket = found.setdefault(kind, [])
        if s not in bucket and len(bucket) < 10:
            bucket.append(s)

    if isinstance(params, dict):
        for p_key, kind in (
            ("event_id", "event_id"),
            ("message_id", "message_id"),
            ("thread_id", "thread_id"),
            ("file_id", "file_id"),
            ("course_id", "course_id"),
            ("path", "path"),
            ("pid", "pid"),
        ):
            if p_key in params:
                _add(kind, params.get(p_key))

    if isinstance(result, dict):
        for r_key, kind in (
            ("event_id", "event_id"),
            ("message_id", "message_id"),
            ("thread_id", "thread_id"),
            ("draft_id", "draft_id"),
            ("file_id", "file_id"),
            ("path", "path"),
            ("pid", "pid"),
        ):
            if r_key in result:
                _add(kind, result.get(r_key))

        if tool_id.startswith("calendar."):
            if "id" in result:
                _add("event_id", result.get("id"))
            for ev in (result.get("events") or [])[:10]:
                if isinstance(ev, dict):
                    _add("event_id", ev.get("id"))
        elif tool_id.startswith("gmail."):
            if "id" in result:
                _add("message_id", result.get("id"))
            for m in (result.get("messages") or [])[:10]:
                if isinstance(m, dict):
                    _add("message_id", m.get("id"))
                    _add("thread_id", m.get("thread_id") or m.get("threadId"))
        elif tool_id.startswith("drive."):
            if "id" in result:
                _add("file_id", result.get("id"))
            for f in (result.get("files") or [])[:10]:
                if isinstance(f, dict):
                    _add("file_id", f.get("id"))
        elif tool_id.startswith("canvas."):
            for c in (result.get("courses") or [])[:10]:
                if isinstance(c, dict):
                    _add("course_id", c.get("id"))
            for a in (result.get("assignments") or [])[:10]:
                if isinstance(a, dict):
                    _add("assignment_id", a.get("id"))

    return found


def build_tool_memo_entry(
    tool_id: str,
    params: Dict[str, Any],
    result: Any,
    status: str = "executed",
) -> Dict[str, Any]:
    """Build a compact persisted tool-activity record for a single tool invocation."""
    compact_args, _ = _generic_shrink(params or {}, max_str=140, max_list=5)
    entity_ids = extract_entity_ids(tool_id, params or {}, result)

    summary = status
    if isinstance(result, dict):
        if "events" in result and isinstance(result["events"], list):
            titles = [str(e.get("summary") or e.get("title") or "")[:40] for e in result["events"][:4] if isinstance(e, dict)]
            summary = f"{len(result['events'])} events: {', '.join(t for t in titles if t)}"
        elif "messages" in result and isinstance(result["messages"], list):
            subjs = [str(m.get("subject") or "")[:40] for m in result["messages"][:4] if isinstance(m, dict)]
            summary = f"{len(result['messages'])} messages: {', '.join(s for s in subjs if s)}"
        elif "files" in result and isinstance(result["files"], list):
            names = [str(f.get("name") or f.get("path") or "")[:40] for f in result["files"][:4] if isinstance(f, dict)]
            summary = f"{len(result['files'])} files: {', '.join(n for n in names if n)}"
        elif "assignments" in result and isinstance(result["assignments"], list):
            names = [str(a.get("name") or "")[:40] for a in result["assignments"][:4] if isinstance(a, dict)]
            summary = f"{len(result['assignments'])} assignments: {', '.join(n for n in names if n)}"
        elif "resolved_date" in result:
            summary = f"resolved {result.get('expression') or 'now'} -> {result.get('resolved_date')} ({result.get('resolved_weekday')})"
        elif "subject" in result:
            summary = f"email '{str(result.get('subject'))[:60]}' from {str(result.get('from') or '')[:40]}"
        elif "saved" in result:
            summary = f"saved {result.get('path') or result.get('filename') or ''}".strip()
        else:
            summary, _ = _trim_str(json.dumps(result, default=str), 160)

    return {
        "tool_id": tool_id,
        "status": status,
        "arguments": compact_args,
        "summary": summary[:220],
        "entity_ids": entity_ids,
    }


def format_tool_memo_block(tool_activity: List[Dict[str, Any]]) -> str:
    """Format persisted tool memos into a compact inline note for assistant history reconstruction."""
    if not tool_activity:
        return ""
    lines = ["[Tool activity from this turn:]"]
    for item in tool_activity[:8]:
        if not isinstance(item, dict):
            continue
        tid = item.get("tool_id", "tool")
        args_str = json.dumps(item.get("arguments") or {}, default=str)[:120]
        summ = str(item.get("summary") or item.get("status") or "")[:180]
        ent = item.get("entity_ids") or {}
        ent_parts = []
        if isinstance(ent, dict):
            for k, vals in ent.items():
                if vals:
                    ent_parts.append(f"{k}=[{', '.join(str(v) for v in vals[:6])}]")
        ent_suffix = f" | ids: {'; '.join(ent_parts)}" if ent_parts else ""
        lines.append(f"- {tid}({args_str}) -> {summ}{ent_suffix}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 3. Attachment Compaction & On-Demand Passage Lookup
# ---------------------------------------------------------------------------

def summarize_attachment_reference(
    name: str,
    content: str,
    size_bytes: int,
    conversation_id: str,
) -> str:
    """Create a one-line attachment reference (name, size, 3-sentence summary) for earlier turns."""
    clean_text = re.sub(r"\s+", " ", (content or "").strip())
    if clean_text:
        sentences = _SENTENCE_SPLIT_RE.split(clean_text)
        three_sent = " ".join(s.strip() for s in sentences[:3] if s.strip())
        if len(three_sent) > 360:
            three_sent = three_sent[:357] + "..."
    else:
        three_sent = "(empty file)"
    sz = size_bytes or len((content or "").encode("utf-8"))
    return (
        f"[Attachment ref: {name} ({sz} bytes) — Summary: {three_sent} "
        f"(Use conversations.read_attachment with conversation_id='{conversation_id}', filename='{name}' for exact passages)]"
    )


def read_conversation_attachment_passage(
    db: Session,
    conversation_id: str,
    filename: str,
    query: Optional[str] = None,
    start_line: int = 1,
    max_lines: int = 80,
) -> Dict[str, Any]:
    """Pull exact passages from an attachment previously uploaded in a conversation."""
    msgs = (
        db.query(Message)
        .filter(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .all()
    )
    target_att: Optional[Dict[str, Any]] = None
    fname_lower = filename.strip().lower()
    for m in msgs:
        for att in m.attachments:
            if str(att.get("name") or "").strip().lower() == fname_lower:
                target_att = att
                break
        if target_att:
            break

    if not target_att:
        raise FileNotFoundError(f"Attachment '{filename}' not found in conversation '{conversation_id}'.")

    full_text = str(target_att.get("content") or "")
    lines = full_text.splitlines()
    total_lines = len(lines)

    if query and query.strip():
        q_low = query.strip().lower()
        matches = []
        for idx, line in enumerate(lines, start=1):
            if q_low in line.lower():
                ctx_start = max(1, idx - 2)
                ctx_end = min(total_lines, idx + 2)
                matches.append(
                    {
                        "line": idx,
                        "excerpt": "\n".join(lines[ctx_start - 1 : ctx_end]),
                    }
                )
                if len(matches) >= 12:
                    break
        return {
            "conversation_id": conversation_id,
            "filename": target_att.get("name"),
            "size_bytes": target_att.get("size_bytes", len(full_text.encode("utf-8"))),
            "total_lines": total_lines,
            "query": query,
            "matches": matches,
        }

    s_idx = max(0, start_line - 1)
    e_idx = min(total_lines, s_idx + max(1, min(300, max_lines)))
    excerpt = "\n".join(lines[s_idx:e_idx])
    truncated = e_idx < total_lines
    res: Dict[str, Any] = {
        "conversation_id": conversation_id,
        "filename": target_att.get("name"),
        "size_bytes": target_att.get("size_bytes", len(full_text.encode("utf-8"))),
        "total_lines": total_lines,
        "start_line": s_idx + 1,
        "end_line": e_idx,
        "content": excerpt,
    }
    if truncated:
        res["truncated"] = True
        res["truncation_hint"] = f"Pass start_line={e_idx + 1} or a query string to read more of '{filename}'."
    return res


# ---------------------------------------------------------------------------
# 4. FTS5 Indexing & Search for Conversation Summaries
# ---------------------------------------------------------------------------

def sync_conversation_fts(db: Session, conv: Conversation) -> None:
    """Upsert a conversation's title and summary into the conversations_fts FTS5 index."""
    try:
        db.execute(
            text("DELETE FROM conversations_fts WHERE conversation_id = :cid"),
            {"cid": conv.id},
        )
        summary_txt = (conv.summary or "").strip()
        if summary_txt:
            db.execute(
                text(
                    "INSERT INTO conversations_fts(conversation_id, title, summary) "
                    "VALUES (:cid, :title, :summary)"
                ),
                {"cid": conv.id, "title": conv.title or "", "summary": summary_txt},
            )
    except Exception as exc:
        logger.debug(f"sync_conversation_fts skipped: {exc}")


def remove_conversation_fts(db: Session, conversation_id: str) -> None:
    try:
        db.execute(
            text("DELETE FROM conversations_fts WHERE conversation_id = :cid"),
            {"cid": conversation_id},
        )
    except Exception:
        pass


def search_conversation_summaries(
    db: Session,
    query: str,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """Search FTS5-indexed conversation summaries (with safe LIKE fallback)."""
    tokens = [t for t in _FTS_TOKEN_RE.findall(query or "") if len(t) >= 2]
    max_res = max(1, min(20, limit))
    matched_ids: List[str] = []

    if tokens:
        fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:8])
        try:
            rows = db.execute(
                text(
                    "SELECT conversation_id FROM conversations_fts "
                    "WHERE conversations_fts MATCH :expr ORDER BY bm25(conversations_fts) LIMIT :lim"
                ),
                {"expr": fts_expr, "lim": max_res},
            ).fetchall()
            matched_ids = [str(r[0]) for r in rows]
        except Exception as exc:
            logger.debug(f"FTS5 conversation search fallback: {exc}")

    if matched_ids:
        convs = db.query(Conversation).filter(Conversation.id.in_(matched_ids)).all()
        by_id = {c.id: c for c in convs}
        ordered = [by_id[cid] for cid in matched_ids if cid in by_id]
    else:
        term = f"%{(query or '').strip()}%"
        q = db.query(Conversation).filter(Conversation.summary.isnot(None), Conversation.summary != "")
        if query and query.strip():
            q = q.filter((Conversation.summary.ilike(term)) | (Conversation.title.ilike(term)))
        ordered = q.order_by(Conversation.updated_at.desc()).limit(max_res).all()

    return [
        {
            "conversation_id": c.id,
            "title": c.title,
            "summary": (c.summary or "")[:1200],
            "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        }
        for c in ordered
    ]


# ---------------------------------------------------------------------------
# 5. Rolling Conversation Summarization & Durable History Reconstruction
# ---------------------------------------------------------------------------

def _estimate_messages_tokens(messages: List[Message]) -> int:
    total_chars = 0
    for m in messages:
        total_chars += len(m.content or "")
        total_chars += len(m.tool_activity_json or "")
        total_chars += min(8000, len(m.attachments_json or ""))
    return total_chars // 4


def _deterministic_extractive_summary(
    existing_summary: str,
    chunk_messages: List[Message],
) -> str:
    """Fast, zero-cost offline fallback summary when OpenAI is unavailable or budget-capped."""
    lines: List[str] = []
    if existing_summary and existing_summary.strip():
        lines.append(existing_summary.strip())

    facts: List[str] = []
    for m in chunk_messages:
        role_lbl = "User" if m.role == "user" else "Baymax"
        snippet = re.sub(r"\s+", " ", (m.content or "").strip())[:180]
        if snippet:
            facts.append(f"- {role_lbl}: {snippet}")
        if m.tool_activity:
            for ta in m.tool_activity[:3]:
                if isinstance(ta, dict):
                    facts.append(f"- Tool {ta.get('tool_id')}: {str(ta.get('summary') or '')[:120]}")
    if facts:
        lines.append("Recent archived points:\n" + "\n".join(facts[-16:]))
    combined = "\n\n".join(lines).strip()
    return combined[-2400:] if len(combined) > 2400 else combined


async def _summarize_with_cheapest_model(
    db: Session,
    existing_summary: str,
    chunk_messages: List[Message],
    conversation_id: str,
) -> str:
    """Incrementally summarize older conversation turns using the cheapest OpenAI model (gpt-5.4-nano)."""
    from backend.ai.openai_client import (
        BudgetExceededError,
        enforce_budget_limit,
        get_openai_api_key,
        openai_engine,
        record_openai_usage,
    )

    api_key = get_openai_api_key()
    if not api_key:
        return _deterministic_extractive_summary(existing_summary, chunk_messages)

    try:
        enforce_budget_limit(db)
    except BudgetExceededError:
        return _deterministic_extractive_summary(existing_summary, chunk_messages)

    transcript_lines: List[str] = []
    for m in chunk_messages:
        role_lbl = "User" if m.role == "user" else "Baymax"
        text_body = (m.content or "").strip()[:800]
        if m.tool_activity:
            text_body = f"{text_body}\n{format_tool_memo_block(m.tool_activity)}".strip()
        if text_body:
            transcript_lines.append(f"{role_lbl}: {text_body}")

    prompt = (
        "Update the rolling conversation summary concisely. Preserve:\n"
        "1) Key facts & user preferences\n"
        "2) Decisions made\n"
        "3) Open tasks or pending follow-ups\n"
        "4) Concrete entity IDs/names (files, events, emails, courses, servers)\n"
        "Keep it under 220 words in clean bullet points.\n\n"
    )
    if existing_summary and existing_summary.strip():
        prompt += f"Existing summary:\n{existing_summary.strip()}\n\n"
    prompt += "New turns to fold into the summary:\n" + "\n".join(transcript_lines)

    try:
        client = await openai_engine.get_client(api_key, timeout_seconds=20.0)
        resp = await client.chat.completions.create(
            model=SUMMARY_MODEL,
            messages=[
                {"role": "system", "content": "You compress conversation history into factual, structured rolling summaries."},
                {"role": "user", "content": prompt},
            ],
            max_completion_tokens=400,
        )
        usage = getattr(resp, "usage", None)
        if usage:
            in_t = int(getattr(usage, "prompt_tokens", 0) or 0)
            out_t = int(getattr(usage, "completion_tokens", 0) or 0)
            details = getattr(usage, "prompt_tokens_details", None)
            cached_t = int(getattr(details, "cached_tokens", 0) or 0) if details else 0
            record_openai_usage(
                db=db,
                model=SUMMARY_MODEL,
                input_tokens=in_t,
                output_tokens=out_t,
                cached_tokens=cached_t,
                conversation_id=conversation_id,
                status="summary",
            )
        choices = getattr(resp, "choices", None) or []
        content = getattr(choices[0].message, "content", None) if choices else None
        if content and content.strip():
            return content.strip()
    except Exception as exc:
        logger.debug(f"Rolling summary model call fell back to extractive summary: {exc}")

    return _deterministic_extractive_summary(existing_summary, chunk_messages)


async def maybe_update_conversation_summary(
    db: Session,
    conv: Conversation,
    force: bool = False,
    trigger_turns: int = SUMMARY_TRIGGER_TURNS,
    keep_recent_turns: int = SUMMARY_KEEP_RECENT_TURNS,
    trigger_tokens: int = SUMMARY_TRIGGER_TOKENS,
) -> bool:
    """Incrementally summarize older turns into conv.summary when history exceeds turn or token thresholds.

    Returns True if the summary was updated.
    """
    valid_msgs = [m for m in conv.messages if m.status != "error" and m.role in ("user", "assistant")]
    if not valid_msgs:
        return False

    # Find messages not yet folded into conv.summary
    start_idx = 0
    if conv.summary_through_message_id:
        for i, m in enumerate(valid_msgs):
            if m.id == conv.summary_through_message_id:
                start_idx = i + 1
                break

    unsummarized = valid_msgs[start_idx:]
    keep_msg_count = 0 if force else max(2, keep_recent_turns * 2)

    if not force:
        unsummarized_turns = len(unsummarized) / 2.0
        est_tokens = _estimate_messages_tokens(unsummarized)
        if unsummarized_turns <= trigger_turns and est_tokens <= trigger_tokens:
            return False
        if len(unsummarized) <= keep_msg_count:
            return False

    cutoff = len(unsummarized) - keep_msg_count
    to_summarize = unsummarized[:cutoff]
    if not to_summarize:
        return False

    new_summary = await _summarize_with_cheapest_model(
        db=db,
        existing_summary=conv.summary or "",
        chunk_messages=to_summarize,
        conversation_id=conv.id,
    )
    conv.summary = new_summary
    conv.summary_through_message_id = to_summarize[-1].id
    conv.summary_updated_at = utc_now()
    sync_conversation_fts(db, conv)
    db.commit()
    return True


def build_conversation_history_messages(
    conv: Conversation,
    keep_recent_turns: int = SUMMARY_KEEP_RECENT_TURNS,
) -> Tuple[List[Dict[str, Any]], str]:
    """Rebuild model-ready dialog messages and optional rolling summary block.

    - Returns `(history_messages, summary_context_block)`
    - Keeps inline attachment content ONLY on the latest user message; replaces older attachments
      with a one-line reference (name, size, 3-sentence summary).
    - Appends compact tool memos to assistant messages that executed tools.
    """
    valid_msgs = [m for m in conv.messages if m.status != "error" and m.role in ("user", "assistant")]

    # Exclude messages already folded into conv.summary
    if conv.summary and conv.summary_through_message_id:
        start_idx = 0
        for i, m in enumerate(valid_msgs):
            if m.id == conv.summary_through_message_id:
                start_idx = i + 1
                break
        recent_msgs = valid_msgs[start_idx:]
    else:
        recent_msgs = valid_msgs[-(keep_recent_turns * 2) :]

    # Identify the latest user message so only its attachments remain inline
    latest_user_msg_id: Optional[str] = None
    for m in reversed(recent_msgs):
        if m.role == "user":
            latest_user_msg_id = m.id
            break

    history: List[Dict[str, Any]] = []
    for m in recent_msgs:
        msg_text = m.content or ""
        if m.attachments:
            if m.id == latest_user_msg_id:
                att_blocks = [
                    f"\n\n--- Attached File: {att.get('name')} ---\n{att.get('content', '')[:8000]}"
                    for att in m.attachments
                ]
                msg_text += "".join(att_blocks)
            else:
                att_refs = [
                    "\n"
                    + summarize_attachment_reference(
                        name=str(att.get("name") or "file"),
                        content=str(att.get("content") or ""),
                        size_bytes=int(att.get("size_bytes") or 0),
                        conversation_id=conv.id,
                    )
                    for att in m.attachments
                ]
                msg_text += "".join(att_refs)

        if m.role == "assistant" and m.tool_activity:
            memo_block = format_tool_memo_block(m.tool_activity)
            if memo_block:
                msg_text = f"{msg_text}\n\n{memo_block}".strip()

        if msg_text.strip():
            history.append({"role": m.role, "content": msg_text})

    summary_block = ""
    if conv.summary and conv.summary.strip():
        summary_block = f"[CONVERSATION SUMMARY (EARLIER TURNS)]\n{conv.summary.strip()}"

    return history, summary_block
