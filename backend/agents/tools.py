"""Universal AI Tool Execution Framework & Centralized Permission Manager for Baymax."""
import asyncio
import hashlib
import inspect
import json
import time
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from backend.core.config import DATA_DIR, logger
from backend.computer import browser as browser_ctrl
from backend.computer import desktop as desktop_ctrl
from backend.computer import minecraft_diagnostics as mc_diag
from backend.computer import shell_and_files as win_ctrl
from backend.db.database import AppSetting, IntegrationConfig, ToolActionApproval, utc_now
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
    include_grades: bool = True


class CanvasAssignmentsInput(BaseModel):
    course_id: Optional[int] = None
    bucket: Optional[str] = Field(default=None, description="upcoming | overdue | unsubmitted | past | future")


class CanvasAnnouncementsInput(BaseModel):
    days_back: int = Field(default=14, ge=1, le=90)


class EmptyInput(BaseModel):
    pass


class CalendarEventsInput(BaseModel):
    calendar_id: str = "primary"
    days_ahead: int = Field(default=7, ge=1, le=60)
    query: Optional[str] = None
    max_results: int = Field(default=30, ge=1, le=100)


class CalendarFreeSlotsInput(BaseModel):
    calendar_id: str = "primary"
    days_ahead: int = Field(default=3, ge=1, le=14)
    min_duration_minutes: int = Field(default=60, ge=15, le=480)
    work_start_hour: int = Field(default=8, ge=0, le=22)
    work_end_hour: int = Field(default=22, ge=1, le=24)


class CalendarCreateEventInput(BaseModel):
    calendar_id: str = "primary"
    title: str = Field(..., min_length=1, max_length=200)
    start_iso: str = Field(..., min_length=10)
    end_iso: str = Field(..., min_length=10)
    timezone: str = "America/Detroit"
    description: str = ""
    location: str = ""
    attendees: List[str] = Field(default_factory=list)


class CalendarUpdateEventInput(BaseModel):
    calendar_id: str = "primary"
    event_id: str = Field(..., min_length=1)
    title: Optional[str] = None
    start_iso: Optional[str] = None
    end_iso: Optional[str] = None
    description: Optional[str] = None


class CalendarDeleteEventInput(BaseModel):
    calendar_id: str = "primary"
    event_id: str = Field(..., min_length=1)


class GmailSearchInput(BaseModel):
    query: str = ""
    max_results: int = Field(default=10, ge=1, le=25)


class GmailMessageInput(BaseModel):
    message_id: str = Field(..., min_length=1)


class GmailThreadInput(BaseModel):
    thread_id: str = Field(..., min_length=1)


class GmailDraftOrSendInput(BaseModel):
    to: str = Field(..., min_length=3)
    subject: str = Field(..., min_length=1, max_length=255)
    body: str = Field(..., min_length=1)
    thread_id: Optional[str] = None


class DriveSearchInput(BaseModel):
    query_text: str = ""
    mime_type: Optional[str] = None
    max_results: int = Field(default=12, ge=1, le=40)


class DriveReadInput(BaseModel):
    file_id: str = Field(..., min_length=1)
    max_chars: int = Field(default=8000, ge=200, le=20000)


class DriveMoveRenameInput(BaseModel):
    file_id: str = Field(..., min_length=1)
    new_name: Optional[str] = None
    add_parent_id: Optional[str] = None
    remove_parent_id: Optional[str] = None


class RestrictedInput(BaseModel):
    command: str = ""


class WindowControlInput(BaseModel):
    action: str = Field(..., description="focus | minimize | maximize | restore | move_resize")
    hwnd: Optional[int] = None
    title_substring: Optional[str] = None
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None


class DesktopActionInput(BaseModel):
    action: str = Field(
        ...,
        description="screenshot | zoom | left_click | right_click | double_click | triple_click | middle_click | mouse_move | left_click_drag | scroll | type | key | hold_key | wait",
    )
    coordinate: Optional[List[int]] = None
    start_coordinate: Optional[List[int]] = None
    text: Optional[str] = None
    key: Optional[str] = None
    scroll_direction: Optional[str] = None
    scroll_amount: int = Field(default=3, ge=1, le=20)
    duration: float = Field(default=0.5, ge=0.05, le=10.0)
    monitor_index: int = Field(default=1, ge=0, le=4)


class ProcessListInput(BaseModel):
    filter_name: str = ""
    limit: int = Field(default=25, ge=1, le=80)


class LaunchAppInput(BaseModel):
    app_name: str = Field(..., min_length=1, max_length=60)
    arguments: List[str] = Field(default_factory=list)


class TerminateProcessInput(BaseModel):
    pid: int = Field(..., ge=1)


class WindowsRunCommandInput(BaseModel):
    shell_type: str = Field(default="powershell", description="powershell | cmd | python")
    command: str = Field(..., min_length=1, max_length=2000)
    working_dir: Optional[str] = None
    timeout_seconds: int = Field(default=20, ge=2, le=45)


class FileSearchInput(BaseModel):
    root_path: str = Field(default="C:\\Baymax")
    pattern: str = "*"
    max_results: int = Field(default=35, ge=1, le=100)


class FileContentSearchInput(BaseModel):
    root_path: str = Field(default="C:\\Baymax")
    query: str = Field(..., min_length=1)
    file_glob: str = "*.txt"
    max_matches: int = Field(default=25, ge=1, le=60)


class FileReadInput(BaseModel):
    path: str = Field(..., min_length=1)
    start_line: int = Field(default=1, ge=1)
    max_lines: int = Field(default=200, ge=1, le=500)


class FilePathInput(BaseModel):
    path: str = Field(..., min_length=1)


class FileWriteOrEditInput(BaseModel):
    path: str = Field(..., min_length=1)
    content: str = Field(..., description="File content or replacement text")
    mode: str = Field(default="write", description="write | replace")
    target_text: Optional[str] = None


class FileMoveInput(BaseModel):
    src: str = Field(..., min_length=1)
    dst: str = Field(..., min_length=1)


class BrowserUrlInput(BaseModel):
    url: str = Field(..., min_length=3)


class BrowserClickInput(BaseModel):
    selector_or_text: str = Field(..., min_length=1)
    require_confirmation: bool = False


class BrowserFillInput(BaseModel):
    selector: str = Field(..., min_length=1)
    value: str = ""


class MinecraftLogsInput(BaseModel):
    max_lines: int = Field(default=80, ge=10, le=300)


class MinecraftCommandInput(BaseModel):
    command: str = Field(..., min_length=1, max_length=250)


class MinecraftControlInput(BaseModel):
    action: str = Field(..., description="start | stop | restart")
    reason: str = ""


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


TOOL_REGISTRY: Dict[str, ToolDefinition] = {
    "notes.search": ToolDefinition(
        id="notes.search",
        name="Search Local Notes",
        description="Search markdown notes stored in C:\\Baymax\\data\\notes.",
        permission_level="read_only",
        input_model=NotesSearchInput,
        output_schema={"count": "int", "notes": "list"},
        side_effect_class="none",
        handler=lambda p, db: _read_local_notes(p),
    ),
    "notes.write": ToolDefinition(
        id="notes.write",
        name="Create or Update Local Note",
        description="Write a markdown note inside C:\\Baymax\\data\\notes (requires approval).",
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
        description="Retrieve upcoming Google Calendar events in America/Detroit timezone.",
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
        description="Create a new Google Calendar event (requires explicit user approval).",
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
        description="Search authorized Gmail inbox metadata and snippets.",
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
        description="Create an email draft in Gmail (requires explicit user approval).",
        permission_level="approval_required",
        input_model=GmailDraftOrSendInput,
        output_schema={"draft_created": "bool", "draft_id": "str"},
        auth_requirement="gmail",
        side_effect_class="external_write",
        retry_eligible=False,
        handler=lambda p, db: gmail_adapter.create_gmail_draft(p),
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
        description="Read real-time host CPU, per-core load, RAM, GPU, disk, network, and Baymax process metrics.",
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
        description="Capture scaled desktop screenshots or perform scaled mouse clicks, scrolls, typing, and keystrokes.",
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
        description="Run PowerShell, CMD, or Python inside approved directories. Destructive/privileged commands require approval.",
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
        description="Read text lines from a file inside user-approved directories.",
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
        description="Correlate host CPU/RAM, Minecraft TPS/MSPT/JVM telemetry, crash reports, and latest.log warnings/errors.",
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


def _managed_require_approval(db: Session) -> bool:
    row = db.query(AppSetting).filter(AppSetting.key == "managed_require_approval").first()
    if not row:
        return False
    try:
        return bool(json.loads(row.value_json))
    except Exception:
        return False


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
    return dict(EMERGENCY_STOP_STATE)


def clear_emergency_stop(db: Optional[Session] = None) -> Dict[str, Any]:
    EMERGENCY_STOP_STATE["active"] = False
    EMERGENCY_STOP_STATE["triggered_at"] = None
    EMERGENCY_STOP_STATE["reason"] = ""
    if db is not None:
        log_activity("tool", "Emergency STOP cleared — tools resumed", severity="info", status="completed", db=db)
    return dict(EMERGENCY_STOP_STATE)


def export_openai_tools(db: Session, include_computer_use: bool = False) -> tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Export registered Baymax tools into OpenAI Chat Completions function tool definitions."""
    schemas: List[Dict[str, Any]] = []
    name_to_id: Dict[str, str] = {}

    for tool_id, tool in TOOL_REGISTRY.items():
        if tool.permission_level == "restricted":
            continue
        if tool_id == "windows.desktop_action" and not include_computer_use:
            continue
        if tool.auth_requirement is not None:
            int_rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == tool.auth_requirement).first()
            if not int_rec or int_rec.status not in ("connected", "limited_permissions"):
                continue

        safe_name = tool_id.replace(".", "__")[:64]
        name_to_id[safe_name] = tool_id
        json_schema = tool.input_model.model_json_schema()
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
    return schemas, name_to_id


def _hash_parameters(params: Dict[str, Any]) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _external_tools_enabled(db: Session) -> bool:
    row = db.query(AppSetting).filter(AppSetting.key == "external_tools_enabled").first()
    if not row:
        return True
    try:
        return bool(json.loads(row.value_json))
    except Exception:
        return True


def _get_approval_ttl_minutes(db: Session) -> int:
    row = db.query(AppSetting).filter(AppSetting.key == "approval_expiration_minutes").first()
    if not row:
        return 15
    try:
        return max(1, min(120, int(json.loads(row.value_json))))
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


async def _invoke_handler_with_timeout(tool: ToolDefinition, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
    if not tool.handler:
        raise RuntimeError(f"Tool '{tool.id}' has no active handler.")
    if inspect.iscoroutinefunction(tool.handler):
        coro = tool.handler(params, db)
    else:
        res = tool.handler(params, db)
        if inspect.isawaitable(res):
            coro = res
        else:
            return res
    return await asyncio.wait_for(coro, timeout=tool.timeout_seconds)


async def request_or_execute_tool(
    db: Session,
    tool_id: str,
    parameters: Dict[str, Any],
    reason: str = "",
    conversation_id: Optional[str] = None,
    trigger_source: str = "api",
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

    # Strongly validate arguments with Pydantic
    try:
        validated = tool.input_model.model_validate(parameters or {})
        clean_params = validated.model_dump()
    except ValidationError as exc:
        raise ValueError(f"Invalid parameters for '{tool.id}': {exc.errors()[0].get('msg', str(exc))}")

    # Verify integration authorization if tool requires an external service
    if tool.auth_requirement is not None:
        int_rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == tool.auth_requirement).first()
        if not int_rec or int_rec.status not in ("connected", "limited_permissions"):
            raise PermissionError(
                f"Integration '{tool.auth_requirement}' is not connected (status: {int_rec.status if int_rec else 'unconfigured'}). Connect it in Integrations first."
            )

    params_hash = _hash_parameters(clean_params)
    resolved_tier = resolve_permission_tier(tool, clean_params, db)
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
            record.status = "executed"
            record.result_json = json.dumps(result)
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
    ttl_mins = _get_approval_ttl_minutes(db)
    expires_at = utc_now() + timedelta(minutes=ttl_mins)
    record = ToolActionApproval(
        tool_id=tool.id,
        tool_name=tool.name,
        permission_level=resolved_tier,
        parameters_json=json.dumps(clean_params),
        parameters_hash=params_hash,
        reason=reason or "Proposed action requiring explicit user approval",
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
        record.status = "executed"
        record.result_json = json.dumps(result)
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
