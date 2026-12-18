"""Universal AI Tool Execution Framework & Centralized Permission Manager for Baymax."""
import asyncio
import hashlib
import inspect
import json
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import event
from sqlalchemy.orm import Session

from backend.agents.context import resolve_time_expression
from backend.agents.conversation_memory import (
    read_conversation_attachment_passage,
    search_conversation_summaries,
)
from backend.core.config import DATA_DIR, logger, settings
from backend.core.settings_cache import get_cached_setting
from backend.computer import browser as browser_ctrl
from backend.computer import desktop as desktop_ctrl
from backend.computer import minecraft_diagnostics as mc_diag
from backend.computer import shell_and_files as win_ctrl
from backend.computer import utilities as util_ctrl
from backend.db.database import AppSetting, IntegrationConfig, MemoryRecord, ScheduledTask, ToolActionApproval, utc_now
from backend.memory.manager import (
    SENSITIVE_PATTERN,
    _infer_category,
    compute_embedding_async,
    ensure_local_embedding,
    infer_expiry_from_text,
    normalize_category,
    remove_memory_fts,
    retrieve_relevant_memories,
    sync_core_profile_from_memory,
    sync_memory_fts,
)
from backend.integrations.adapters import canvas as canvas_adapter
from backend.integrations.adapters import gmail as gmail_adapter
from backend.integrations.adapters import google_calendar as calendar_adapter
from backend.integrations.adapters import google_drive as drive_adapter
from backend.security.credentials import redact_secrets
from backend.services.minecraft_monitor import (
    collect_minecraft_telemetry,
    control_minecraft_server,
    run_minecraft_command,
)
from backend.services.notifications import create_notification
from backend.services.system_monitor import get_system_metrics, log_activity

NOTES_DIR = DATA_DIR / "notes"
NOTES_DIR.mkdir(parents=True, exist_ok=True)

COMPUTER_ACTIONS = {
    "screenshot",
    "zoom",
    "left_click",
    "right_click",
    "double_click",
    "triple_click",
    "middle_click",
    "mouse_move",
    "left_click_drag",
    "scroll",
    "type",
    "key",
    "hold_key",
    "wait",
}

# Live active tool tracker & Emergency Stop state
ACTIVE_TOOL_EXECUTIONS: Dict[str, Dict[str, Any]] = {}
EMERGENCY_STOP_STATE: Dict[str, Any] = {"active": False, "triggered_at": None, "reason": ""}


# ---------------------------------------------------------------------------
# Strongly Validated Pydantic Tool Parameter Schemas
# ---------------------------------------------------------------------------

class NotesSearchInput(BaseModel):
    query: str = Field(default="", description="Optional search keyword")


class NotesWriteInput(BaseModel):
    filename: str = Field(..., min_length=1, max_length=120, description="Note filename (.md)")
    content: str = Field(..., description="Markdown content")


class NotesDeleteInput(BaseModel):
    filename: str = Field(..., min_length=1, max_length=120, description="Note filename (.md)")


class CanvasCoursesInput(BaseModel):
    include_grades: bool = Field(default=True, description="Include current course scores/letter grades (default true).")


class CanvasAssignmentsInput(BaseModel):
    course_id: Optional[int] = Field(default=None, description="Optional Canvas numeric course ID (omit for all active courses).")
    bucket: Optional[str] = Field(default=None, description="Filter bucket: upcoming | overdue | unsubmitted | past | future.")


class CanvasAnnouncementsInput(BaseModel):
    days_back: int = Field(default=14, ge=1, le=90, description="Lookback window in days (1-90, default 14).")


class EmptyInput(BaseModel):
    pass


class SystemGetTimeInput(BaseModel):
    timezone: Optional[str] = Field(
        default=None,
        description="Optional IANA timezone (defaults to Baymax's configured timezone, e.g. America/Detroit).",
    )
    expression: Optional[str] = Field(
        default=None,
        description="Optional relative date/time math expression such as 'today', 'tomorrow', 'yesterday', 'next Thursday', 'this Friday', 'in 3 weeks', or 'in 5 days'.",
    )


class ConversationSearchInput(BaseModel):
    query: str = Field(..., min_length=1, description="Keywords or topic to search across past conversation summaries.")
    limit: int = Field(default=8, ge=1, le=20, description="Max matching conversation summaries to return (default 8).")


class ConversationReadAttachmentInput(BaseModel):
    conversation_id: str = Field(..., min_length=1, description="Conversation ID containing the uploaded attachment.")
    filename: str = Field(..., min_length=1, description="Exact attachment filename.")
    query: Optional[str] = Field(default=None, description="Optional search phrase to pull matching excerpts.")
    start_line: int = Field(default=1, ge=1, description="1-based starting line number (default 1).")
    max_lines: int = Field(default=80, ge=1, le=300, description="Max lines to return (default 80).")


class MemorySearchInput(BaseModel):
    query: str = Field(default="", description="Search query across approved long-term memories.")
    limit: int = Field(default=6, ge=1, le=20, description="Max memories to return (default 6).")


class MemoryRememberInput(BaseModel):
    content: str = Field(..., min_length=3, max_length=500, description="Fact, preference, or date to propose saving.")
    category: Optional[str] = Field(default=None, description="Optional category (preferences|projects|academic|dates|tasks|technical|context|custom).")
    importance: int = Field(default=3, ge=1, le=5, description="Priority importance 1-5 (default 3).")
    tags: List[str] = Field(default_factory=list, description="Optional lowercase tags (use 'core' only for stable identity/school/preference facts).")


class MemoryUpdateInput(BaseModel):
    memory_id: str = Field(..., min_length=1, description="ID of the memory record to update.")
    content: Optional[str] = Field(default=None, description="Updated memory text.")
    category: Optional[str] = Field(default=None, description="Updated category.")
    importance: Optional[int] = Field(default=None, ge=1, le=5, description="Updated importance 1-5.")
    tags: Optional[List[str]] = Field(default=None, description="Updated tag list.")


class MemoryForgetInput(BaseModel):
    memory_id: str = Field(..., min_length=1, description="ID of the memory record to permanently delete (always requires approval).")


class WeatherInput(BaseModel):
    location: str = Field(default="Ann Arbor, MI", description="City/region name (e.g. 'Ann Arbor, MI' or 'New York, NY').")
    days: int = Field(default=3, ge=1, le=7, description="Number of forecast days (1-7, default 3).")
    units: str = Field(default="fahrenheit", description="Temperature units: 'fahrenheit' (default) or 'celsius'.")


class TimerSetInput(BaseModel):
    message: str = Field(..., min_length=1, max_length=240, description="Spoken reminder message to deliver when timer fires.")
    delay_minutes: Optional[int] = Field(default=None, ge=1, le=10080, description="One-off delay in minutes from now (mutually exclusive with cron_expression/run_at_iso).")
    run_at_iso: Optional[str] = Field(default=None, description="Explicit ISO-8601 timestamp for a one-off reminder.")
    cron_expression: Optional[str] = Field(default=None, description="5-field crontab for a recurring reminder (e.g. '0 9 * * *').")
    title: Optional[str] = Field(default=None, max_length=120, description="Optional short timer title.")


class TimerCancelInput(BaseModel):
    timer_id: str = Field(..., min_length=1, description="ID of the timer/reminder task to cancel (from timers.list).")


class ClipboardReadInput(BaseModel):
    max_chars: int = Field(default=4000, ge=100, le=20000, description="Maximum characters to return from clipboard (default 4000).")


class ClipboardWriteInput(BaseModel):
    text: str = Field(..., description="Plain text to copy to the Windows clipboard.")


class AudioVolumeInput(BaseModel):
    level_percent: Optional[int] = Field(default=None, ge=0, le=100, description="Target master volume percentage (0-100).")
    mute: Optional[bool] = Field(default=None, description="Set true to toggle mute.")
    step_delta: Optional[int] = Field(default=None, ge=-50, le=50, description="Relative volume adjustment in percent (e.g. +10 or -10).")


class MediaControlInput(BaseModel):
    action: str = Field(default="play_pause", description="Media transport command: 'play_pause' (default), 'next', or 'previous'.")


class CalculateInput(BaseModel):
    expression: Optional[str] = Field(default=None, description="Safe arithmetic/scientific math expression (e.g. '(12.5 * 4) + sqrt(144)').")
    value: Optional[float] = Field(default=None, description="Numeric value to convert when using from_unit/to_unit.")
    from_unit: Optional[str] = Field(default=None, description="Source unit (e.g. 'c', 'f', 'km', 'mi', 'kg', 'lb', 'gb', 'mb', 'hr', 'min').")
    to_unit: Optional[str] = Field(default=None, description="Target unit in the same category.")


class CanvasCourseIdInput(BaseModel):
    course_id: int = Field(..., ge=1, description="Canvas numeric course ID (get from canvas.list_courses).")


class CanvasPageReadInput(BaseModel):
    course_id: int = Field(..., ge=1, description="Canvas numeric course ID.")
    page_url: str = Field(..., min_length=1, description="Page URL slug returned by canvas.list_course_pages.")


class CanvasCourseFilesInput(BaseModel):
    course_id: int = Field(..., ge=1, description="Canvas numeric course ID.")
    search_term: str = Field(default="", description="Optional filename filter substring.")


class DriveCreateDocInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=200, description="Title of the new Google Drive document.")
    content: str = Field(default="", description="Initial plain text body for the document.")
    mime_type: str = Field(default="application/vnd.google-apps.document", description="Target Drive MIME type (default Google Doc).")


class DriveAppendDocInput(BaseModel):
    file_id: str = Field(..., min_length=1, description="Google Drive file ID (from drive.search_files).")
    content: str = Field(..., min_length=1, description="Text to append to the end of the document.")


class AutomationProposeInput(BaseModel):
    name: str = Field(..., min_length=2, max_length=160, description="Short descriptive name for the proposed automation.")
    description: str = Field(default="", description="What this automation will do when it runs.")
    schedule_type: str = Field(default="cron", description="Schedule type: 'cron', 'once', or 'interval'.")
    cron_expression: str = Field(default="0 9 * * *", description="5-field crontab when schedule_type='cron'.")
    run_at_iso: Optional[str] = Field(default=None, description="ISO-8601 datetime when schedule_type='once'.")
    interval_seconds: Optional[int] = Field(default=None, ge=60, le=604800, description="Interval in seconds when schedule_type='interval'.")
    routine_key: str = Field(default="custom_prompt", description="Routine: 'custom_prompt', 'morning_briefing', 'evening_review', 'project_reminder', 'system_health', or 'canvas_monitor'.")
    natural_language_summary: str = Field(default="", description="Human-readable schedule summary shown on the approval card.")
    prompt_or_config: Dict[str, Any] = Field(default_factory=dict, description="Optional JSON config/prompt payload for the routine.")


class CalendarEventsInput(BaseModel):
    calendar_id: str = Field(default="primary", description="Google Calendar ID (default 'primary').")
    days_ahead: int = Field(default=7, ge=1, le=60, description="Days ahead to query (1-60, default 7).")
    query: Optional[str] = Field(default=None, description="Optional free-text filter matching event title or description.")
    max_results: int = Field(default=30, ge=1, le=100, description="Max events to return (default 30).")
    account: Optional[str] = Field(default=None, description="Optional Google account label or email (omit to read across all connected accounts).")


class CalendarFreeSlotsInput(BaseModel):
    calendar_id: str = Field(default="primary", description="Google Calendar ID (default 'primary').")
    days_ahead: int = Field(default=3, ge=1, le=14, description="Days ahead to scan (1-14, default 3).")
    min_duration_minutes: int = Field(default=60, ge=15, le=480, description="Minimum free slot duration in minutes (default 60).")
    work_start_hour: int = Field(default=8, ge=0, le=22, description="Start of daily availability window in 24h local time (default 8).")
    work_end_hour: int = Field(default=22, ge=1, le=24, description="End of daily availability window in 24h local time (default 22).")
    account: Optional[str] = Field(default=None, description="Optional Google account label or email (omit to merge across all connected calendars).")


class CalendarCreateEventInput(BaseModel):
    calendar_id: str = Field(default="primary", description="Target Google Calendar ID (default 'primary').")
    title: str = Field(..., min_length=1, max_length=200, description="Event title/summary.")
    start_iso: str = Field(..., min_length=10, description="Exact ISO-8601 start timestamp (resolve relative dates with system.get_time first).")
    end_iso: str = Field(..., min_length=10, description="Exact ISO-8601 end timestamp.")
    timezone: str = Field(default="America/Detroit", description="IANA timezone (default 'America/Detroit').")
    description: str = Field(default="", description="Optional event notes or agenda.")
    location: str = Field(default="", description="Optional physical or virtual location.")
    attendees: List[str] = Field(default_factory=list, description="Optional list of attendee email addresses.")
    account: Optional[str] = Field(default=None, description="Target Google account label or email (required when multiple Google accounts are connected).")


class CalendarUpdateEventInput(BaseModel):
    calendar_id: str = Field(default="primary", description="Google Calendar ID (default 'primary').")
    event_id: str = Field(..., min_length=1, description="Existing event ID (from calendar.list_events).")
    title: Optional[str] = Field(default=None, description="Updated event title.")
    start_iso: Optional[str] = Field(default=None, description="Updated ISO-8601 start timestamp.")
    end_iso: Optional[str] = Field(default=None, description="Updated ISO-8601 end timestamp.")
    description: Optional[str] = Field(default=None, description="Updated event description.")
    account: Optional[str] = Field(default=None, description="Target Google account label or email (required when multiple Google accounts are connected).")


class CalendarDeleteEventInput(BaseModel):
    calendar_id: str = Field(default="primary", description="Google Calendar ID (default 'primary').")
    event_id: str = Field(..., min_length=1, description="Existing event ID to cancel/delete.")
    account: Optional[str] = Field(default=None, description="Target Google account label or email (required when multiple Google accounts are connected).")


class GmailSearchInput(BaseModel):
    query: str = Field(default="", description="Gmail search query (e.g. 'from:prof is:unread' or 'newer_than:7d').")
    max_results: int = Field(default=10, ge=1, le=25, description="Max messages to return (1-25, default 10).")
    account: Optional[str] = Field(default=None, description="Optional Google account label or email (omit to search across all connected accounts).")


class GmailMessageInput(BaseModel):
    message_id: str = Field(..., min_length=1, description="Gmail message ID returned by gmail.search_messages.")
    account: Optional[str] = Field(default=None, description="Optional Google account label or email.")


class GmailThreadInput(BaseModel):
    thread_id: str = Field(..., min_length=1, description="Gmail thread ID returned by gmail.search_messages.")
    account: Optional[str] = Field(default=None, description="Optional Google account label or email.")


class GmailDraftOrSendInput(BaseModel):
    to: str = Field(..., min_length=3, description="Recipient email address.")
    subject: str = Field(..., min_length=1, max_length=255, description="Email subject line.")
    body: str = Field(..., min_length=1, description="Plain-text email body.")
    thread_id: Optional[str] = Field(default=None, description="Optional thread_id when replying in an existing thread.")
    account: Optional[str] = Field(default=None, description="Target Google account label or email (required when multiple Google accounts are connected).")


class GmailModifyInput(BaseModel):
    message_id: str = Field(..., min_length=1, description="Gmail message ID to label, archive, or mark read.")
    add_labels: List[str] = Field(default_factory=list, description="Label IDs to add (e.g. 'STARRED').")
    remove_labels: List[str] = Field(default_factory=list, description="Label IDs to remove.")
    archive: bool = Field(default=False, description="If true, archives the message (removes INBOX label).")
    mark_read: bool = Field(default=False, description="If true, marks the message as read (removes UNREAD label).")
    account: Optional[str] = Field(default=None, description="Target Google account label or email.")


class GmailAttachmentInput(BaseModel):
    message_id: str = Field(..., min_length=1, description="Gmail message ID containing PDF/DOCX/text attachments.")
    filename_filter: Optional[str] = Field(default=None, description="Optional filename substring filter.")
    account: Optional[str] = Field(default=None, description="Optional Google account label or email.")


class NotionSearchInput(BaseModel):
    query: str = Field(default="", description="Search text matching Notion page or database titles.")
    filter_type: Optional[str] = Field(default=None, description="Optional filter: 'page' or 'database'.")
    max_results: int = Field(default=10, ge=1, le=25, description="Max results to return (default 10).")


class NotionReadPageInput(BaseModel):
    page_id: str = Field(..., min_length=1, description="Notion page ID (from notion.search).")


class NotionCreatePageInput(BaseModel):
    parent_id: str = Field(..., min_length=1, description="Parent Notion page_id or database_id.")
    title: str = Field(..., min_length=1, max_length=200, description="Title of the new page or database row.")
    content: str = Field(default="", description="Optional plain-text body paragraphs.")
    parent_type: str = Field(default="page_id", description="'page_id' (default) or 'database_id' to create a database row.")


class NotionAppendInput(BaseModel):
    page_id: str = Field(..., min_length=1, description="Target Notion page ID.")
    text: str = Field(..., min_length=1, description="Plain text paragraphs to append.")


class CanvasCourseDigestInput(BaseModel):
    course_id: int = Field(..., ge=1, description="Canvas numeric course ID.")
    days_ahead: int = Field(default=7, ge=1, le=30, description="Days ahead to scan free calendar slots (default 7).")


class DriveSearchInput(BaseModel):
    query_text: str = Field(default="", description="Search keyword matching file name or content.")
    mime_type: Optional[str] = Field(default=None, description="Optional Google Drive MIME type filter.")
    max_results: int = Field(default=12, ge=1, le=40, description="Max files to return (1-40, default 12).")


class DriveReadInput(BaseModel):
    file_id: str = Field(..., min_length=1, description="Google Drive file ID (from drive.search_files).")
    max_chars: int = Field(default=8000, ge=200, le=20000, description="Maximum characters to extract (default 8000).")


class DriveMoveRenameInput(BaseModel):
    file_id: str = Field(..., min_length=1, description="Google Drive file ID to rename or move.")
    new_name: Optional[str] = Field(default=None, description="Optional new filename.")
    add_parent_id: Optional[str] = Field(default=None, description="Optional destination folder ID.")
    remove_parent_id: Optional[str] = Field(default=None, description="Optional source folder ID to remove.")


class RestrictedInput(BaseModel):
    command: str = Field(default="", description="Blocked command input.")


class WindowControlInput(BaseModel):
    action: str = Field(..., description="Window action: focus | minimize | maximize | restore | move_resize.")
    hwnd: Optional[int] = Field(default=None, description="Optional numeric Win32 window handle (from windows.list_windows).")
    title_substring: Optional[str] = Field(default=None, description="Case-insensitive substring of the target window title.")
    x: Optional[int] = Field(default=None, description="Target X coordinate for move_resize.")
    y: Optional[int] = Field(default=None, description="Target Y coordinate for move_resize.")
    width: Optional[int] = Field(default=None, description="Target width in pixels for move_resize.")
    height: Optional[int] = Field(default=None, description="Target height in pixels for move_resize.")


class DesktopActionInput(BaseModel):
    action: str = Field(
        ...,
        description="GUI action: screenshot | zoom | left_click | right_click | double_click | triple_click | middle_click | mouse_move | left_click_drag | scroll | type | key | hold_key | wait.",
    )
    coordinate: Optional[List[int]] = Field(default=None, description="[x, y] target coordinates in scaled screen space.")
    start_coordinate: Optional[List[int]] = Field(default=None, description="[x, y] start coordinates for drag actions.")
    text: Optional[str] = Field(default=None, description="Text to type when action='type'.")
    key: Optional[str] = Field(default=None, description="Key or hotkey chord (e.g. 'enter', 'ctrl+c') when action='key'.")
    scroll_direction: Optional[str] = Field(default=None, description="Scroll direction: up | down | left | right.")
    scroll_amount: int = Field(default=3, ge=1, le=20, description="Scroll notches (default 3).")
    duration: float = Field(default=0.5, ge=0.05, le=10.0, description="Wait or drag duration in seconds (default 0.5).")
    monitor_index: int = Field(default=1, ge=0, le=4, description="Monitor index (1=primary, default 1).")


class ProcessListInput(BaseModel):
    filter_name: str = Field(default="", description="Optional process name substring filter (e.g. 'java', 'chrome').")
    limit: int = Field(default=25, ge=1, le=80, description="Max processes to return sorted by RAM (default 25).")


class LaunchAppInput(BaseModel):
    app_name: str = Field(..., min_length=1, max_length=60, description="Allowlisted app name (notepad, calculator, explorer, terminal, vscode, chrome, edge).")
    arguments: List[str] = Field(default_factory=list, description="Optional CLI arguments passed to the application.")


class TerminateProcessInput(BaseModel):
    pid: int = Field(..., ge=1, description="Windows PID to terminate (get from windows.list_processes).")


class WindowsRunCommandInput(BaseModel):
    shell_type: str = Field(default="powershell", description="Shell runtime: powershell (default) | cmd | python.")
    command: str = Field(..., min_length=1, max_length=2000, description="Command string to execute inside an approved directory.")
    working_dir: Optional[str] = Field(default=None, description="Optional working directory inside approved directories.")
    timeout_seconds: int = Field(default=20, ge=2, le=45, description="Execution timeout in seconds (2-45, default 20).")


class FileSearchInput(BaseModel):
    root_path: str = Field(default="C:\\Baymax", description="Approved directory root to search (default 'C:\\Baymax').")
    pattern: str = Field(default="*", description="Glob filename pattern (e.g. '*.py', '*.log').")
    max_results: int = Field(default=35, ge=1, le=100, description="Max matching paths to return (default 35).")


class FileContentSearchInput(BaseModel):
    root_path: str = Field(default="C:\\Baymax", description="Approved directory root to search.")
    query: str = Field(..., min_length=1, description="Text substring to search for inside files.")
    file_glob: str = Field(default="*.txt", description="Filename glob filter (default '*.txt').")
    max_matches: int = Field(default=25, ge=1, le=60, description="Max matching lines to return (default 25).")


class FileReadInput(BaseModel):
    path: str = Field(..., min_length=1, description="Absolute path to a file inside approved directories.")
    start_line: int = Field(default=1, ge=1, description="1-based starting line number (default 1).")
    max_lines: int = Field(default=200, ge=1, le=500, description="Maximum lines to read (1-500, default 200).")


class FilePathInput(BaseModel):
    path: str = Field(..., min_length=1, description="Absolute file/folder path inside approved directories.")


class FileWriteOrEditInput(BaseModel):
    path: str = Field(..., min_length=1, description="Absolute target file path inside approved directories.")
    content: str = Field(..., description="Full file content (mode='write') or replacement text (mode='replace').")
    mode: str = Field(default="write", description="Write mode: 'write' (overwrite/create) or 'replace' (replace target_text).")
    target_text: Optional[str] = Field(default=None, description="Exact substring to replace when mode='replace'.")


class FileMoveInput(BaseModel):
    src: str = Field(..., min_length=1, description="Source path inside approved directories.")
    dst: str = Field(..., min_length=1, description="Destination path inside approved directories.")


class BrowserUrlInput(BaseModel):
    url: str = Field(..., min_length=3, description="HTTP/HTTPS URL to open in Playwright Chromium.")


class BrowserClickInput(BaseModel):
    selector_or_text: str = Field(..., min_length=1, description="CSS selector or visible button/link text to click.")
    require_confirmation: bool = Field(default=False, description="Force Protected user confirmation before clicking.")


class BrowserFillInput(BaseModel):
    selector: str = Field(..., min_length=1, description="CSS selector for the target form input.")
    value: str = Field(default="", description="Text value to fill into the form field.")


class MinecraftLogsInput(BaseModel):
    max_lines: int = Field(default=80, ge=10, le=300, description="Max recent log lines to return (10-300, default 80).")


class MinecraftCommandInput(BaseModel):
    command: str = Field(..., min_length=1, max_length=250, description="Minecraft server console/RCON command (without leading slash).")


class MinecraftControlInput(BaseModel):
    action: str = Field(..., description="Lifecycle action: start | stop | restart.")
    reason: str = Field(default="", description="Optional reason shown on the confirmation card.")


# ---------------------------------------------------------------------------
# Tool Definition & Handlers
# ---------------------------------------------------------------------------

@dataclass
class ToolDefinition:
    id: str
    name: str
    description: str
    permission_level: str  # read_only | approval_required | restricted
    input_model: Type[BaseModel]
    output_schema: Dict[str, Any]
    auth_requirement: Optional[str] = None  # None | canvas_lms | google_calendar | gmail | google_drive
    timeout_seconds: int = 20
    retry_eligible: bool = True
    audit_log_enabled: bool = True
    side_effect_class: str = "none"  # none | local_write | external_write | restricted
    handler: Optional[Callable[..., Any]] = None


def _read_local_notes(params: Dict[str, Any]) -> Dict[str, Any]:
    query = (params.get("query") or "").strip().lower()
    results = []
    for file in NOTES_DIR.glob("*.md"):
        text = file.read_text(encoding="utf-8", errors="replace")
        if not query or query in file.name.lower() or query in text.lower():
            results.append({"filename": file.name, "preview": text[:500], "size_bytes": file.stat().st_size})
    return {"count": len(results), "notes": results}


def _write_local_note(params: Dict[str, Any]) -> Dict[str, Any]:
    filename = Path(params.get("filename") or "untitled.md").name
    if not filename.endswith(".md"):
        filename += ".md"
    content = str(params.get("content") or "")
    target = (NOTES_DIR / filename).resolve()
    if not str(target).startswith(str(NOTES_DIR.resolve())):
        raise ValueError("Path traversal outside notes directory is forbidden.")
    target.write_text(content, encoding="utf-8")
    return {"saved": True, "filename": filename, "bytes_written": len(content.encode("utf-8"))}


def _delete_local_note(params: Dict[str, Any]) -> Dict[str, Any]:
    filename = Path(params.get("filename") or "").name
    target = (NOTES_DIR / filename).resolve()
    if not str(target).startswith(str(NOTES_DIR.resolve())) or not target.exists():
        raise FileNotFoundError(f"Note '{filename}' does not exist.")
    target.unlink()
    return {"deleted": True, "filename": filename}


async def _h_canvas_courses(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    courses = await canvas_adapter.fetch_canvas_courses(db, include_grades=params.get("include_grades", True))
    return {"count": len(courses), "courses": courses}


async def _h_canvas_assignments(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    items = await canvas_adapter.fetch_canvas_assignments(db, course_id=params.get("course_id"), bucket=params.get("bucket"))
    return {"count": len(items), "assignments": items[:35]}


async def _h_canvas_announcements(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    items = await canvas_adapter.fetch_canvas_announcements(db, days_back=params.get("days_back", 14))
    return {"count": len(items), "announcements": items}


async def _h_canvas_overview(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    return await canvas_adapter.sync_canvas_and_diff(db, notify_changes=False)


async def _h_cal_list_cals(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    cals = await calendar_adapter.list_calendars()
    return {"count": len(cals), "calendars": cals}


async def _h_cal_list_events(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    events = await calendar_adapter.list_events(
        calendar_id=params.get("calendar_id", "primary"),
        days_ahead=params.get("days_ahead", 7),
        query=params.get("query"),
        max_results=params.get("max_results", 30),
    )
    return {"count": len(events), "events": events}


async def _h_cal_free_slots(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    return await calendar_adapter.find_free_slots(
        days_ahead=params.get("days_ahead", 3),
        min_duration_minutes=params.get("min_duration_minutes", 60),
        work_start_hour=params.get("work_start_hour", 8),
        work_end_hour=params.get("work_end_hour", 22),
        calendar_id=params.get("calendar_id", "primary"),
    )


async def _h_gmail_search(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    msgs = await gmail_adapter.search_messages(query=params.get("query", ""), max_results=params.get("max_results", 10))
    return {"count": len(msgs), "messages": msgs}


async def _h_gmail_get(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    return await gmail_adapter.get_message_detail(params["message_id"])


async def _h_gmail_thread(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    return await gmail_adapter.get_thread_messages(params["thread_id"])


async def _h_drive_search(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    files = await drive_adapter.search_drive_files(
        query_text=params.get("query_text", ""),
        mime_type=params.get("mime_type"),
        max_results=params.get("max_results", 12),
    )
    return {"count": len(files), "files": files}


async def _h_drive_read(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    return await drive_adapter.read_drive_document(params["file_id"], max_chars=params.get("max_chars", 8000))


def _h_memory_search(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    items = retrieve_relevant_memories(db, query_text=params.get("query", ""), limit=params.get("limit", 6), update_access=True)
    return {
        "count": len(items),
        "memories": [
            {
                "id": m.id,
                "content": m.content,
                "category": m.category,
                "importance": m.importance,
                "expires_at": m.expires_at.isoformat() if m.expires_at else None,
            }
            for m in items
        ],
    }


async def _h_memory_remember(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    content = str(params["content"]).strip()
    is_sensitive = bool(SENSITIVE_PATTERN.search(content))
    category = _infer_category(content, params.get("category"))
    expires_at = infer_expiry_from_text(content)
    tags = [str(t).strip().lower() for t in (params.get("tags") or []) if str(t).strip()]
    if "tool-proposed" not in tags:
        tags.append("tool-proposed")
    if is_sensitive and "sensitive" not in tags:
        tags.append("sensitive")

    emb_blob, emb_model = await compute_embedding_async(db, content)
    rec = MemoryRecord(
        content=content,
        category=category,
        source="agent_tool",
        retention="permanent",
        approved=False,  # Always pending until user confirms in Memory Inbox or via voice ("yes, remember that")
        sensitivity="sensitive" if is_sensitive else "standard",
        importance=max(1, min(5, int(params.get("importance", 3)))),
        expires_at=expires_at,
        tags_json=json.dumps(tags),
        embedding_blob=emb_blob,
        embedding_model=emb_model,
    )
    ensure_local_embedding(rec)
    db.add(rec)
    db.commit()
    db.refresh(rec)
    create_notification(
        category="memory_approval",
        title="Memory Confirmation Requested",
        message=f"[{category}] {content[:140]}",
        severity="warning" if is_sensitive else "info",
        dedupe_key=f"mem_cand_{rec.id}",
        source_type="memory",
        source_id=rec.id,
        db=db,
    )
    return {
        "pending_approval": True,
        "id": rec.id,
        "content": rec.content,
        "category": rec.category,
        "sensitivity": rec.sensitivity,
        "expires_at": rec.expires_at.isoformat() if rec.expires_at else None,
        "hint": "Ask the user to confirm ('yes, remember that') or approve in Memory Inbox.",
    }


def _h_memory_update(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    rec = db.query(MemoryRecord).filter(MemoryRecord.id == params["memory_id"]).first()
    if not rec:
        raise ValueError(f"Memory '{params['memory_id']}' not found.")
    if params.get("content") is not None:
        rec.content = str(params["content"]).strip()
        rec.embedding_blob = None
        ensure_local_embedding(rec)
    if params.get("category") is not None:
        rec.category = normalize_category(params["category"])
    if params.get("importance") is not None:
        rec.importance = max(1, min(5, int(params["importance"])))
    if params.get("tags") is not None:
        rec.tags_json = json.dumps([str(t).strip().lower() for t in params["tags"] if str(t).strip()])
    rec.updated_at = utc_now()
    sync_memory_fts(db, rec)
    sync_core_profile_from_memory(db, rec)
    db.commit()
    return {"updated": True, "id": rec.id, "content": rec.content, "category": rec.category}


def _h_memory_forget(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    rec = db.query(MemoryRecord).filter(MemoryRecord.id == params["memory_id"]).first()
    if not rec:
        raise ValueError(f"Memory '{params['memory_id']}' not found.")
    remove_memory_fts(db, rec.id)
    db.delete(rec)
    db.commit()
    return {"deleted": True, "id": params["memory_id"]}


def _h_timers_set(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    from backend.automations.scheduler import baymax_scheduler

    msg = str(params["message"]).strip()
    title = str(params.get("title") or f"Reminder: {msg[:48]}").strip()
    tz = ZoneInfo(settings.timezone)
    now_local = datetime.now(tz)

    if params.get("cron_expression"):
        sched_type = "cron"
        cron_expr = str(params["cron_expression"]).strip()
        run_at = None
        summary = f"Recurring reminder ({cron_expr}): {msg}"
    elif params.get("run_at_iso"):
        sched_type = "once"
        cron_expr = "0 9 * * *"
        run_at = datetime.fromisoformat(str(params["run_at_iso"]).replace("Z", "+00:00"))
        summary = f"One-off reminder at {run_at.isoformat()}: {msg}"
    else:
        delay = int(params.get("delay_minutes") or 10)
        sched_type = "once"
        cron_expr = "0 9 * * *"
        run_at = (now_local + timedelta(minutes=delay)).astimezone(timezone.utc)
        summary = f"Timer in {delay} minute(s): {msg}"

    task = ScheduledTask(
        name=title,
        description=summary,
        task_type="routine",
        routine_key="spoken_reminder",
        schedule_type=sched_type,
        cron_expression=cron_expr,
        run_at=run_at,
        timezone=settings.timezone,
        prompt_or_config=json.dumps({"message": msg}),
        natural_language_summary=summary,
        approval_status="approved",
        enabled=True,
        notify_on_completion=True,
        notify_on_failure=True,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    baymax_scheduler.reload_jobs_from_db()
    db.refresh(task)
    return {
        "timer_id": task.id,
        "title": task.name,
        "schedule_type": task.schedule_type,
        "run_at": task.run_at.isoformat() if task.run_at else None,
        "cron_expression": task.cron_expression if task.schedule_type == "cron" else None,
        "message": msg,
    }


def _h_timers_list(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    rows = (
        db.query(ScheduledTask)
        .filter(ScheduledTask.routine_key == "spoken_reminder", ScheduledTask.enabled == True)
        .order_by(ScheduledTask.created_at.desc())
        .all()
    )
    return {
        "count": len(rows),
        "timers": [
            {
                "timer_id": t.id,
                "title": t.name,
                "schedule_type": t.schedule_type,
                "run_at": t.run_at.isoformat() if t.run_at else None,
                "cron_expression": t.cron_expression if t.schedule_type == "cron" else None,
                "next_run_at": t.next_run_at.isoformat() if t.next_run_at else None,
                "summary": t.natural_language_summary or t.description,
            }
            for t in rows
        ],
    }


def _h_timers_cancel(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    from backend.automations.scheduler import baymax_scheduler

    tid = str(params["timer_id"]).strip()
    row = db.query(ScheduledTask).filter(ScheduledTask.id == tid, ScheduledTask.routine_key == "spoken_reminder").first()
    if not row:
        raise ValueError(f"Timer '{tid}' not found.")
    title = row.name
    db.delete(row)
    db.commit()
    baymax_scheduler.reload_jobs_from_db()
    return {"cancelled": True, "timer_id": tid, "title": title}


def _h_automation_propose(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    run_at = None
    if params.get("run_at_iso"):
        run_at = datetime.fromisoformat(str(params["run_at_iso"]).replace("Z", "+00:00"))
    task = ScheduledTask(
        name=str(params["name"]).strip(),
        description=str(params.get("description") or "").strip(),
        task_type="routine",
        routine_key=str(params.get("routine_key") or "custom_prompt"),
        schedule_type=str(params.get("schedule_type") or "cron"),
        cron_expression=str(params.get("cron_expression") or "0 9 * * *").strip(),
        run_at=run_at,
        interval_seconds=params.get("interval_seconds"),
        timezone=settings.timezone,
        prompt_or_config=json.dumps(params.get("prompt_or_config") or {}),
        natural_language_summary=str(params.get("natural_language_summary") or params["name"]).strip(),
        approval_status="pending_approval",
        enabled=False,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return {
        "proposed": True,
        "task_id": task.id,
        "name": task.name,
        "approval_status": task.approval_status,
        "schedule_type": task.schedule_type,
        "natural_language_summary": task.natural_language_summary,
        "note": "Automation is queued as pending_approval; ask the user to click Approve & Activate in Automations.",
    }


async def _h_tools_undo_last(params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    """Execute the recorded inverse of the most recent reversible external/local write."""
    last = (
        db.query(ToolActionApproval)
        .filter(
            ToolActionApproval.status == "executed",
            ToolActionApproval.undo_payload_json.isnot(None),
            ToolActionApproval.undone == False,
        )
        .order_by(ToolActionApproval.decided_at.desc(), ToolActionApproval.created_at.desc())
        .first()
    )
    if not last:
        raise ValueError("No recent reversible tool action is available to undo.")

    undo_info = json.loads(last.undo_payload_json or "{}")
    inv_tool = undo_info.get("inverse_tool")
    inv_action = undo_info.get("inverse_action")
    inv_params = undo_info.get("params") or {}

    if inv_tool and inv_tool in TOOL_REGISTRY and TOOL_REGISTRY[inv_tool].handler:
        res = await _invoke_handler_with_timeout(TOOL_REGISTRY[inv_tool], inv_params, db)
    elif inv_action == "delete_note":
        res = _delete_local_note(inv_params)
    elif inv_action == "restore_note":
        res = _write_local_note(inv_params)
    else:
        raise ValueError(f"Undo handler not available for '{last.tool_id}'.")

    last.undone = True
    db.commit()
    return {
        "undone": True,
        "reverted_approval_id": last.id,
        "reverted_tool_id": last.tool_id,
        "inverse_result": res,
    }


TOOL_REGISTRY: Dict[str, ToolDefinition] = {
    "system.get_time": ToolDefinition(
        id="system.get_time",
        name="Get Current Time & Resolve Relative Dates",
        description="Return current local date/time/timezone and resolve relative expressions like 'next Thursday' or 'in 3 weeks'. WHEN: before calendar.create_event/update_event or whenever exact date math is needed. NOT: do not guess relative dates mentally. Params: timezone (default configured TZ), expression (optional). Returns: {now_iso, date, weekday, resolved_iso, resolved_date}.",
        permission_level="read_only",
        input_model=SystemGetTimeInput,
        output_schema={"now_iso": "str", "date": "str", "weekday": "str", "timezone": "str", "resolved_iso": "str"},
        side_effect_class="none",
        handler=lambda p, db: resolve_time_expression(p.get("timezone"), p.get("expression")),
    ),
    "conversations.search": ToolDefinition(
        id="conversations.search",
        name="Search Past Conversation Summaries",
        description="Search FTS5-indexed summaries of past Baymax conversations to recall prior decisions, tasks, or discussions.",
        permission_level="read_only",
        input_model=ConversationSearchInput,
        output_schema={"count": "int", "matches": "list"},
        side_effect_class="none",
        handler=lambda p, db: {
            "count": len(res := search_conversation_summaries(db, p["query"], p["limit"])),
            "matches": res,
        },
    ),
    "conversations.read_attachment": ToolDefinition(
        id="conversations.read_attachment",
        name="Read Attachment Passage from Conversation",
        description="Retrieve exact lines or matching passages from a file previously attached earlier in a conversation.",
        permission_level="read_only",
        input_model=ConversationReadAttachmentInput,
        output_schema={"filename": "str", "content": "str", "matches": "list"},
        side_effect_class="none",
        handler=lambda p, db: read_conversation_attachment_passage(
            db=db,
            conversation_id=p["conversation_id"],
            filename=p["filename"],
            query=p.get("query"),
            start_line=p["start_line"],
            max_lines=p["max_lines"],
        ),
    ),
    "memory.search": ToolDefinition(
        id="memory.search",
        name="Search Long-Term Memory",
        description="Hybrid FTS5 + vector RRF search across approved long-term user memories.",
        permission_level="read_only",
        input_model=MemorySearchInput,
        output_schema={"count": "int", "memories": "list"},
        side_effect_class="none",
        handler=_h_memory_search,
    ),
    "memory.remember": ToolDefinition(
        id="memory.remember",
        name="Propose Long-Term Memory Candidate",
        description="Create a pending long-term memory candidate for user confirmation (via Memory Inbox or saying 'yes, remember that').",
        permission_level="managed",
        input_model=MemoryRememberInput,
        output_schema={"pending_approval": "bool", "id": "str", "content": "str"},
        side_effect_class="local_write",
        handler=_h_memory_remember,
    ),
    "memory.update": ToolDefinition(
        id="memory.update",
        name="Update Long-Term Memory",
        description="Modify an existing long-term memory record (Protected: requires explicit user approval).",
        permission_level="approval_required",
        input_model=MemoryUpdateInput,
        output_schema={"updated": "bool", "id": "str"},
        side_effect_class="local_write",
        retry_eligible=False,
        handler=_h_memory_update,
    ),
    "memory.forget": ToolDefinition(
        id="memory.forget",
        name="Forget Long-Term Memory",
        description="Permanently delete a long-term memory record. WHEN: user explicitly asks to forget/remove a stored fact. NOT: do not use for updating facts (use memory.update). Params: memory_id (required). Returns: {deleted, id}. Always requires approval.",
        permission_level="approval_required",
        input_model=MemoryForgetInput,
        output_schema={"deleted": "bool", "id": "str"},
        side_effect_class="destructive_write",
        retry_eligible=False,
        handler=_h_memory_forget,
    ),
    "weather.current_and_forecast": ToolDefinition(
        id="weather.current_and_forecast",
        name="Current Weather & Forecast (Open-Meteo)",
        description="Fetch current temperature, wind, humidity, and multi-day forecast via Open-Meteo (no API key). WHEN: user asks for weather or forecast. NOT: do not use browser.open_url for weather. Params: location (default 'Ann Arbor, MI'), days (1-7, default 3), units ('fahrenheit'|'celsius'). Returns: {location, current, forecast}.",
        permission_level="read_only",
        input_model=WeatherInput,
        output_schema={"location": "str", "current": "dict", "forecast": "list"},
        timeout_seconds=12,
        retry_eligible=True,
        side_effect_class="none",
        handler=lambda p, db: util_ctrl.fetch_weather_open_meteo(p["location"], p["days"], p["units"]),
    ),
    "timers.set": ToolDefinition(
        id="timers.set",
        name="Set Spoken Timer or Reminder",
        description="Schedule a one-off or recurring spoken reminder via APScheduler. WHEN: user asks for a timer or quick spoken reminder (e.g. 'in 15 minutes'). NOT: for complex scheduled workflows use automation.propose; for calendar blocks use calendar.create_event. Params: message, delay_minutes | run_at_iso | cron_expression. Returns: {timer_id, title, run_at}.",
        permission_level="managed",
        input_model=TimerSetInput,
        output_schema={"timer_id": "str", "title": "str", "run_at": "str"},
        timeout_seconds=10,
        retry_eligible=False,
        side_effect_class="local_write",
        handler=_h_timers_set,
    ),
    "timers.list": ToolDefinition(
        id="timers.list",
        name="List Active Timers & Reminders",
        description="List currently active spoken timers and reminders. WHEN: user asks what timers or reminders are set. NOT: for general scheduled automations inspect Automations. Returns: {count, timers}.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"count": "int", "timers": "list"},
        timeout_seconds=10,
        retry_eligible=True,
        side_effect_class="none",
        handler=_h_timers_list,
    ),
    "timers.cancel": ToolDefinition(
        id="timers.cancel",
        name="Cancel Spoken Timer or Reminder",
        description="Cancel and remove an active timer by timer_id. WHEN: user asks to cancel a timer (call timers.list first to get timer_id). NOT: do not delete non-timer automations. Params: timer_id. Returns: {cancelled, timer_id}.",
        permission_level="managed",
        input_model=TimerCancelInput,
        output_schema={"cancelled": "bool", "timer_id": "str"},
        timeout_seconds=10,
        retry_eligible=False,
        side_effect_class="local_write",
        handler=_h_timers_cancel,
    ),
    "clipboard.read": ToolDefinition(
        id="clipboard.read",
        name="Read Windows Clipboard",
        description="Read plain text from the Windows clipboard. WHEN: user asks to summarize, check, or use what they copied. NOT: for reading files use files.read. Params: max_chars (default 4000). Returns: {content, length, truncated}.",
        permission_level="read_only",
        input_model=ClipboardReadInput,
        output_schema={"content": "str", "length": "int"},
        timeout_seconds=5,
        retry_eligible=False,
        side_effect_class="none",
        handler=lambda p, db: util_ctrl.read_clipboard_text(p["max_chars"]),
    ),
    "clipboard.write": ToolDefinition(
        id="clipboard.write",
        name="Copy Text to Windows Clipboard",
        description="Copy plain text to the Windows clipboard. WHEN: user explicitly asks to copy text/code/output to their clipboard. NOT: for persistent storage use notes.write or files.write_or_edit. Params: text. Returns: {copied, length}.",
        permission_level="managed",
        input_model=ClipboardWriteInput,
        output_schema={"copied": "bool", "length": "int"},
        timeout_seconds=5,
        retry_eligible=False,
        side_effect_class="local_ui",
        handler=lambda p, db: util_ctrl.write_clipboard_text(p["text"]),
    ),
    "audio.set_volume": ToolDefinition(
        id="audio.set_volume",
        name="Adjust Windows System Volume",
        description="Set Windows master audio volume (0-100%), step up/down, or toggle mute. WHEN: user asks to turn volume up/down, set volume, or mute. NOT: do not use windows.desktop_action to click the taskbar speaker icon. Params: level_percent | mute | step_delta. Returns: {ok, action}.",
        permission_level="managed",
        input_model=AudioVolumeInput,
        output_schema={"ok": "bool", "action": "str"},
        timeout_seconds=8,
        retry_eligible=False,
        side_effect_class="local_ui",
        handler=lambda p, db: util_ctrl.set_system_audio_volume(p.get("level_percent"), p.get("mute"), p.get("step_delta")),
    ),
    "media.play_pause": ToolDefinition(
        id="media.play_pause",
        name="Control Windows Media Playback",
        description="Send Windows media transport key (play_pause, next, previous). WHEN: user asks to pause, resume, or skip music/video. NOT: do not use windows.desktop_action for media keys. Params: action (default 'play_pause'). Returns: {ok, action}.",
        permission_level="managed",
        input_model=MediaControlInput,
        output_schema={"ok": "bool", "action": "str"},
        timeout_seconds=8,
        retry_eligible=False,
        side_effect_class="local_ui",
        handler=lambda p, db: util_ctrl.control_media_playback(p["action"]),
    ),
    "utils.calculate": ToolDefinition(
        id="utils.calculate",
        name="Safe Calculator & Unit Converter",
        description="Evaluate math expressions safely via AST or convert units (temperature, length, mass, data, time). WHEN: user asks for exact arithmetic or unit conversion. NOT: do not invoke windows.run_command(python) for basic math. Params: expression OR (value, from_unit, to_unit). Returns: {mode, result}.",
        permission_level="read_only",
        input_model=CalculateInput,
        output_schema={"mode": "str", "result": "float"},
        timeout_seconds=5,
        retry_eligible=False,
        side_effect_class="none",
        handler=lambda p, db: util_ctrl.safe_calculate(p.get("expression"), p.get("value"), p.get("from_unit"), p.get("to_unit")),
    ),
    "canvas.get_course_syllabus": ToolDefinition(
        id="canvas.get_course_syllabus",
        name="Get Canvas Course Syllabus",
        description="Fetch the cleaned syllabus text for a Canvas course. WHEN: user asks about grading policy, office hours, or syllabus details. NOT: call canvas.list_courses first if course_id is unknown. Params: course_id. Returns: {course_id, course_name, syllabus_text}.",
        permission_level="read_only",
        input_model=CanvasCourseIdInput,
        output_schema={"course_id": "int", "syllabus_text": "str"},
        auth_requirement="canvas_lms",
        timeout_seconds=20,
        retry_eligible=True,
        side_effect_class="none",
        handler=lambda p, db: canvas_adapter.fetch_canvas_course_syllabus(db, p["course_id"]),
    ),
    "canvas.list_course_pages": ToolDefinition(
        id="canvas.list_course_pages",
        name="List Canvas Course Pages",
        description="List wiki/module pages in a Canvas course. WHEN: user asks to find course resources or lecture pages. NOT: use canvas.read_page once you have a page_url slug. Params: course_id. Returns: {count, pages}.",
        permission_level="read_only",
        input_model=CanvasCourseIdInput,
        output_schema={"count": "int", "pages": "list"},
        auth_requirement="canvas_lms",
        timeout_seconds=20,
        retry_eligible=True,
        side_effect_class="none",
        handler=lambda p, db: _wrap_list_async(canvas_adapter.fetch_canvas_course_pages(db, p["course_id"]), "pages"),
    ),
    "canvas.read_page": ToolDefinition(
        id="canvas.read_page",
        name="Read Canvas Course Page",
        description="Read cleaned text content of a specific Canvas course page. WHEN: you have course_id and page_url from canvas.list_course_pages. NOT: for assignments use canvas.list_assignments. Params: course_id, page_url. Returns: {title, body, updated_at}.",
        permission_level="read_only",
        input_model=CanvasPageReadInput,
        output_schema={"title": "str", "body": "str"},
        auth_requirement="canvas_lms",
        timeout_seconds=20,
        retry_eligible=True,
        side_effect_class="none",
        handler=lambda p, db: canvas_adapter.fetch_canvas_page_detail(db, p["course_id"], p["page_url"]),
    ),
    "canvas.list_files": ToolDefinition(
        id="canvas.list_files",
        name="List Canvas Course Files",
        description="List files uploaded to a Canvas course (slides, handouts, PDFs). WHEN: user asks for course slides or files. NOT: for Google Drive files use drive.search_files. Params: course_id, search_term (optional). Returns: {count, files}.",
        permission_level="read_only",
        input_model=CanvasCourseFilesInput,
        output_schema={"count": "int", "files": "list"},
        auth_requirement="canvas_lms",
        timeout_seconds=20,
        retry_eligible=True,
        side_effect_class="none",
        handler=lambda p, db: _wrap_list_async(canvas_adapter.fetch_canvas_course_files(db, p["course_id"], p["search_term"]), "files"),
    ),
    "canvas.get_grades_detail": ToolDefinition(
        id="canvas.get_grades_detail",
        name="Get Detailed Canvas Grades Breakdown",
        description="Fetch assignment groups, weights, and individual submission scores for a Canvas course. WHEN: user asks for detailed grade breakdown or what-if calculations. NOT: for overall course grade summary use canvas.list_courses. Params: course_id. Returns: {course_id, assignment_groups}.",
        permission_level="read_only",
        input_model=CanvasCourseIdInput,
        output_schema={"course_id": "int", "assignment_groups": "list"},
        auth_requirement="canvas_lms",
        timeout_seconds=20,
        retry_eligible=True,
        side_effect_class="none",
        handler=lambda p, db: canvas_adapter.fetch_canvas_grades_detail(db, p["course_id"]),
    ),
    "drive.create_document": ToolDefinition(
        id="drive.create_document",
        name="Create Google Drive Document",
        description="Create a new Google Doc/text document in Google Drive. WHEN: user explicitly asks to create a new Drive document. NOT: for local notes use notes.write; for appending to an existing doc use drive.append_to_document. Params: title, content, mime_type. Returns: {created, file_id, name, web_view_link}. Protected.",
        permission_level="approval_required",
        input_model=DriveCreateDocInput,
        output_schema={"created": "bool", "file_id": "str"},
        auth_requirement="google_drive",
        timeout_seconds=20,
        retry_eligible=False,
        side_effect_class="external_write",
        handler=lambda p, db: drive_adapter.create_drive_document(p),
    ),
    "drive.append_to_document": ToolDefinition(
        id="drive.append_to_document",
        name="Append to Google Drive Document",
        description="Append text to an existing Google Drive document. WHEN: user asks to add notes to an existing Drive doc (get file_id from drive.search_files). NOT: for creating a new doc use drive.create_document. Params: file_id, content. Returns: {appended, file_id, bytes_written}. Protected.",
        permission_level="approval_required",
        input_model=DriveAppendDocInput,
        output_schema={"appended": "bool", "file_id": "str"},
        auth_requirement="google_drive",
        timeout_seconds=20,
        retry_eligible=False,
        side_effect_class="external_write",
        handler=lambda p, db: drive_adapter.append_to_document(p) if hasattr(drive_adapter, "append_to_document") else drive_adapter.append_to_drive_document(p),
    ),
    "tools.undo_last": ToolDefinition(
        id="tools.undo_last",
        name="Undo Last Reversible Write Action",
        description="Revert the most recent reversible write tool action (e.g. delete a just-created calendar event or move a renamed file back). WHEN: user asks to undo the last action. NOT: cannot undo destructive deletes or sent emails. Params: none. Returns: {undone, reverted_tool_id, inverse_result}. Protected.",
        permission_level="approval_required",
        input_model=EmptyInput,
        output_schema={"undone": "bool", "reverted_tool_id": "str"},
        timeout_seconds=20,
        retry_eligible=False,
        side_effect_class="external_write",
        handler=_h_tools_undo_last,
    ),
    "automation.propose": ToolDefinition(
        id="automation.propose",
        name="Propose Scheduled Automation",
        description="Create a pending_approval ScheduledTask for user review in Automations. WHEN: user asks to set up a recurring or scheduled automation/briefing/monitor. NOT: for quick spoken countdown timers use timers.set. Params: name, schedule_type, cron_expression|run_at_iso|interval_seconds, routine_key, natural_language_summary. Returns: {proposed, task_id, approval_status}.",
        permission_level="managed",
        input_model=AutomationProposeInput,
        output_schema={"proposed": "bool", "task_id": "str", "approval_status": "str"},
        timeout_seconds=10,
        retry_eligible=False,
        side_effect_class="local_write",
        handler=_h_automation_propose,
    ),
    "notes.search": ToolDefinition(
        id="notes.search",
        name="Search Local Notes",
        description="Search markdown notes stored in C:\\Baymax\\data\\notes. WHEN: user asks about local markdown notes. NOT: for long-term personal facts use memory.search; for arbitrary workspace files use files.search. Params: query (optional). Returns: {count, notes}.",
        permission_level="read_only",
        input_model=NotesSearchInput,
        output_schema={"count": "int", "notes": "list"},
        side_effect_class="none",
        handler=lambda p, db: _read_local_notes(p),
    ),
    "notes.write": ToolDefinition(
        id="notes.write",
        name="Create or Update Local Note",
        description="Write or overwrite a markdown note in C:\\Baymax\\data\\notes. WHEN: user asks to save a markdown note locally. NOT: for Google Docs use drive.create_document; for workspace source files use files.write_or_edit. Params: filename, content. Returns: {saved, filename, bytes_written}.",
        permission_level="approval_required",
        input_model=NotesWriteInput,
        output_schema={"saved": "bool", "filename": "str"},
        side_effect_class="local_write",
        retry_eligible=False,
        handler=lambda p, db: _write_local_note(p),
    ),
    "notes.delete": ToolDefinition(
        id="notes.delete",
        name="Delete Local Note",
        description="Delete a markdown note from C:\\Baymax\\data\\notes (requires approval).",
        permission_level="approval_required",
        input_model=NotesDeleteInput,
        output_schema={"deleted": "bool", "filename": "str"},
        side_effect_class="local_write",
        retry_eligible=False,
        handler=lambda p, db: _delete_local_note(p),
    ),
    # Canvas LMS (Level 1 read-only)
    "canvas.list_courses": ToolDefinition(
        id="canvas.list_courses",
        name="List Canvas Courses",
        description="Retrieve active Canvas LMS courses and grades where authorized.",
        permission_level="read_only",
        input_model=CanvasCoursesInput,
        output_schema={"count": "int", "courses": "list"},
        auth_requirement="canvas_lms",
        handler=_h_canvas_courses,
    ),
    "canvas.list_assignments": ToolDefinition(
        id="canvas.list_assignments",
        name="List Canvas Assignments",
        description="Retrieve Canvas assignments, due dates, and submission statuses.",
        permission_level="read_only",
        input_model=CanvasAssignmentsInput,
        output_schema={"count": "int", "assignments": "list"},
        auth_requirement="canvas_lms",
        handler=_h_canvas_assignments,
    ),
    "canvas.list_announcements": ToolDefinition(
        id="canvas.list_announcements",
        name="List Canvas Announcements",
        description="Retrieve recent course announcements from Canvas LMS.",
        permission_level="read_only",
        input_model=CanvasAnnouncementsInput,
        output_schema={"count": "int", "announcements": "list"},
        auth_requirement="canvas_lms",
        handler=_h_canvas_announcements,
    ),
    "canvas.academic_overview": ToolDefinition(
        id="canvas.academic_overview",
        name="Canvas Academic Overview & Diff",
        description="Synchronize Canvas courses, assignments, overdue items, and announcements.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"courses": "list", "upcoming_assignments": "list", "overdue_assignments": "list"},
        auth_requirement="canvas_lms",
        timeout_seconds=25,
        handler=_h_canvas_overview,
    ),
    # Google Calendar
    "calendar.list_calendars": ToolDefinition(
        id="calendar.list_calendars",
        name="List Google Calendars",
        description="List authorized Google Calendars.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"count": "int", "calendars": "list"},
        auth_requirement="google_calendar",
        handler=_h_cal_list_cals,
    ),
    "calendar.list_events": ToolDefinition(
        id="calendar.list_events",
        name="List Calendar Events",
        description="Retrieve upcoming Google Calendar events in local timezone. WHEN: user asks about their schedule or before moving/updating an event. NOT: for free time slots use calendar.find_free_slots. Params: calendar_id (default 'primary'), days_ahead (default 7), query, max_results (default 30). Returns: {count, events}.",
        permission_level="read_only",
        input_model=CalendarEventsInput,
        output_schema={"count": "int", "events": "list"},
        auth_requirement="google_calendar",
        handler=_h_cal_list_events,
    ),
    "calendar.find_free_slots": ToolDefinition(
        id="calendar.find_free_slots",
        name="Find Calendar Availability",
        description="Find free time slots and detect schedule conflicts.",
        permission_level="read_only",
        input_model=CalendarFreeSlotsInput,
        output_schema={"free_slots": "list", "conflicts": "list"},
        auth_requirement="google_calendar",
        handler=_h_cal_free_slots,
    ),
    "calendar.create_event": ToolDefinition(
        id="calendar.create_event",
        name="Create Google Calendar Event",
        description="Create a new Google Calendar event. WHEN: user asks to schedule an event (call system.get_time first for relative dates). NOT: for quick spoken countdowns use timers.set. Params: title, start_iso, end_iso, calendar_id ('primary'), location, attendees. Returns: {created, event_id}. Protected.",
        permission_level="approval_required",
        input_model=CalendarCreateEventInput,
        output_schema={"created": "bool", "event_id": "str"},
        auth_requirement="google_calendar",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: calendar_adapter.create_calendar_event(p),
    ),
    "calendar.update_event": ToolDefinition(
        id="calendar.update_event",
        name="Update Google Calendar Event",
        description="Modify an existing Google Calendar event (requires explicit user approval).",
        permission_level="approval_required",
        input_model=CalendarUpdateEventInput,
        output_schema={"updated": "bool", "event_id": "str"},
        auth_requirement="google_calendar",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: calendar_adapter.update_calendar_event(p),
    ),
    "calendar.delete_event": ToolDefinition(
        id="calendar.delete_event",
        name="Cancel Google Calendar Event",
        description="Cancel/delete an existing Google Calendar event (requires explicit user approval).",
        permission_level="approval_required",
        input_model=CalendarDeleteEventInput,
        output_schema={"cancelled": "bool", "event_id": "str"},
        auth_requirement="google_calendar",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: calendar_adapter.delete_calendar_event(p),
    ),
    # Gmail
    "gmail.search_messages": ToolDefinition(
        id="gmail.search_messages",
        name="Search Gmail Messages",
        description="Search authorized Gmail inbox metadata and snippets. WHEN: user asks to find emails. NOT: call gmail.get_message once you have a message_id for full text. Params: query, max_results (default 10). Returns: {count, messages}.",
        permission_level="read_only",
        input_model=GmailSearchInput,
        output_schema={"count": "int", "messages": "list"},
        auth_requirement="gmail",
        handler=_h_gmail_search,
    ),
    "gmail.get_message": ToolDefinition(
        id="gmail.get_message",
        name="Read Gmail Message",
        description="Read an authorized Gmail message safely.",
        permission_level="read_only",
        input_model=GmailMessageInput,
        output_schema={"id": "str", "subject": "str", "body_untrusted": "str"},
        auth_requirement="gmail",
        handler=_h_gmail_get,
    ),
    "gmail.get_thread": ToolDefinition(
        id="gmail.get_thread",
        name="Read Gmail Thread",
        description="Read an authorized Gmail conversation thread.",
        permission_level="read_only",
        input_model=GmailThreadInput,
        output_schema={"thread_id": "str", "messages": "list"},
        auth_requirement="gmail",
        handler=_h_gmail_thread,
    ),
    "gmail.create_draft": ToolDefinition(
        id="gmail.create_draft",
        name="Create Gmail Draft",
        description="Create an email draft in Gmail (requires explicit user approval; specify account when multiple Google accounts are connected).",
        permission_level="approval_required",
        input_model=GmailDraftOrSendInput,
        output_schema={"draft_created": "bool", "draft_id": "str"},
        auth_requirement="gmail",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: gmail_adapter.create_gmail_draft(p),
    ),
    "gmail.modify_message": ToolDefinition(
        id="gmail.modify_message",
        name="Modify Gmail Message Labels",
        description="Add/remove labels, archive, or mark a Gmail message as read. WHEN: user asks to archive, star, label, or mark an email read. Params: message_id, add_labels, remove_labels, archive, mark_read, account. Returns: {modified, message_id, label_ids}.",
        permission_level="managed",
        input_model=GmailModifyInput,
        output_schema={"modified": "bool", "message_id": "str"},
        auth_requirement="gmail",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: gmail_adapter.modify_message(
            p["message_id"],
            add_labels=p.get("add_labels"),
            remove_labels=p.get("remove_labels"),
            archive=bool(p.get("archive", False)),
            mark_read=bool(p.get("mark_read", False)),
            account=p.get("account"),
        ),
    ),
    "gmail.extract_attachment_text": ToolDefinition(
        id="gmail.extract_attachment_text",
        name="Extract Gmail Attachment Text",
        description="Read text from PDF, DOCX, or plain-text attachments on a Gmail message. WHEN: user asks what is inside an emailed PDF or Word document. Params: message_id, filename_filter, account. Returns: {message_id, attachments}. Untrusted content.",
        permission_level="read_only",
        input_model=GmailAttachmentInput,
        output_schema={"message_id": "str", "attachments": "list"},
        auth_requirement="gmail",
        timeout_seconds=25,
        handler=lambda p, db: gmail_adapter.extract_attachment_text(
            p["message_id"], filename_filter=p.get("filename_filter"), account=p.get("account")
        ),
    ),
    "notion.search": ToolDefinition(
        id="notion.search",
        name="Search Notion",
        description="Search Notion pages and databases by title. WHEN: user asks to find notes, docs, or trackers in Notion. Params: query, filter_type ('page'|'database'), max_results. Returns: {count, results}.",
        permission_level="read_only",
        input_model=NotionSearchInput,
        output_schema={"count": "int", "results": "list"},
        handler=lambda p, db: __import__("backend.integrations.adapters.notion", fromlist=["search_notion"]).search_notion(
            query=p.get("query", ""), filter_type=p.get("filter_type"), max_results=p.get("max_results", 10)
        ),
    ),
    "notion.read_page": ToolDefinition(
        id="notion.read_page",
        name="Read Notion Page",
        description="Read the text blocks of a Notion page by ID. WHEN: user asks to read or summarize a specific Notion page. Params: page_id. Returns: {id, title, content_untrusted}.",
        permission_level="read_only",
        input_model=NotionReadPageInput,
        output_schema={"id": "str", "title": "str", "content_untrusted": "str"},
        handler=lambda p, db: __import__("backend.integrations.adapters.notion", fromlist=["read_notion_page"]).read_notion_page(
            p["page_id"]
        ),
    ),
    "notion.create_page": ToolDefinition(
        id="notion.create_page",
        name="Create Notion Page or Database Row",
        description="Create a new Notion page or database row (requires explicit user approval). Params: parent_id, title, content, parent_type ('page_id'|'database_id'). Returns: {created, id, url}.",
        permission_level="approval_required",
        input_model=NotionCreatePageInput,
        output_schema={"created": "bool", "id": "str"},
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: __import__("backend.integrations.adapters.notion", fromlist=["create_notion_page"]).create_notion_page(
            parent_id=p["parent_id"], title=p["title"], content=p.get("content", ""), parent_type=p.get("parent_type", "page_id")
        ),
    ),
    "notion.append_blocks": ToolDefinition(
        id="notion.append_blocks",
        name="Append to Notion Page",
        description="Append paragraph text blocks to an existing Notion page (requires explicit user approval). Params: page_id, text. Returns: {appended, page_id, blocks_added}.",
        permission_level="approval_required",
        input_model=NotionAppendInput,
        output_schema={"appended": "bool", "page_id": "str"},
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: __import__("backend.integrations.adapters.notion", fromlist=["append_notion_blocks"]).append_notion_blocks(
            page_id=p["page_id"], text=p["text"]
        ),
    ),
    "canvas.course_digest": ToolDefinition(
        id="canvas.course_digest",
        name="Build Canvas Course Digest",
        description="Combine a Canvas course's syllabus dates, upcoming assignments, and merged free calendar slots into a structured study plan. WHEN: user asks for a study plan or full digest for a specific course. Params: course_id, days_ahead (default 7). Returns: {course_name, syllabus_dates, upcoming_assignments, study_plan}.",
        permission_level="read_only",
        input_model=CanvasCourseDigestInput,
        output_schema={"course_id": "int", "study_plan": "list"},
        auth_requirement="canvas_lms",
        timeout_seconds=25,
        handler=lambda p, db: canvas_adapter.build_course_digest(
            db, int(p["course_id"]), days_ahead=int(p.get("days_ahead", 7))
        ),
    ),
    "gmail.send_message": ToolDefinition(
        id="gmail.send_message",
        name="Send Gmail Message",
        description="Send an email via Gmail (requires explicit operation-specific approval).",
        permission_level="approval_required",
        input_model=GmailDraftOrSendInput,
        output_schema={"sent": "bool", "message_id": "str"},
        auth_requirement="gmail",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: gmail_adapter.send_gmail_message(p),
    ),
    "gmail.send_draft": ToolDefinition(
        id="gmail.send_draft",
        name="Send Gmail Message",
        description="Send an email via Gmail (requires explicit user approval).",
        permission_level="approval_required",
        input_model=GmailDraftOrSendInput,
        output_schema={"sent": "bool", "message_id": "str"},
        auth_requirement="gmail",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: gmail_adapter.send_gmail_message(p),
    ),
    # Google Drive
    "drive.search_files": ToolDefinition(
        id="drive.search_files",
        name="Search Google Drive Files",
        description="Search authorized Google Drive files by name or content.",
        permission_level="read_only",
        input_model=DriveSearchInput,
        output_schema={"count": "int", "files": "list"},
        auth_requirement="google_drive",
        handler=_h_drive_search,
    ),
    "drive.read_document": ToolDefinition(
        id="drive.read_document",
        name="Read Google Drive Document",
        description="Extract text from supported Drive docs (Docs, Sheets, PDF, Text, Markdown).",
        permission_level="read_only",
        input_model=DriveReadInput,
        output_schema={"id": "str", "name": "str", "content_untrusted": "str"},
        auth_requirement="google_drive",
        timeout_seconds=25,
        handler=_h_drive_read,
    ),
    "drive.move_or_rename_file": ToolDefinition(
        id="drive.move_or_rename_file",
        name="Modify Google Drive File",
        description="Rename or move an authorized Google Drive file (requires explicit user approval).",
        permission_level="approval_required",
        input_model=DriveMoveRenameInput,
        output_schema={"updated": "bool", "id": "str"},
        auth_requirement="google_drive",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: drive_adapter.rename_or_move_drive_file(p),
    ),
    # Level 3 Restricted Operations
    "system.shell_exec": ToolDefinition(
        id="system.shell_exec",
        name="Execute Arbitrary Shell Command",
        description="Restricted system command execution — blocked by security policy.",
        permission_level="restricted",
        input_model=RestrictedInput,
        output_schema={},
        side_effect_class="restricted",
        retry_eligible=False,
        handler=None,
    ),
    "system.eval_python": ToolDefinition(
        id="system.eval_python",
        name="Execute Arbitrary Python Code",
        description="Restricted code evaluation — blocked by security policy.",
        permission_level="restricted",
        input_model=RestrictedInput,
        output_schema={},
        side_effect_class="restricted",
        retry_eligible=False,
        handler=None,
    ),
    # Windows System & Computer Control Tools
    "windows.system_metrics": ToolDefinition(
        id="windows.system_metrics",
        name="Read Host System Telemetry",
        description="Read real-time host CPU, per-core load, RAM, GPU, disk, network, and Baymax process metrics. WHEN: user asks about PC performance, CPU, RAM, or disk. NOT: for Minecraft-specific TPS/lag use minecraft.diagnose. Params: none. Returns: {cpu_usage_percent, ram_usage_percent, gpu, disk, top_processes}.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"cpu_usage_percent": "float", "ram_usage_percent": "float"},
        handler=lambda p, db: get_system_metrics(include_processes=True),
    ),
    "windows.list_windows": ToolDefinition(
        id="windows.list_windows",
        name="List Visible Desktop Windows",
        description="Enumerate visible Windows application titles, PIDs, and coordinates.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"windows": "list"},
        handler=lambda p, db: {"windows": desktop_ctrl.list_windows(40)},
    ),
    "windows.control_window": ToolDefinition(
        id="windows.control_window",
        name="Manage Application Window",
        description="Focus, minimize, maximize, restore, or reposition a visible desktop window.",
        permission_level="managed",
        input_model=WindowControlInput,
        output_schema={"ok": "bool"},
        side_effect_class="local_ui",
        handler=lambda p, db: desktop_ctrl.control_window(**p),
    ),
    "windows.desktop_action": ToolDefinition(
        id="windows.desktop_action",
        name="Desktop GUI Control & Screenshot",
        description="Capture scaled desktop screenshots or perform scaled mouse clicks, scrolls, typing, and keystrokes. WHEN: ONLY when visual desktop GUI interaction is genuinely required and no structured tool exists. NOT: prefer files.*, browser.*, audio.set_volume, media.play_pause, or windows.control_window first. Params: action, coordinate, text, key, monitor_index (default 1). Returns: {action, ...}.",
        permission_level="managed",
        input_model=DesktopActionInput,
        output_schema={"action": "str"},
        side_effect_class="local_ui",
        timeout_seconds=15,
        handler=lambda p, db: desktop_ctrl.execute_computer_action(p["action"], p),
    ),
    "windows.list_processes": ToolDefinition(
        id="windows.list_processes",
        name="Inspect Running Processes",
        description="List running Windows processes sorted by memory consumption.",
        permission_level="read_only",
        input_model=ProcessListInput,
        output_schema={"processes": "list"},
        handler=lambda p, db: {"processes": win_ctrl.list_processes(p["filter_name"], p["limit"])},
    ),
    "windows.launch_app": ToolDefinition(
        id="windows.launch_app",
        name="Open Approved Application",
        description="Launch an approved Windows application (notepad, calculator, explorer, terminal, vscode, chrome, edge).",
        permission_level="read_only",
        input_model=LaunchAppInput,
        output_schema={"launched": "bool", "pid": "int"},
        side_effect_class="local_launch",
        handler=lambda p, db: win_ctrl.launch_application(p["app_name"], p.get("arguments")),
    ),
    "windows.terminate_process": ToolDefinition(
        id="windows.terminate_process",
        name="Terminate Running Process",
        description="Stop a running process by PID (Protected: requires explicit user confirmation).",
        permission_level="approval_required",
        input_model=TerminateProcessInput,
        output_schema={"terminated": "bool"},
        side_effect_class="process_control",
        retry_eligible=False,
        handler=lambda p, db: win_ctrl.terminate_process(p["pid"]),
    ),
    "windows.run_command": ToolDefinition(
        id="windows.run_command",
        name="Execute Controlled Shell/Python Command",
        description="Run PowerShell, CMD, or Python inside approved directories. WHEN: structured file/system tools cannot accomplish a task. NOT: for math/unit conversion use utils.calculate; for reading files use files.read. Destructive commands require Protected approval. Params: shell_type (default 'powershell'), command, working_dir, timeout_seconds (default 20). Returns: {returncode, stdout, stderr}.",
        permission_level="managed",
        input_model=WindowsRunCommandInput,
        output_schema={"returncode": "int", "stdout": "str", "stderr": "str"},
        timeout_seconds=45,
        side_effect_class="local_command",
        retry_eligible=False,
        handler=lambda p, db: win_ctrl.execute_shell_command(
            db, p["shell_type"], p["command"], p.get("working_dir"), p["timeout_seconds"]
        ),
    ),
    # Safe Approved File Management
    "files.search": ToolDefinition(
        id="files.search",
        name="Search Approved Files & Folders",
        description="Search files and directories inside user-approved directories.",
        permission_level="read_only",
        input_model=FileSearchInput,
        output_schema={"files": "list"},
        handler=lambda p, db: {"files": win_ctrl.search_files(db, p["root_path"], p["pattern"], p["max_results"])},
    ),
    "files.search_contents": ToolDefinition(
        id="files.search_contents",
        name="Search Approved File Contents",
        description="Search text across files inside user-approved directories.",
        permission_level="read_only",
        input_model=FileContentSearchInput,
        output_schema={"matches": "list"},
        handler=lambda p, db: {"matches": win_ctrl.search_file_contents(db, p["root_path"], p["query"], p["file_glob"], p["max_matches"])},
    ),
    "files.read": ToolDefinition(
        id="files.read",
        name="Read Approved File",
        description="Read text lines from a file inside user-approved directories. WHEN: inspecting a specific known file path. NOT: for finding files by name use files.search; for earlier chat attachments use conversations.read_attachment. Params: path, start_line (default 1), max_lines (default 200). Returns: {path, content}.",
        permission_level="read_only",
        input_model=FileReadInput,
        output_schema={"path": "str", "content": "str"},
        handler=lambda p, db: win_ctrl.read_file_safe(db, p["path"], p["start_line"], p["max_lines"]),
    ),
    "files.metadata": ToolDefinition(
        id="files.metadata",
        name="Inspect File Metadata",
        description="Read file size and modification timestamp inside approved directories.",
        permission_level="read_only",
        input_model=FilePathInput,
        output_schema={"path": "str", "size_bytes": "int"},
        handler=lambda p, db: win_ctrl.get_file_metadata(db, p["path"]),
    ),
    "files.write_or_edit": ToolDefinition(
        id="files.write_or_edit",
        name="Create or Edit File (Approved Dir)",
        description="Create or modify a file inside user-approved directories.",
        permission_level="managed",
        input_model=FileWriteOrEditInput,
        output_schema={"saved": "bool", "path": "str"},
        side_effect_class="local_write",
        handler=lambda p, db: win_ctrl.write_or_edit_file_safe(db, p["path"], p["content"], p["mode"], p.get("target_text")),
    ),
    "files.move_or_rename": ToolDefinition(
        id="files.move_or_rename",
        name="Move or Rename File (Approved Dir)",
        description="Move or rename a file/folder inside user-approved directories.",
        permission_level="managed",
        input_model=FileMoveInput,
        output_schema={"moved": "bool"},
        side_effect_class="local_write",
        handler=lambda p, db: win_ctrl.move_or_rename_path_safe(db, p["src"], p["dst"]),
    ),
    "files.recycle": ToolDefinition(
        id="files.recycle",
        name="Move File to Recycle Bin",
        description="Reversibly move a file/folder in an approved directory to Windows Recycle Bin (Protected: requires approval).",
        permission_level="approval_required",
        input_model=FilePathInput,
        output_schema={"recycled": "bool"},
        side_effect_class="destructive_write",
        retry_eligible=False,
        handler=lambda p, db: win_ctrl.move_to_recycle_bin(db, p["path"]),
    ),
    # Playwright Browser Automation
    "browser.open_url": ToolDefinition(
        id="browser.open_url",
        name="Open Webpage (Playwright)",
        description="Navigate the dedicated automation browser to a URL and read visible text.",
        permission_level="read_only",
        input_model=BrowserUrlInput,
        output_schema={"url": "str", "title": "str"},
        timeout_seconds=30,
        handler=lambda p, db: browser_ctrl.browser_service.open_url(p["url"]),
    ),
    "browser.read_dom": ToolDefinition(
        id="browser.read_dom",
        name="Read Browser Page DOM & Controls",
        description="Extract links, buttons, inputs, and readable text from the open automation browser page.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"url": "str", "text": "str"},
        handler=lambda p, db: browser_ctrl.browser_service.extract_dom_summary(),
    ),
    "browser.fill_field": ToolDefinition(
        id="browser.fill_field",
        name="Fill Browser Form Field",
        description="Type a value into a form input on the active automation webpage.",
        permission_level="managed",
        input_model=BrowserFillInput,
        output_schema={"filled": "str"},
        side_effect_class="browser_input",
        handler=lambda p, db: browser_ctrl.browser_service.fill_field(p["selector"], p["value"]),
    ),
    "browser.click": ToolDefinition(
        id="browser.click",
        name="Click Browser Element",
        description="Click a button or link in the automation browser. Form submissions/sensitive clicks require approval.",
        permission_level="managed",
        input_model=BrowserClickInput,
        output_schema={"clicked": "str"},
        side_effect_class="browser_click",
        handler=lambda p, db: browser_ctrl.browser_service.click_element(p["selector_or_text"]),
    ),
    "browser.screenshot": ToolDefinition(
        id="browser.screenshot",
        name="Capture Browser Screenshot",
        description="Capture a screenshot of the active Playwright browser page.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"url": "str"},
        handler=lambda p, db: browser_ctrl.browser_service.screenshot_page(),
    ),
    # Minecraft Server Monitoring, Diagnostics & Management
    "minecraft.diagnose": ToolDefinition(
        id="minecraft.diagnose",
        name="Diagnose Minecraft & Host Performance",
        description="Correlate host CPU/RAM, Minecraft TPS/MSPT/JVM telemetry, crash reports, and latest.log warnings/errors. WHEN: user asks why Minecraft is lagging, crashing, or overloaded. NOT: for raw recent log lines use minecraft.read_logs. Params: none. Returns: {findings, error_count, telemetry}.",
        permission_level="read_only",
        input_model=EmptyInput,
        output_schema={"findings": "list", "error_count": "int"},
        handler=lambda p, db: mc_diag.diagnose_minecraft_performance(db),
    ),
    "minecraft.read_logs": ToolDefinition(
        id="minecraft.read_logs",
        name="Inspect Minecraft Server Telemetry & Logs",
        description="Read real Minecraft status, online players, JVM memory, overload warnings, and recent logs.",
        permission_level="read_only",
        input_model=MinecraftLogsInput,
        output_schema={"online": "bool", "logs": "list"},
        handler=lambda p, db: collect_minecraft_telemetry(db, include_logs=True),
    ),
    "minecraft.run_command": ToolDefinition(
        id="minecraft.run_command",
        name="Run Minecraft Console Command",
        description="Execute an RCON command when RCON & command permissions are enabled. Mutating commands require approval.",
        permission_level="managed",
        input_model=MinecraftCommandInput,
        output_schema={"command": "str", "output": "str"},
        side_effect_class="minecraft_command",
        retry_eligible=False,
        handler=lambda p, db: run_minecraft_command(db, p["command"]),
    ),
    "minecraft.control_server": ToolDefinition(
        id="minecraft.control_server",
        name="Start / Stop / Restart Minecraft Server",
        description="Manage Minecraft server process lifecycle (Protected: requires explicit confirmation).",
        permission_level="approval_required",
        input_model=MinecraftControlInput,
        output_schema={"action": "str", "status": "str"},
        side_effect_class="service_lifecycle",
        retry_eligible=False,
        handler=lambda p, db: control_minecraft_server(db, p["action"], confirm=True),
    ),
}


_TOOL_CACHE_TTL_S = 15.0
_INTEGRATION_STATUS_CACHE: Dict[str, Any] = {"ts": 0.0, "statuses": {}}
_EXPORTED_TOOLS_CACHE: Dict[tuple, tuple[float, List[Dict[str, Any]], Dict[str, str]]] = {}
_EXTERNAL_TOOL_SOURCES: Dict[str, List[str]] = {}
_EXTERNAL_TOOL_SCHEMAS: Dict[str, Dict[str, Any]] = {}


def invalidate_tool_schema_cache() -> None:
    """Invalidate cached integration statuses and exported OpenAI tool schemas."""
    _INTEGRATION_STATUS_CACHE["ts"] = 0.0
    _INTEGRATION_STATUS_CACHE["statuses"] = {}
    _EXPORTED_TOOLS_CACHE.clear()


def unregister_external_tools(source_id: str) -> int:
    """Remove all dynamically registered tools belonging to `source_id` (e.g. `module:discord`)."""
    tids = _EXTERNAL_TOOL_SOURCES.pop(source_id, [])
    for tid in tids:
        TOOL_REGISTRY.pop(tid, None)
        _EXTERNAL_TOOL_SCHEMAS.pop(tid, None)
    invalidate_tool_schema_cache()
    return len(tids)


def register_external_tools(source_id: str, specs: List[Dict[str, Any]]) -> List[str]:
    """Dynamically register external module tools into TOOL_REGISTRY under `source_id`."""
    unregister_external_tools(source_id)
    registered: List[str] = []
    for sp in specs:
        tid = str(sp["id"])
        perm = str(sp.get("permission_level") or "approval_required")
        sec = str(sp.get("side_effect_class") or "none")
        if sec == "external_write":
            perm = "approval_required"
        TOOL_REGISTRY[tid] = ToolDefinition(
            id=tid,
            name=str(sp.get("name") or tid),
            description=str(sp.get("description") or ""),
            permission_level=perm,
            input_model=sp["input_model"],
            output_schema=sp.get("output_schema") or {},
            auth_requirement=str(sp.get("auth_requirement") or source_id),
            side_effect_class=sec,
            timeout_seconds=int(sp.get("timeout_seconds") or 15),
            retry_eligible=False,
            handler=sp["handler"],
        )
        if sp.get("parameters_schema"):
            _EXTERNAL_TOOL_SCHEMAS[tid] = sp["parameters_schema"]
        registered.append(tid)
    _EXTERNAL_TOOL_SOURCES[source_id] = registered
    invalidate_tool_schema_cache()
    return registered


@event.listens_for(IntegrationConfig, "after_insert")
@event.listens_for(IntegrationConfig, "after_update")
@event.listens_for(IntegrationConfig, "after_delete")
def _on_integration_config_mutated(_mapper, _connection, _target) -> None:
    invalidate_tool_schema_cache()


def get_cached_integration_statuses(db: Session) -> Dict[str, str]:
    """Return {integration_id: status} from a short-TTL in-memory cache."""
    now = time.monotonic()
    if (now - _INTEGRATION_STATUS_CACHE["ts"]) < _TOOL_CACHE_TTL_S and _INTEGRATION_STATUS_CACHE["ts"] > 0:
        return dict(_INTEGRATION_STATUS_CACHE["statuses"])
    rows = db.query(IntegrationConfig.id, IntegrationConfig.status).all()
    statuses = {str(r[0]): str(r[1]) for r in rows}
    _INTEGRATION_STATUS_CACHE["ts"] = now
    _INTEGRATION_STATUS_CACHE["statuses"] = statuses
    return dict(statuses)


def _managed_require_approval(db: Session) -> bool:
    return bool(get_cached_setting(db, "managed_require_approval", False))


def resolve_permission_tier(tool: ToolDefinition, params: Dict[str, Any], db: Session) -> str:
    """Resolve 3-tier execution policy: automatic | managed | protected | restricted."""
    if tool.permission_level == "restricted":
        return "restricted"
    if tool.permission_level == "read_only":
        return "automatic"
    if tool.permission_level == "approval_required":
        return "protected"

    # Dynamic inspection for 'managed' tools
    if tool.id == "windows.desktop_action":
        act = str(params.get("action") or "").strip().lower()
        return "automatic" if act in ("screenshot", "zoom", "wait") else "managed"
    if tool.id == "windows.run_command":
        return win_ctrl.classify_shell_command(params.get("command", ""), params.get("shell_type", "powershell"))
    if tool.id == "browser.click":
        target = str(params.get("selector_or_text") or "").lower()
        if params.get("require_confirmation") or any(
            kw in target for kw in ("submit", "send", "purchase", "buy", "pay", "checkout", "post", "publish", "delete", "confirm")
        ):
            return "protected"
        return "managed"
    if tool.id == "minecraft.run_command":
        cmd = str(params.get("command") or "").strip().lower().lstrip("/")
        if cmd in ("list", "tps", "spark tps", "spark health", "forge tps", "neoforge tps", "seed"):
            return "automatic"
        if any(cmd.startswith(d) for d in ("stop", "ban", "kick", "op ", "deop ", "save-off", "kill ")):
            return "protected"
        return "managed"

    return "managed"


def trigger_emergency_stop(db: Optional[Session] = None, reason: str = "User triggered Emergency STOP") -> Dict[str, Any]:
    EMERGENCY_STOP_STATE["active"] = True
    EMERGENCY_STOP_STATE["triggered_at"] = utc_now().isoformat()
    EMERGENCY_STOP_STATE["reason"] = reason
    if db is not None:
        pending = db.query(ToolActionApproval).filter(ToolActionApproval.status == "pending").all()
        for row in pending:
            row.status = "cancelled"
            row.permission_decision = "emergency_stop"
            row.decided_at = utc_now()
        db.commit()
        log_activity("tool", "Emergency STOP activated", details=reason, severity="warning", status="cancelled", db=db)
    try:
        loop = asyncio.get_running_loop()
        from backend.modules.supervisor import module_supervisor

        loop.create_task(module_supervisor.pause_all_modules())
    except RuntimeError:
        pass
    return dict(EMERGENCY_STOP_STATE)


def clear_emergency_stop(db: Optional[Session] = None) -> Dict[str, Any]:
    EMERGENCY_STOP_STATE["active"] = False
    EMERGENCY_STOP_STATE["triggered_at"] = None
    EMERGENCY_STOP_STATE["reason"] = ""
    if db is not None:
        log_activity("tool", "Emergency STOP cleared — tools resumed", severity="info", status="completed", db=db)
    return dict(EMERGENCY_STOP_STATE)


def export_openai_tools(db: Session, include_computer_use: bool = True) -> tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Export registered Baymax tools into a deterministic, cache-friendly OpenAI function list.

    Core tools are ordered first, optional integration tools next, and `windows.desktop_action` last
    so prompt-cache prefixes remain identical across turns.
    """
    statuses = get_cached_integration_statuses(db)
    connected_key = tuple(
        sorted(k for k, v in statuses.items() if v in ("connected", "limited_permissions"))
    )
    from backend.modules.supervisor import module_supervisor

    healthy_modules = tuple(
        sorted(
            mid
            for mid in _EXTERNAL_TOOL_SOURCES
            if mid.startswith("module:") and module_supervisor.is_module_healthy(mid.split(":", 1)[1])
        )
    )
    cache_key = (bool(include_computer_use), connected_key, healthy_modules)
    now = time.monotonic()
    cached = _EXPORTED_TOOLS_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _TOOL_CACHE_TTL_S:
        return list(cached[1]), dict(cached[2])

    schemas: List[Dict[str, Any]] = []
    name_to_id: Dict[str, str] = {}

    def _sort_key(item: tuple[str, ToolDefinition]) -> tuple[int, str]:
        tid, tdef = item
        if tid == "windows.desktop_action":
            return (2, tid)  # Always last
        if tdef.auth_requirement is not None:
            return (1, tid)  # Optional integration tools after core tools
        return (0, tid)      # Core always-available tools first

    for tool_id, tool in sorted(TOOL_REGISTRY.items(), key=_sort_key):
        if tool.permission_level == "restricted":
            continue
        if tool_id == "windows.desktop_action" and not include_computer_use:
            continue
        if tool.auth_requirement is not None:
            if tool.auth_requirement.startswith("module:"):
                mod_id = tool.auth_requirement.split(":", 1)[1]
                if not module_supervisor.is_module_healthy(mod_id):
                    continue
            elif statuses.get(tool.auth_requirement) not in ("connected", "limited_permissions"):
                continue

        safe_name = tool_id.replace(".", "__")[:64]
        name_to_id[safe_name] = tool_id
        json_schema = _EXTERNAL_TOOL_SCHEMAS.get(tool_id) or tool.input_model.model_json_schema()
        tier_note = (
            "Automatic"
            if tool.permission_level == "read_only"
            else ("Protected (requires user confirmation)" if tool.permission_level == "approval_required" else "Managed")
        )
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": safe_name,
                    "description": f"[{tier_note}] {tool.description}",
                    "parameters": {
                        "type": "object",
                        "properties": json_schema.get("properties", {}),
                        "required": json_schema.get("required", []),
                    },
                },
            }
        )

    _EXPORTED_TOOLS_CACHE[cache_key] = (now, list(schemas), dict(name_to_id))
    return schemas, name_to_id


def _hash_parameters(params: Dict[str, Any]) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _external_tools_enabled(db: Session) -> bool:
    return bool(get_cached_setting(db, "external_tools_enabled", True))


def _get_approval_ttl_minutes(db: Session) -> int:
    try:
        return max(1, min(120, int(get_cached_setting(db, "approval_expiration_minutes", 15))))
    except Exception:
        return 15


def list_registered_tools() -> List[Dict[str, Any]]:
    def _tier(t: ToolDefinition) -> str:
        if t.permission_level == "read_only":
            return "automatic"
        if t.permission_level == "approval_required":
            return "protected"
        if t.permission_level == "restricted":
            return "restricted"
        return "managed"

    return [
        {
            "id": t.id,
            "name": t.name,
            "description": t.description,
            "permission_level": t.permission_level,
            "permission_tier": _tier(t),
            "auth_requirement": t.auth_requirement,
            "side_effect_class": t.side_effect_class,
            "timeout_seconds": t.timeout_seconds,
            "retry_eligible": t.retry_eligible,
            "parameters_schema": t.input_model.model_json_schema().get("properties", {}),
            "output_schema": t.output_schema,
        }
        for t in TOOL_REGISTRY.values()
    ]


async def _wrap_list_async(coro: Any, key: str) -> Dict[str, Any]:
    items = await coro
    return {"count": len(items), key: items}


def is_transient_error(exc: Exception) -> bool:
    """Return True if an exception is transient and safe to retry for read-only/idempotent tools."""
    if isinstance(exc, (PermissionError, ValueError, FileNotFoundError, ValidationError)):
        return False
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    msg = str(exc).lower()
    if any(code in msg for code in ("429", "rate limit", "500", "502", "503", "504", "temporarily unavailable", "timed out", "connection reset")):
        return True
    return False


def format_tool_error(tool_id: str, exc: Exception) -> Dict[str, Any]:
    """Return a structured, secret-redacted error payload for the LLM."""
    msg = redact_secrets(str(exc))
    retryable = False
    tool_def = TOOL_REGISTRY.get(tool_id)
    if tool_def and tool_def.retry_eligible and tool_def.permission_level == "read_only" and tool_def.side_effect_class == "none":
        retryable = is_transient_error(exc)

    if isinstance(exc, PermissionError):
        code = "permission_denied"
        hint = "Check integration connection status, Emergency STOP, or approved directories in Settings."
    elif isinstance(exc, (ValueError, ValidationError)):
        code = "invalid_parameters"
        hint = "Verify parameter types, required fields, and valid IDs before retrying."
    elif isinstance(exc, FileNotFoundError):
        code = "not_found"
        hint = "List or search resources first to obtain an exact existing path or ID."
    elif isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        code = "timeout"
        hint = "The operation timed out; retry with narrower scope or inform the user."
    elif "429" in msg or "rate limit" in msg.lower():
        code = "rate_limited"
        hint = "Upstream rate limit hit; wait briefly before retrying."
    else:
        code = "execution_error"
        hint = "Report this failure plainly to the user and do not invent results."

    return {
        "ok": False,
        "tool_id": tool_id,
        "error_code": code,
        "message": msg,
        "hint": hint,
        "retryable": retryable,
    }


def _build_undo_payload(tool_id: str, params: Dict[str, Any], result: Any) -> Optional[Dict[str, Any]]:
    """Record the inverse operation payload for reversible writes so tools.undo_last can revert them."""
    if not isinstance(result, dict):
        return None
    if tool_id == "calendar.create_event" and result.get("event_id"):
        return {
            "inverse_tool": "calendar.delete_event",
            "params": {
                "calendar_id": params.get("calendar_id", "primary"),
                "event_id": result["event_id"],
            },
        }
    if tool_id == "files.move_or_rename" and params.get("src") and params.get("dst"):
        return {
            "inverse_tool": "files.move_or_rename",
            "params": {"src": params["dst"], "dst": params["src"]},
        }
    if tool_id == "notes.write" and params.get("filename"):
        return {
            "inverse_action": "delete_note",
            "params": {"filename": params["filename"]},
        }
    if tool_id == "drive.move_or_rename_file" and params.get("file_id") and result.get("old_name"):
        return {
            "inverse_tool": "drive.move_or_rename_file",
            "params": {"file_id": params["file_id"], "new_name": result["old_name"]},
        }
    if tool_id == "gmail.create_draft" and result.get("draft_id"):
        return {
            "inverse_action": "delete_gmail_draft",
            "params": {"draft_id": result["draft_id"]},
        }
    return None


async def _invoke_handler_with_timeout(
    tool: ToolDefinition,
    params: Dict[str, Any],
    db: Session,
    max_retries: int = 2,
    base_backoff_s: float = 0.25,
) -> Dict[str, Any]:
    if not tool.handler:
        raise RuntimeError(f"Tool '{tool.id}' has no active handler.")

    can_retry = (
        bool(tool.retry_eligible)
        and tool.permission_level == "read_only"
        and tool.side_effect_class == "none"
    )
    attempts = (1 + max(0, max_retries)) if can_retry else 1

    last_exc: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            if inspect.iscoroutinefunction(tool.handler):
                coro = tool.handler(params, db)
            else:
                res = tool.handler(params, db)
                if inspect.isawaitable(res):
                    coro = res
                else:
                    return res
            return await asyncio.wait_for(coro, timeout=tool.timeout_seconds)
        except Exception as exc:
            last_exc = exc
            if attempt < attempts - 1 and is_transient_error(exc):
                delay = base_backoff_s * (2**attempt) + random.uniform(0.0, 0.12)
                logger.debug(
                    f"Retrying read-only tool '{tool.id}' (attempt {attempt + 2}/{attempts}) after {delay:.2f}s: {exc}"
                )
                await asyncio.sleep(delay)
                continue
            raise
    assert last_exc is not None
    raise last_exc


async def request_or_execute_tool(
    db: Session,
    tool_id: str,
    parameters: Dict[str, Any],
    reason: str = "",
    conversation_id: Optional[str] = None,
    trigger_source: str = "api",
    force_protected_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate parameters, enforce permissions & kill switch, run Level 1 read tools, queue Level 2 approvals."""
    if EMERGENCY_STOP_STATE["active"]:
        raise PermissionError("Emergency STOP is active. Clear the stop state before invoking tools.")

    tool = TOOL_REGISTRY.get(tool_id)
    if not tool:
        raise ValueError(f"Unknown tool_id: {tool_id}")

    if tool.permission_level == "restricted":
        log_activity(
            "tool",
            f"Blocked restricted tool request: {tool.name}",
            details=f"Reason: {reason}",
            severity="warning",
            source_event=trigger_source,
            status="rejected",
            db=db,
        )
        raise PermissionError(f"Tool '{tool.id}' is Level 3 restricted and cannot be executed.")

    # Enforce global external tools kill switch
    if tool.auth_requirement is not None and not _external_tools_enabled(db):
        raise PermissionError("External tool execution is currently disabled by the global safety switch.")

    if tool.id == "windows.desktop_action" and not bool(get_cached_setting(db, "computer_use_enabled", True)):
        raise PermissionError("Desktop GUI control (windows.desktop_action) is disabled in Settings.")

    # Strongly validate arguments with Pydantic
    try:
        validated = tool.input_model.model_validate(parameters or {})
        clean_params = validated.model_dump()
    except ValidationError as exc:
        raise ValueError(f"Invalid parameters for '{tool.id}': {exc.errors()[0].get('msg', str(exc))}")

    # Verify integration authorization if tool requires an external service
    if tool.auth_requirement is not None:
        if tool.auth_requirement.startswith("module:"):
            from backend.modules.supervisor import module_supervisor

            mod_id = tool.auth_requirement.split(":", 1)[1]
            if not module_supervisor.is_module_healthy(mod_id):
                raise PermissionError(f"Module '{mod_id}' is not running or healthy.")
        else:
            int_rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == tool.auth_requirement).first()
            if not int_rec or int_rec.status not in ("connected", "limited_permissions"):
                raise PermissionError(
                    f"Integration '{tool.auth_requirement}' is not connected (status: {int_rec.status if int_rec else 'unconfigured'}). Connect it in Integrations first."
                )

    params_hash = _hash_parameters(clean_params)
    resolved_tier = resolve_permission_tier(tool, clean_params, db)
    taint_escalated = False
    if force_protected_reason and resolved_tier != "restricted":
        resolved_tier = "protected"
        taint_escalated = True
        reason = f"{force_protected_reason} ({reason})" if reason else force_protected_reason

    auto_run = resolved_tier == "automatic" or (
        resolved_tier == "managed" and not _managed_require_approval(db)
    )

    if auto_run:
        record = ToolActionApproval(
            tool_id=tool.id,
            tool_name=tool.name,
            permission_level=resolved_tier,
            parameters_json=json.dumps(clean_params),
            parameters_hash=params_hash,
            reason=reason or f"Authorized ({resolved_tier}) invocation",
            status="executing",
            permission_decision=f"auto_authorized_{resolved_tier}",
            trigger_source=trigger_source,
            conversation_id=conversation_id,
        )
        db.add(record)
        db.commit()
        db.refresh(record)

        ACTIVE_TOOL_EXECUTIONS[record.id] = {
            "execution_id": record.id,
            "tool_id": tool.id,
            "tool_name": tool.name,
            "started_at": utc_now().isoformat(),
        }
        start_perf = time.perf_counter()
        try:
            result = await _invoke_handler_with_timeout(tool, clean_params, db)
            duration_ms = int((time.perf_counter() - start_perf) * 1000)
            undo_payload = _build_undo_payload(tool.id, clean_params, result)
            record.status = "executed"
            record.result_json = json.dumps(result)
            if undo_payload:
                record.undo_payload_json = json.dumps(undo_payload)
            record.duration_ms = duration_ms
            record.summary = f"Completed {tool.name} in {duration_ms} ms"
            record.decided_at = utc_now()
            db.commit()
            log_activity(
                "tool",
                f"Executed tool: {tool.name}",
                details=record.summary,
                severity="info",
                source_event=trigger_source,
                status="succeeded",
                related_conversation_id=conversation_id,
                db=db,
            )
            return {
                "status": "executed",
                "execution_id": record.id,
                "approval_id": record.id,
                "duration_ms": duration_ms,
                "result": result,
            }
        except asyncio.TimeoutError:
            duration_ms = int((time.perf_counter() - start_perf) * 1000)
            err_msg = f"Tool '{tool.id}' timed out after {tool.timeout_seconds}s."
            record.status = "failed"
            record.error_message = err_msg
            record.duration_ms = duration_ms
            record.decided_at = utc_now()
            db.commit()
            log_activity("tool", f"Tool timeout: {tool.name}", error_details=err_msg, severity="error", status="failed", db=db)
            raise TimeoutError(err_msg)
        except Exception as exc:
            duration_ms = int((time.perf_counter() - start_perf) * 1000)
            err_msg = redact_secrets(str(exc))
            record.status = "failed"
            record.error_message = err_msg
            record.duration_ms = duration_ms
            record.decided_at = utc_now()
            db.commit()
            log_activity("tool", f"Tool failed: {tool.name}", error_details=err_msg, severity="error", status="failed", db=db)
            raise
        finally:
            ACTIVE_TOOL_EXECUTIONS.pop(record.id, None)

    # Level 2: approval_required -> create expiring pending approval entry bound to exact parameters hash
    # Multi-account Google write guard: require explicit account when >1 Google account is connected, and label it on the approval card
    account_tag = ""
    if tool.id.startswith(("gmail.", "calendar.", "drive.")) and tool.side_effect_class == "external_write":
        from backend.security.google_oauth import list_google_accounts, resolve_google_account

        if list_google_accounts():
            resolved_acc = resolve_google_account(account=clean_params.get("account"), require_explicit=True)
            account_tag = f" [Account: {resolved_acc['label']} ({resolved_acc['email']})]"

    ttl_mins = _get_approval_ttl_minutes(db)
    expires_at = utc_now() + timedelta(minutes=ttl_mins)
    full_reason = (reason or "Proposed action requiring explicit user approval") + account_tag
    record = ToolActionApproval(
        tool_id=tool.id,
        tool_name=tool.name,
        permission_level=resolved_tier,
        parameters_json=json.dumps(clean_params),
        parameters_hash=params_hash,
        reason=full_reason,
        status="pending",
        permission_decision="awaiting_approval",
        trigger_source=trigger_source,
        conversation_id=conversation_id,
        expires_at=expires_at,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    log_activity(
        "tool",
        f"Approval requested: {tool.name}",
        details=f"Reason: {reason} (expires in {ttl_mins}m)",
        severity="warning",
        source_event=trigger_source,
        status="awaiting_approval",
        related_conversation_id=conversation_id,
        db=db,
    )
    create_notification(
        category="integration",
        title=f"Approval Needed: {tool.name}",
        message=reason or f"Baymax proposed {tool.id}. Review in Integrations or Chat.",
        severity="warning",
        dedupe_key=f"tool_appr_{record.id}",
        source_type="tool",
        source_id=record.id,
        db=db,
    )
    return {
        "status": "pending_approval",
        "execution_id": record.id,
        "approval_id": record.id,
        "expires_at": expires_at.isoformat(),
        "parameters": clean_params,
        "reason": record.reason,
        "taint_escalated": taint_escalated,
    }


async def decide_tool_approval(db: Session, approval_id: str, approve: bool) -> Dict[str, Any]:
    if approve and EMERGENCY_STOP_STATE["active"]:
        raise PermissionError("Emergency STOP is active. Clear stop state before approving actions.")
    record = db.query(ToolActionApproval).filter(ToolActionApproval.id == approval_id).first()
    if not record:
        raise ValueError("Approval request not found.")
    if record.status != "pending":
        raise ValueError(f"Approval request is already '{record.status}'.")

    # Enforce expiration
    if record.expires_at:
        exp = record.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if utc_now() > exp:
            record.status = "expired"
            record.permission_decision = "expired"
            record.decided_at = utc_now()
            db.commit()
            raise ValueError("Approval request has expired and can no longer be executed.")

    record.decided_at = utc_now()
    if not approve:
        record.status = "rejected"
        record.permission_decision = "rejected"
        db.commit()
        log_activity("tool", f"Rejected tool action: {record.tool_name}", severity="info", status="canceled", db=db)
        return {"id": record.id, "status": "rejected"}

    tool = TOOL_REGISTRY.get(record.tool_id)
    if not tool or not tool.handler:
        record.status = "failed"
        record.error_message = "Integration adapter or handler is not available."
        db.commit()
        return {"id": record.id, "status": "failed", "error": record.error_message}

    if tool.auth_requirement is not None and not _external_tools_enabled(db):
        record.status = "failed"
        record.error_message = "External tools are currently disabled by the global safety switch."
        db.commit()
        return {"id": record.id, "status": "failed", "error": record.error_message}

    params = json.loads(record.parameters_json or "{}")
    if record.parameters_hash and _hash_parameters(params) != record.parameters_hash:
        record.status = "failed"
        record.error_message = "Parameter integrity mismatch detected (tampering); fresh approval required."
        db.commit()
        raise PermissionError(record.error_message)

    record.permission_decision = "approved"
    record.status = "executing"
    db.commit()

    ACTIVE_TOOL_EXECUTIONS[record.id] = {
        "execution_id": record.id,
        "tool_id": tool.id,
        "tool_name": tool.name,
        "started_at": utc_now().isoformat(),
    }
    start_perf = time.perf_counter()
    try:
        result = await _invoke_handler_with_timeout(tool, params, db)
        duration_ms = int((time.perf_counter() - start_perf) * 1000)
        undo_payload = _build_undo_payload(tool.id, params, result)
        record.status = "executed"
        record.result_json = json.dumps(result)
        if undo_payload:
            record.undo_payload_json = json.dumps(undo_payload)
        record.duration_ms = duration_ms
        record.summary = f"Approved & executed {tool.name}"
        db.commit()
        log_activity(
            "tool",
            f"Approved and executed: {record.tool_name}",
            details=record.summary,
            severity="success",
            status="succeeded",
            db=db,
        )
        return {"id": record.id, "status": "executed", "duration_ms": duration_ms, "result": result}
    except Exception as exc:
        duration_ms = int((time.perf_counter() - start_perf) * 1000)
        err_msg = redact_secrets(str(exc))
        record.status = "failed"
        record.error_message = err_msg
        record.duration_ms = duration_ms
        db.commit()
        log_activity(
            "tool",
            f"Tool execution failed: {record.tool_name}",
            error_details=err_msg,
            severity="error",
            status="failed",
            db=db,
        )
        return {"id": record.id, "status": "failed", "error": err_msg}
    finally:
        ACTIVE_TOOL_EXECUTIONS.pop(record.id, None)
