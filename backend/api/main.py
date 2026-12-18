"""FastAPI application and REST/SSE/WebSocket endpoints for Baymax."""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from datetime import datetime
from backend.agents.context import invalidate_turn_context_cache
from backend.agents.conversation_memory import (
    build_conversation_history_messages,
    maybe_update_conversation_summary,
    remove_conversation_fts,
)
from backend.agents.openai_agent import (
    build_voice_mode_instructions,
    cancel_agent_task,
    cancel_all_running_tasks,
    list_agent_tasks,
    resume_agent_task_after_approval,
    run_openai_agent_task_sync,
    run_openai_agent_turn,
)
from backend.agents.orchestrator import run_multi_step_tool_workflow
from backend.agents.tools import (
    ACTIVE_TOOL_EXECUTIONS,
    EMERGENCY_STOP_STATE,
    clear_emergency_stop,
    decide_tool_approval,
    invalidate_tool_schema_cache,
    list_registered_tools,
    request_or_execute_tool,
    trigger_emergency_stop,
)
from backend.ai.openai_client import (
    DEFAULT_OPENAI_MODEL,
    OPENAI_SUPPORTED_MODELS,
    get_budget_summary,
    has_openai_api_key,
    is_openai_model,
    openai_engine,
    save_openai_api_key,
)
from backend.ai.ollama_client import ollama_engine
from backend.automations.nl_parser import parse_natural_language_automation
from backend.automations.scheduler import baymax_scheduler
from backend.core.config import BASE_DIR, logger, settings
from backend.core.settings_cache import (
    get_all_cached_settings,
    get_cached_setting,
    invalidate_settings_cache,
)
from backend.db.database import (
    ActivityLog,
    AgentTask,
    ApiUsageLog,
    AppSetting,
    Conversation,
    IntegrationConfig,
    IntegrationSnapshot,
    MemoryRecord,
    Message,
    NotificationItem,
    ScheduledTask,
    SessionLocal,
    TaskExecution,
    ToolActionApproval,
    get_db,
    init_db,
    utc_now,
)
from backend.integrations.adapters.canvas import (
    sync_canvas_and_diff,
    verify_canvas_connection,
)
from backend.memory.manager import (
    approve_memory_record,
    build_memory_context_block,
    consolidate_memories,
    ensure_local_embedding,
    extract_memories_llm,
    extract_memory_candidates_from_message,
    normalize_category,
    remove_memory_fts,
    sync_core_profile_from_memory,
    sync_memory_fts,
)
from backend.security.auth import (
    ALLOWED_HOSTS,
    ALLOWED_ORIGINS,
    LocalAPIAuthMiddleware,
    authenticate_websocket,
    set_spa_auth_cookie,
)
from backend.security.credentials import (
    delete_secret,
    get_or_create_api_token,
    get_secret,
    redact_secrets,
    store_secret,
)
from backend.security.google_oauth import (
    build_pkce_authorization_url,
    exchange_google_code,
    get_google_client_config,
    get_redirect_uri,
    revoke_and_disconnect_google,
    save_google_client_config,
)
from backend.services.minecraft_monitor import (
    collect_minecraft_telemetry,
    control_minecraft_server,
    discover_local_minecraft_server,
    get_minecraft_config,
    run_minecraft_command,
    save_minecraft_config,
)
from backend.services.notifications import (
    create_notification,
    is_in_quiet_hours,
    serialize_notification,
)
from backend.services.stt import stt_service
from backend.services.startup_manager import (
    apply_startup_task_config,
    get_startup_overview,
    restart_service,
    validate_task_definitions,
)
from backend.services.tts.pipeline import pcm16_to_wav_bytes, tts_service
from backend.services.voice.capture import list_input_devices
from backend.services.voice.coordinator import voice_coordinator
from backend.services.system_monitor import (
    get_system_history,
    get_system_metrics,
    log_activity,
    read_recent_logs,
)
from backend.services.unified_logs import query_unified_logs


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing Baymax database and autonomous services...")
    init_db()
    get_or_create_api_token()
    with SessionLocal() as db:
        url_setting = db.query(AppSetting).filter(AppSetting.key == "ollama_base_url").first()
        if url_setting:
            try:
                ollama_engine.set_base_url(json.loads(url_setting.value_json))
            except Exception:
                pass
        log_activity("system", "Baymax backend service started", severity="info", db=db)

    async def _bg_warm_tts() -> None:
        try:
            with SessionLocal() as warm_db:
                cfg = tts_service.read_config(warm_db)
                if cfg["enabled"] and cfg["engine"] != "browser":
                    await tts_service.warmup(warm_db, force_reset_fallback=False)
                stt_en = bool(_get_setting_val(warm_db, "stt_enabled", True))
                stt_sz = str(_get_setting_val(warm_db, "stt_model_size", "distil-small.en"))
                if stt_en and stt_service.get_status(stt_en, stt_sz).get("available"):
                    await asyncio.to_thread(stt_service._load_model_sync, stt_sz)
        except Exception as exc:
            logger.debug(f"TTS/STT background warmup skipped: {exc}")

    asyncio.create_task(_bg_warm_tts())
    baymax_scheduler.start()
    voice_coordinator.attach_app(app)
    from backend.modules.supervisor import module_supervisor
    asyncio.create_task(module_supervisor.start_enabled_modules())
    yield
    await module_supervisor.shutdown_all()
    voice_coordinator.shutdown()
    tts_service.cancel_session(reason="Server shutdown")
    baymax_scheduler.shutdown()
    await openai_engine.close()
    logger.info("Baymax backend service stopped.")


app = FastAPI(
    title="Baymax Personal AI Assistant API",
    version="1.0.0",
    lifespan=lifespan,
)

# Middleware stack (outermost runs first: TrustedHost -> CORS -> LocalAPIAuth)
app.add_middleware(LocalAPIAuthMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=ALLOWED_HOSTS,
)


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------

class ConversationCreate(BaseModel):
    title: Optional[str] = "New Conversation"
    model: Optional[str] = None
    system_prompt: Optional[str] = None


class ConversationUpdate(BaseModel):
    title: Optional[str] = None
    model: Optional[str] = None
    pinned: Optional[bool] = None
    archived: Optional[bool] = None


class AttachmentItem(BaseModel):
    name: str
    content: str
    size_bytes: int = 0


class ChatStreamRequest(BaseModel):
    content: str
    model: Optional[str] = None
    attachments: List[AttachmentItem] = Field(default_factory=list)
    think: Optional[bool] = False
    retry_message_id: Optional[str] = None
    desktop_mode: Optional[bool] = False
    voice_mode: Optional[bool] = False


class OpenAIKeyRequest(BaseModel):
    api_key: Optional[str] = None


class OpenAITestRequest(BaseModel):
    model: Optional[str] = None


class AgentTaskRequest(BaseModel):
    goal: str
    conversation_id: Optional[str] = None
    desktop_mode: bool = False


class EmergencyStopRequest(BaseModel):
    reason: str = "User triggered Emergency STOP"


class TTSSpeakRequest(BaseModel):
    text: str
    format: str = "wav"  # wav | pcm
    voice: Optional[str] = None
    speed: Optional[float] = None
    pitch: Optional[float] = None
    expressiveness: Optional[float] = None
    engine: Optional[str] = None


class StartupConfigureRequest(BaseModel):
    target: str = "all"  # baymax_backend | minecraft_server | baymax_frontend | all
    enabled: bool = True
    confirm: bool = False


class StartupRecoveryUpdateRequest(BaseModel):
    mc_auto_recovery_enabled: Optional[bool] = None
    mc_recovery_max_attempts: Optional[int] = Field(default=None, ge=1, le=10)
    mc_recovery_window_minutes: Optional[int] = Field(default=None, ge=5, le=180)
    mc_recovery_cooldown_seconds: Optional[int] = Field(default=None, ge=15, le=600)
    backend_recovery_max_attempts: Optional[int] = Field(default=None, ge=1, le=10)
    backend_recovery_cooldown_seconds: Optional[int] = Field(default=None, ge=5, le=300)


class ServiceRestartRequest(BaseModel):
    confirm: bool = False


class MemoryCreateRequest(BaseModel):
    content: str
    category: str = "general"
    source: str = "manual"
    retention: str = "permanent"
    importance: int = 3
    approved: bool = True
    tags: List[str] = Field(default_factory=list)


class MemoryUpdateRequest(BaseModel):
    content: Optional[str] = None
    category: Optional[str] = None
    retention: Optional[str] = None
    importance: Optional[int] = None
    approved: Optional[bool] = None
    tags: Optional[List[str]] = None


class MemoryBatchRequest(BaseModel):
    ids: List[str] = Field(default_factory=list)
    action: str = Field(..., description="approve | reject")


class TaskCreateRequest(BaseModel):
    name: str
    description: str = ""
    routine_key: str = "custom_prompt"
    schedule_type: str = "cron"  # cron | once | interval
    cron_expression: str = "0 9 * * *"
    run_at: Optional[str] = None
    interval_seconds: Optional[int] = None
    timezone: str = "America/Detroit"
    prompt_or_config: Dict[str, Any] = Field(default_factory=dict)
    natural_language_summary: Optional[str] = None
    enabled: bool = True
    notify_on_completion: bool = True
    notify_on_failure: bool = True
    max_retries: int = 2
    timeout_seconds: int = 120


class TaskUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    schedule_type: Optional[str] = None
    cron_expression: Optional[str] = None
    run_at: Optional[str] = None
    interval_seconds: Optional[int] = None
    enabled: Optional[bool] = None
    prompt_or_config: Optional[Dict[str, Any]] = None
    notify_on_completion: Optional[bool] = None
    notify_on_failure: Optional[bool] = None
    max_retries: Optional[int] = None
    timeout_seconds: Optional[int] = None


class TaskApprovalRequest(BaseModel):
    approve: bool


class ToolInvocationRequest(BaseModel):
    tool_id: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    conversation_id: Optional[str] = None


class ToolApprovalDecisionRequest(BaseModel):
    approve: bool


class IntegrationConfigureRequest(BaseModel):
    config: Dict[str, Any] = Field(default_factory=dict)
    secret_token: Optional[str] = None
    enabled: Optional[bool] = None


class GoogleClientConfigRequest(BaseModel):
    client_id: str
    client_secret: Optional[str] = None


class GoogleStartOAuthRequest(BaseModel):
    services: List[str] = Field(default_factory=lambda: ["google_calendar", "gmail", "google_drive"])
    include_write_scopes: bool = False


class GlobalToolsToggleRequest(BaseModel):
    enabled: bool


class MinecraftConfigRequest(BaseModel):
    server_dir: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    rcon_enabled: Optional[bool] = None
    rcon_host: Optional[str] = None
    rcon_port: Optional[int] = None
    launch_script: Optional[str] = None
    allow_commands: Optional[bool] = None
    rcon_password: Optional[str] = None


class MinecraftControlRequest(BaseModel):
    action: str
    confirm: bool = False


class MinecraftCommandRequest(BaseModel):
    command: str


class WorkspaceUpdateRequest(BaseModel):
    workspace: Dict[str, Any]


class SettingsUpdateRequest(BaseModel):
    updates: Dict[str, Any]
    cloud_api_key: Optional[str] = None


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

def _serialize_conversation(c: Conversation, include_messages: bool = False) -> Dict[str, Any]:
    data = {
        "id": c.id,
        "title": c.title,
        "model": c.model,
        "system_prompt": c.system_prompt,
        "summary": getattr(c, "summary", None),
        "summary_updated_at": c.summary_updated_at.isoformat() if getattr(c, "summary_updated_at", None) else None,
        "pinned": c.pinned,
        "archived": c.archived,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        "message_count": len(c.messages),
    }
    if include_messages:
        data["messages"] = [_serialize_message(m) for m in c.messages]
    return data


def _serialize_message(m: Message) -> Dict[str, Any]:
    return {
        "id": m.id,
        "conversation_id": m.conversation_id,
        "role": m.role,
        "content": m.content,
        "thinking": m.thinking,
        "model": m.model,
        "status": m.status,
        "error_message": m.error_message,
        "attachments": m.attachments,
        "tool_activity": m.tool_activity,
        "token_count": m.token_count,
        "duration_ms": m.duration_ms,
        "ttft_ms": m.ttft_ms,
        "tokens_per_second": m.tokens_per_second,
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }


def _serialize_memory(m: MemoryRecord) -> Dict[str, Any]:
    try:
        tags = json.loads(m.tags_json or "[]")
    except Exception:
        tags = []
    return {
        "id": m.id,
        "content": m.content,
        "category": m.category,
        "source": m.source,
        "source_conversation_id": m.source_conversation_id,
        "retention": m.retention,
        "approved": m.approved,
        "sensitivity": getattr(m, "sensitivity", "standard") or "standard",
        "importance": m.importance,
        "tags": tags,
        "expires_at": m.expires_at.isoformat() if getattr(m, "expires_at", None) else None,
        "superseded_by": getattr(m, "superseded_by", None),
        "last_accessed_at": m.last_accessed_at.isoformat() if m.last_accessed_at else None,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


def _serialize_task(t: ScheduledTask) -> Dict[str, Any]:
    try:
        cfg = json.loads(t.prompt_or_config or "{}")
    except Exception:
        cfg = {}
    return {
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "task_type": t.task_type,
        "routine_key": t.routine_key,
        "schedule_type": getattr(t, "schedule_type", "cron") or "cron",
        "cron_expression": t.cron_expression,
        "run_at": t.run_at.isoformat() if getattr(t, "run_at", None) else None,
        "interval_seconds": getattr(t, "interval_seconds", None),
        "timezone": t.timezone,
        "prompt_or_config": cfg,
        "natural_language_summary": getattr(t, "natural_language_summary", None),
        "approval_status": getattr(t, "approval_status", "approved") or "approved",
        "source_conversation_id": getattr(t, "source_conversation_id", None),
        "enabled": t.enabled,
        "notify_on_completion": t.notify_on_completion,
        "notify_on_failure": t.notify_on_failure,
        "max_retries": t.max_retries,
        "timeout_seconds": getattr(t, "timeout_seconds", 120) or 120,
        "last_run_at": t.last_run_at.isoformat() if t.last_run_at else None,
        "next_run_at": t.next_run_at.isoformat() if t.next_run_at else None,
        "last_status": t.last_status,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


def _serialize_activity(a: ActivityLog) -> Dict[str, Any]:
    return {
        "id": a.id,
        "event_type": a.event_type,
        "severity": a.severity,
        "title": a.title,
        "details": a.details,
        "source_event": getattr(a, "source_event", None) or a.event_type,
        "status": getattr(a, "status", "completed") or "completed",
        "error_details": getattr(a, "error_details", None),
        "related_task_id": getattr(a, "related_task_id", None),
        "related_conversation_id": getattr(a, "related_conversation_id", None),
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


def _serialize_execution(e: TaskExecution) -> Dict[str, Any]:
    return {
        "id": e.id,
        "task_id": e.task_id,
        "task_name": e.task.name if e.task else "Scheduled Task",
        "status": e.status,
        "trigger_type": e.trigger_type,
        "output_summary": e.output_summary,
        "error_details": e.error_details,
        "retry_count": e.retry_count,
        "duration_ms": e.duration_ms,
        "started_at": e.started_at.isoformat() if e.started_at else None,
        "completed_at": e.completed_at.isoformat() if e.completed_at else None,
    }


# ---------------------------------------------------------------------------
# Health & Dashboard Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health_check(db: Session = Depends(get_db)):
    ollama_info = await ollama_engine.check_status()
    metrics = get_system_metrics()
    selected_setting = db.query(AppSetting).filter(AppSetting.key == "selected_model").first()
    selected_model = json.loads(selected_setting.value_json) if selected_setting else settings.default_model

    return {
        "status": "ok",
        "service": "Baymax Personal AI Assistant",
        "version": "1.0.0",
        "selected_model": selected_model,
        "ollama": ollama_info,
        "system": metrics,
    }


def _get_setting_val(db: Session, key: str, default: Any) -> Any:
    return get_cached_setting(db, key, default)


_CALENDAR_SUMMARY_CACHE: Dict[str, Any] = {"ts": 0.0, "events": []}


async def _get_cached_calendar_events(calendar_status: str) -> List[Dict[str, Any]]:
    if calendar_status != "connected":
        return []
    now = time.monotonic()
    if (now - _CALENDAR_SUMMARY_CACHE["ts"]) < 120.0:
        return _CALENDAR_SUMMARY_CACHE["events"]
    try:
        from backend.integrations.adapters.google_calendar import list_events
        events = await list_events(days_ahead=3, max_results=10)
        _CALENDAR_SUMMARY_CACHE["ts"] = now
        _CALENDAR_SUMMARY_CACHE["events"] = events
        return events
    except Exception:
        return _CALENDAR_SUMMARY_CACHE["events"]


async def _build_telemetry_payload(db: Session, history_window_seconds: int = 900) -> Dict[str, Any]:
    """Assemble centralized live telemetry snapshot for REST & WebSocket consumers."""
    ollama_info = await ollama_engine.check_status()
    metrics = get_system_metrics()
    mc_telemetry = await collect_minecraft_telemetry(db, include_logs=False)

    selected_model = _get_setting_val(db, "selected_model", settings.default_model)
    home_greeting = _get_setting_val(
        db, "home_greeting", "Hello. I am Baymax, your personal AI assistant."
    )
    stt_enabled = bool(_get_setting_val(db, "stt_enabled", True))
    stt_model_size = str(_get_setting_val(db, "stt_model_size", "distil-small.en"))

    # Use live in-memory inference telemetry if present, else fallback to latest completed assistant message in DB
    last_inf = dict(ollama_engine.last_inference)
    if last_inf.get("timestamp") is None:
        last_msg = (
            db.query(Message)
            .filter(Message.role == "assistant", Message.status == "completed")
            .order_by(Message.created_at.desc())
            .first()
        )
        if last_msg:
            last_inf = {
                "model": last_msg.model,
                "ttft_ms": last_msg.ttft_ms,
                "duration_ms": last_msg.duration_ms,
                "tokens_per_second": last_msg.tokens_per_second,
                "token_count": last_msg.token_count,
                "status": last_msg.status,
                "error": last_msg.error_message,
                "timestamp": last_msg.created_at.isoformat() if last_msg.created_at else None,
            }

    recent_ai_msgs = (
        db.query(Message)
        .filter(Message.role == "assistant", Message.status.in_(["completed", "error"]))
        .order_by(Message.created_at.desc())
        .limit(18)
        .all()
    )
    ai_history = [
        {
            "ts": int(m.created_at.timestamp() * 1000) if m.created_at else 0,
            "model": m.model,
            "status": m.status,
            "ttft_ms": m.ttft_ms,
            "duration_ms": m.duration_ms,
            "tokens_per_second": m.tokens_per_second,
            "token_count": m.token_count,
            "error": m.error_message,
        }
        for m in reversed(recent_ai_msgs)
    ]

    tasks = db.query(ScheduledTask).order_by(ScheduledTask.next_run_at.asc()).all()
    last_success_exec = (
        db.query(TaskExecution)
        .filter(TaskExecution.status == "success")
        .order_by(TaskExecution.completed_at.desc())
        .first()
    )
    recent_execs = (
        db.query(TaskExecution)
        .order_by(TaskExecution.started_at.desc())
        .limit(5)
        .all()
    )
    pending_approvals = (
        db.query(ToolActionApproval)
        .filter(ToolActionApproval.status == "pending")
        .count()
    )
    pending_automation_approvals = (
        db.query(ScheduledTask)
        .filter(ScheduledTask.approval_status == "pending_approval")
        .count()
    )
    candidate_count = db.query(MemoryRecord).filter(MemoryRecord.approved == False).count()
    approved_memory_count = db.query(MemoryRecord).filter(MemoryRecord.approved == True).count()
    unread_notifications = (
        db.query(NotificationItem)
        .filter(NotificationItem.read == False, NotificationItem.dismissed == False)
        .count()
    )
    recent_notifications = (
        db.query(NotificationItem)
        .filter(NotificationItem.dismissed == False)
        .order_by(NotificationItem.created_at.desc())
        .limit(6)
        .all()
    )
    automations_paused = bool(_get_setting_val(db, "automations_paused", False))
    recent_activities = (
        db.query(ActivityLog)
        .order_by(ActivityLog.created_at.desc())
        .limit(6)
        .all()
    )

    external_tools_enabled = bool(_get_setting_val(db, "external_tools_enabled", True))
    integration_rows = db.query(IntegrationConfig).all()
    integration_map = {row.id: row for row in integration_rows}
    canvas_status = integration_map["canvas_lms"].status if "canvas_lms" in integration_map else "not_configured"
    calendar_status = integration_map["google_calendar"].status if "google_calendar" in integration_map else "not_configured"
    connected_integrations_count = sum(1 for row in integration_rows if row.status == "connected" and row.enabled)
    last_sync_at = max(
        (row.last_synced_at.isoformat() for row in integration_rows if row.last_synced_at),
        default=None,
    )
    canvas_snapshot = (
        db.query(IntegrationSnapshot)
        .filter(IntegrationSnapshot.id == "canvas_lms:academic_overview")
        .first()
    )
    next_canvas_deadline = None
    upcoming_assignments: List[Dict[str, Any]] = []
    if canvas_snapshot and canvas_snapshot.payload_json:
        try:
            snap_payload = json.loads(canvas_snapshot.payload_json)
            raw_assign = snap_payload.get("assignments") or []
            assignments = list(raw_assign.values()) if isinstance(raw_assign, dict) else list(raw_assign)
            now_iso = utc_now().isoformat()
            upcoming = sorted(
                [a for a in assignments if (a.get("due_at_utc") or a.get("due_at")) and str(a.get("due_at_utc") or a.get("due_at")) >= now_iso],
                key=lambda item: str(item.get("due_at_utc") or item.get("due_at")),
            )
            upcoming_assignments = [
                {
                    "id": a.get("id"),
                    "title": a.get("name"),
                    "course": a.get("course_name"),
                    "due_at": a.get("due_at"),
                    "workflow_state": a.get("workflow_state"),
                }
                for a in upcoming[:6]
            ]
            if upcoming_assignments:
                next_canvas_deadline = {
                    "title": upcoming_assignments[0]["title"],
                    "course": upcoming_assignments[0]["course"],
                    "due_at": upcoming_assignments[0]["due_at"],
                }
        except Exception:
            next_canvas_deadline = None

    upcoming_events = await _get_cached_calendar_events(calendar_status)

    budget_summary = get_budget_summary(db)
    openai_key_ready = has_openai_api_key()
    openai_last = dict(openai_engine.last_status)
    openai_connected = bool(openai_key_ready and (openai_last.get("connected") is True or openai_last.get("error") is None))

    is_openai_primary = is_openai_model(str(selected_model or ""))

    if is_openai_primary:
        active_connected = openai_connected
        active_provider = "openai"
        active_latency = openai_last.get("latency_ms")
        active_error = openai_last.get("error")
    else:
        active_connected = ollama_info["connected"]
        active_provider = "ollama"
        active_latency = ollama_info["latency_ms"]
        active_error = ollama_info["error"]

    agent_tasks_recent = list_agent_tasks(db, limit=8)
    active_agent_tasks = [t for t in agent_tasks_recent if t["status"] in ("queued", "running", "awaiting_approval")]

    return {
        "status": "ok",
        "system": metrics,
        "system_history": get_system_history(window_seconds=history_window_seconds),
        "ai_engine": {
            "connected": active_connected,
            "provider": active_provider,
            "ollama_connected": ollama_info["connected"],
            "base_url": ollama_info["base_url"],
            "latency_ms": active_latency,
            "selected_model": selected_model,
            "active_inferences": (openai_engine.active_count + ollama_engine.active_inference_count),
            "models": ollama_info["models"],
            "running_models": ollama_info["running_models"],
            "error": active_error,
            "last_inference": last_inf,
            "history": ai_history,
        },
        "openai": {
            "default_model": DEFAULT_OPENAI_MODEL,
            "models": OPENAI_SUPPORTED_MODELS,
            "api_key_configured": openai_key_ready,
            "connected": openai_connected,
            "verified": bool(openai_last.get("connected")),
            "latency_ms": openai_last.get("latency_ms"),
            "checked_at": openai_last.get("checked_at"),
            "active_streams": openai_engine.active_count,
            "error": openai_last.get("error"),
            "last_inference": dict(openai_engine.last_inference),
            "budget": budget_summary,
        },
        "agent": {
            "emergency_stop": dict(EMERGENCY_STOP_STATE),
            "active_count": len(active_agent_tasks),
            "active_tasks": active_agent_tasks,
            "recent_tasks": agent_tasks_recent,
        },
        "minecraft": mc_telemetry,
        "automations": {
            "running_count": baymax_scheduler.running_count,
            "enabled_count": sum(1 for t in tasks if t.enabled and t.approval_status == "approved"),
            "pending_approval_count": pending_automation_approvals,
            "paused": automations_paused,
            "last_successful_execution": (
                _serialize_execution(last_success_exec) if last_success_exec else None
            ),
            "upcoming_tasks": [
                _serialize_task(t)
                for t in tasks
                if t.approval_status == "approved"
            ][:4],
            "recent_executions": [_serialize_execution(e) for e in recent_execs],
        },
        "tools": {
            "active_count": len(ACTIVE_TOOL_EXECUTIONS),
            "active_tools": list(ACTIVE_TOOL_EXECUTIONS.values()),
            "pending_approvals": pending_approvals,
            "external_tools_enabled": external_tools_enabled,
        },
        "integrations_summary": {
            "connected_count": connected_integrations_count,
            "last_sync_at": last_sync_at,
            "canvas_status": canvas_status,
            "calendar_status": calendar_status,
            "next_canvas_deadline": next_canvas_deadline,
            "upcoming_assignments": upcoming_assignments,
            "upcoming_events": upcoming_events[:6],
        },
        "stt": stt_service.get_status(stt_enabled, stt_model_size),
        "tts": tts_service.get_status(db),
        "voice": voice_coordinator.get_status(),
        "ui": {
            "home_greeting": home_greeting,
            "pending_approvals": pending_approvals + pending_automation_approvals,
            "memories_candidates": candidate_count,
            "memories_approved": approved_memory_count,
            "notifications_unread": unread_notifications,
            "recent_notifications": [serialize_notification(n) for n in recent_notifications],
            "quiet_hours_active": is_in_quiet_hours(db),
            "recent_activity": [_serialize_activity(a) for a in recent_activities],
        },
    }


@app.get("/api/telemetry")
async def live_telemetry(
    window_seconds: int = Query(default=900, ge=60, le=3600),
    db: Session = Depends(get_db),
):
    """Lightweight live telemetry endpoint."""
    return await _build_telemetry_payload(db, history_window_seconds=window_seconds)


@app.get("/api/telemetry/history")
async def get_telemetry_history(
    window_seconds: int = Query(default=900, ge=60, le=3600),
):
    return {
        "window_seconds": window_seconds,
        "system_history": get_system_history(window_seconds=window_seconds),
    }


@app.websocket("/ws/telemetry")
async def telemetry_websocket(websocket: WebSocket):
    """Push centralized telemetry frames over WebSocket with configurable interval."""
    if not await authenticate_websocket(websocket):
        return
    await websocket.accept()
    interval_s = 3.0
    try:
        while True:
            with SessionLocal() as db:
                payload = await _build_telemetry_payload(db)
            await websocket.send_json(payload)
            try:
                msg = await asyncio.wait_for(websocket.receive_text(), timeout=interval_s)
                parsed = json.loads(msg)
                if isinstance(parsed, dict) and "interval_ms" in parsed:
                    ms = max(1500, min(30000, int(parsed["interval_ms"])))
                    interval_s = ms / 1000.0
            except asyncio.TimeoutError:
                continue
    except WebSocketDisconnect:
        return
    except Exception:
        return


@app.get("/api/stt/status")
async def get_stt_status(db: Session = Depends(get_db)):
    stt_enabled = bool(_get_setting_val(db, "stt_enabled", True))
    stt_model_size = str(_get_setting_val(db, "stt_model_size", "distil-small.en"))
    return stt_service.get_status(stt_enabled, stt_model_size)


@app.post("/api/stt/transcribe")
async def transcribe_audio(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Transcribe an uploaded push-to-talk audio recording without saving raw audio permanently."""
    stt_enabled = bool(_get_setting_val(db, "stt_enabled", True))
    if not stt_enabled:
        raise HTTPException(
            status_code=403,
            detail="Speech-to-text is disabled in Settings. Enable it in Settings > Voice & Speech.",
        )

    stt_model_size = str(_get_setting_val(db, "stt_model_size", "distil-small.en"))
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio recording received.")

    try:
        result = await stt_service.transcribe_bytes(
            audio_bytes=audio_bytes,
            filename=file.filename or "recording.webm",
            model_size=stt_model_size,
        )
        log_activity(
            "system",
            "Transcribed push-to-talk audio",
            details=f"Model: {stt_model_size}, {result['transcription_duration_ms']} ms",
            severity="info",
            db=db,
        )
        return result
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {exc}")


@app.get("/api/dashboard")
async def dashboard_overview(db: Session = Depends(get_db)):
    ollama_info = await ollama_engine.check_status()
    metrics = get_system_metrics()

    selected_setting = db.query(AppSetting).filter(AppSetting.key == "selected_model").first()
    selected_model = json.loads(selected_setting.value_json) if selected_setting else settings.default_model

    tasks = db.query(ScheduledTask).order_by(ScheduledTask.name.asc()).all()
    integrations = db.query(IntegrationConfig).all()
    recent_logs = (
        db.query(ActivityLog)
        .order_by(ActivityLog.created_at.desc())
        .limit(12)
        .all()
    )
    pending_approvals = (
        db.query(ToolActionApproval)
        .filter(ToolActionApproval.status == "pending")
        .count()
    )
    memory_count = db.query(MemoryRecord).filter(MemoryRecord.approved == True).count()
    candidate_count = db.query(MemoryRecord).filter(MemoryRecord.approved == False).count()
    conversation_count = db.query(Conversation).count()

    return {
        "ai_engine": {
            "status": "online" if ollama_info["connected"] else "disconnected",
            "selected_model": selected_model,
            "ollama": ollama_info,
        },
        "system": metrics,
        "counts": {
            "conversations": conversation_count,
            "memories_approved": memory_count,
            "memories_candidates": candidate_count,
            "active_automations": sum(1 for t in tasks if t.enabled),
            "pending_approvals": pending_approvals,
        },
        "upcoming_tasks": [_serialize_task(t) for t in tasks],
        "integrations": [
            {
                "id": i.id,
                "name": i.name,
                "category": i.category,
                "enabled": i.enabled,
                "status": i.status,
                "permissions_scope": i.permissions_scope,
                "last_verified_at": i.last_verified_at.isoformat() if i.last_verified_at else None,
            }
            for i in integrations
        ],
        "recent_activity": [
            {
                "id": a.id,
                "event_type": a.event_type,
                "severity": a.severity,
                "title": a.title,
                "details": a.details,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in recent_logs
        ],
    }


# ---------------------------------------------------------------------------
# AI Models Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/models")
async def get_models(db: Session = Depends(get_db)):
    ollama_info = await ollama_engine.check_status()
    selected_setting = db.query(AppSetting).filter(AppSetting.key == "selected_model").first()
    selected_model = json.loads(selected_setting.value_json) if selected_setting else settings.default_model
    return {
        "selected_model": selected_model,
        "ollama": ollama_info,
    }


class SelectModelRequest(BaseModel):
    model: str


@app.post("/api/models/select")
async def select_model(req: SelectModelRequest, db: Session = Depends(get_db)):
    setting = db.query(AppSetting).filter(AppSetting.key == "selected_model").first()
    if not setting:
        setting = AppSetting(key="selected_model", value_json=json.dumps(req.model), category="ai")
        db.add(setting)
    else:
        setting.value_json = json.dumps(req.model)
    db.commit()
    log_activity("system", f"Default AI model switched to {req.model}", severity="info", db=db)
    return {"selected_model": req.model}


# ---------------------------------------------------------------------------
# Conversations & Streaming Chat Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/conversations")
async def list_conversations(
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(Conversation).filter(Conversation.archived == False)
    if q and q.strip():
        term = f"%{q.strip()}%"
        matching_conv_ids = (
            db.query(Message.conversation_id)
            .filter(Message.content.ilike(term))
            .distinct()
        )
        query = query.filter(
            or_(
                Conversation.title.ilike(term),
                Conversation.id.in_(matching_conv_ids),
            )
        )
    convs = query.order_by(Conversation.pinned.desc(), Conversation.updated_at.desc()).all()
    return [_serialize_conversation(c, include_messages=False) for c in convs]


@app.post("/api/conversations")
async def create_conversation(req: ConversationCreate, db: Session = Depends(get_db)):
    selected_setting = db.query(AppSetting).filter(AppSetting.key == "selected_model").first()
    default_model = json.loads(selected_setting.value_json) if selected_setting else settings.default_model

    conv = Conversation(
        title=req.title or "New Conversation",
        model=req.model or default_model,
        system_prompt=req.system_prompt,
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return _serialize_conversation(conv, include_messages=True)


@app.get("/api/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, db: Session = Depends(get_db)):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return _serialize_conversation(conv, include_messages=True)


@app.patch("/api/conversations/{conversation_id}")
async def update_conversation(
    conversation_id: str,
    req: ConversationUpdate,
    db: Session = Depends(get_db),
):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if req.title is not None:
        conv.title = req.title.strip() or "Untitled Conversation"
    if req.model is not None:
        conv.model = req.model
    if req.pinned is not None:
        conv.pinned = req.pinned
    if req.archived is not None:
        conv.archived = req.archived
    conv.updated_at = utc_now()
    db.commit()
    db.refresh(conv)
    return _serialize_conversation(conv, include_messages=True)


@app.delete("/api/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, db: Session = Depends(get_db)):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    remove_conversation_fts(db, conversation_id)
    db.delete(conv)
    db.commit()
    return {"deleted": True, "id": conversation_id}


@app.post("/api/conversations/{conversation_id}/stop")
async def stop_conversation_generation(conversation_id: str, db: Session = Depends(get_db)):
    cancelled_ollama = ollama_engine.cancel_stream(conversation_id)
    cancelled_openai = openai_engine.cancel_stream(conversation_id)
    tts_service.cancel_session(reason="Stopped from conversation control")
    # Cancel any running AgentTask associated with this conversation
    running_tasks = (
        db.query(AgentTask)
        .filter(AgentTask.conversation_id == conversation_id, AgentTask.status.in_(["queued", "running", "awaiting_approval"]))
        .all()
    )
    for t in running_tasks:
        cancel_agent_task(db, t.id, reason="Stopped from chat")
    return {
        "cancelled": bool(cancelled_ollama or cancelled_openai or running_tasks),
        "conversation_id": conversation_id,
    }


@app.post("/api/conversations/{conversation_id}/stop-speech")
async def stop_conversation_speech_only(conversation_id: str):
    """Interrupt TTS and active text generation cleanly WITHOUT cancelling pending/protected computer operations."""
    cancelled_ollama = ollama_engine.cancel_stream(conversation_id)
    cancelled_openai = openai_engine.cancel_stream(conversation_id)
    tts_count = tts_service.cancel_session(reason="Voice barge-in interruption")
    return {
        "speech_interrupted": True,
        "tts_cancelled": tts_count,
        "stream_cancelled": bool(cancelled_ollama or cancelled_openai),
        "tasks_preserved": True,
        "conversation_id": conversation_id,
    }


@app.post("/api/conversations/{conversation_id}/messages/stream")
async def stream_conversation_message(
    conversation_id: str,
    req: ChatStreamRequest,
    db: Session = Depends(get_db),
):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # If retrying a previous assistant message, remove the old assistant message first
    if req.retry_message_id:
        old_msg = (
            db.query(Message)
            .filter(Message.id == req.retry_message_id, Message.conversation_id == conversation_id)
            .first()
        )
        if old_msg and old_msg.role == "assistant":
            db.delete(old_msg)
            db.commit()
        user_msg = (
            db.query(Message)
            .filter(Message.conversation_id == conversation_id, Message.role == "user")
            .order_by(Message.created_at.desc())
            .first()
        )
    else:
        if not req.content.strip() and not req.attachments:
            raise HTTPException(status_code=400, detail="Message content cannot be empty.")

        attachments_data = [a.model_dump() for a in req.attachments]
        user_msg = Message(
            conversation_id=conversation_id,
            role="user",
            content=req.content.strip(),
            status="completed",
            attachments_json=json.dumps(attachments_data),
        )
        db.add(user_msg)

        # Auto-title new conversations from first user message
        if len(conv.messages) <= 1 and conv.title in ("New Conversation", "Untitled Conversation"):
            clean_line = req.content.strip().splitlines()[0][:56]
            conv.title = clean_line + ("..." if len(req.content.strip()) > 56 else "")

        conv.updated_at = utc_now()
        db.commit()
        db.refresh(user_msg)

    # Extract candidate memories & natural-language automation proposals
    auto_mem_setting = db.query(AppSetting).filter(AppSetting.key == "auto_extract_memory_candidates").first()
    auto_mem = json.loads(auto_mem_setting.value_json) if auto_mem_setting else True
    extracted_candidates: List[Dict[str, Any]] = []
    forget_candidates: List[Dict[str, Any]] = []
    automation_proposal: Optional[Dict[str, Any]] = None
    clarification_note = ""

    # Determine active model early so regex NL automation pre-parsing runs only on offline Ollama fallback
    selected_setting = db.query(AppSetting).filter(AppSetting.key == "selected_model").first()
    default_model = json.loads(selected_setting.value_json) if selected_setting else settings.default_model
    active_model = req.model or conv.model or default_model
    conv.model = active_model
    use_openai = is_openai_model(str(active_model or ""))

    if req.content.strip() and not req.retry_message_id:
        if auto_mem:
            mem_res = extract_memory_candidates_from_message(db, req.content, conversation_id)
            extracted_candidates = mem_res.get("created_candidates", [])
            forget_candidates = mem_res.get("forget_candidates", [])

        # On OpenAI path, the model invokes automation.propose directly; keep regex parser as offline Ollama fallback
        if not use_openai:
            nl_prop = parse_natural_language_automation(req.content, tz_name=settings.timezone)
            if nl_prop.detected:
                if nl_prop.needs_clarification and nl_prop.clarification_question:
                    clarification_note = (
                        f"\n\n[Scheduler Note: The user asked to schedule a task, but key timing info is missing. "
                        f"Ask the user clearly: \"{nl_prop.clarification_question}\"]"
                    )
                elif not nl_prop.needs_clarification:
                    parsed_run_at = None
                    if nl_prop.run_at_iso:
                        try:
                            parsed_run_at = datetime.fromisoformat(nl_prop.run_at_iso)
                        except Exception:
                            parsed_run_at = None
                    pending_task = ScheduledTask(
                        name=nl_prop.name,
                        description=nl_prop.description,
                        task_type="routine",
                        routine_key=nl_prop.routine_key,
                        schedule_type=nl_prop.schedule_type,
                        cron_expression=nl_prop.cron_expression,
                        run_at=parsed_run_at,
                        interval_seconds=nl_prop.interval_seconds,
                        timezone=nl_prop.timezone,
                        prompt_or_config=json.dumps(nl_prop.prompt_or_config),
                        natural_language_summary=nl_prop.natural_language_summary,
                        approval_status="pending_approval",
                        source_conversation_id=conversation_id,
                        enabled=False,
                    )
                    db.add(pending_task)
                    db.commit()
                    db.refresh(pending_task)
                    automation_proposal = _serialize_task(pending_task)
                    log_activity(
                        "automation",
                        f"Proposed automation from chat: {pending_task.name}",
                        details=nl_prop.natural_language_summary,
                        severity="info",
                        source_event="chat_nl_parser",
                        status="pending_approval",
                        related_task_id=pending_task.id,
                        related_conversation_id=conversation_id,
                        db=db,
                    )

    sys_prompt_setting = db.query(AppSetting).filter(AppSetting.key == "system_prompt").first()
    base_sys_prompt = (
        conv.system_prompt
        or (json.loads(sys_prompt_setting.value_json) if sys_prompt_setting else "")
    )
    # Build retrieval query from the last 2-3 turns, not just the latest message
    recent_turn_texts = [
        (m.content or "").strip()
        for m in conv.messages[-5:]
        if m.status != "error" and m.role in ("user", "assistant") and (m.content or "").strip()
    ]
    if req.content.strip() and (not recent_turn_texts or recent_turn_texts[-1] != req.content.strip()):
        recent_turn_texts.append(req.content.strip())
    retrieval_query = " ".join(recent_turn_texts[-5:])[:1600]
    memory_context = build_memory_context_block(db, query_text=retrieval_query, limit=6)
    automation_note = ""
    if automation_proposal:
        automation_note = (
            f"\n\n[Scheduler Note: A structured automation proposal '{automation_proposal['name']}' "
            f"({automation_proposal['natural_language_summary']}) has been queued for user approval in the UI. "
            f"Summarize the proposed schedule clearly and ask the user to click 'Approve & Activate'—do not claim it is already active until approved.]"
        )
    forget_note = ""
    if forget_candidates:
        forget_note = (
            f"\n\n[Memory Note: Found {len(forget_candidates)} matching memory item(s) for the user's forget request. "
            f"List them briefly and inform the user they can confirm deletion using the prompt buttons shown.]"
        )

    use_openai = is_openai_model(str(active_model or ""))

    tool_events: List[Dict[str, Any]] = []
    tool_approvals: List[Dict[str, Any]] = []
    tool_context_block = ""
    if not use_openai and not req.retry_message_id and req.content.strip():
        try:
            tool_workflow = await run_multi_step_tool_workflow(
                db=db,
                user_message=req.content,
                conversation_id=conversation_id,
                deadline_seconds=30.0,
            )
            tool_events = tool_workflow.get("tool_events") or []
            tool_approvals = tool_workflow.get("pending_approvals") or []
            tool_context_block = tool_workflow.get("context_block") or ""
        except Exception as exc:
            logger.warning(f"Tool workflow error in chat stream: {exc}")

    # Keep system_prompt strictly static for OpenAI prompt caching; place per-turn memories & notes in turn_context
    static_system_prompt = (base_sys_prompt or "You are Baymax, a Windows 11 autonomous personal assistant.").strip()
    per_turn_context = "\n\n".join(
        part.strip()
        for part in (memory_context, tool_context_block, automation_note, clarification_note, forget_note)
        if part and part.strip()
    )
    full_system_prompt = (
        base_sys_prompt + memory_context + tool_context_block + automation_note + clarification_note + forget_note
    ).strip()

    temp_setting = db.query(AppSetting).filter(AppSetting.key == "temperature").first()
    temperature = float(json.loads(temp_setting.value_json)) if temp_setting else 0.6

    keep_alive_setting = db.query(AppSetting).filter(AppSetting.key == "ollama_keep_alive").first()
    keep_alive = str(json.loads(keep_alive_setting.value_json)) if keep_alive_setting else "10m"

    voice_mode_flag = bool(req.voice_mode)
    ollama_sys_prompt = full_system_prompt
    if voice_mode_flag and not use_openai:
        vd = str(_get_setting_val(db, "voice_response_detail", "brief"))
        vs = str(_get_setting_val(db, "voice_speech_style", "natural"))
        ollama_sys_prompt = f"{full_system_prompt}{build_voice_mode_instructions(vd, vs)}".strip()

    # Rolling conversation summarization when conversation exceeds turn/token thresholds
    db.refresh(conv)
    try:
        await maybe_update_conversation_summary(db, conv)
        db.refresh(conv)
    except Exception as exc:
        logger.debug(f"Rolling conversation summary skipped: {exc}")

    history_messages_raw, conversation_summary_block = build_conversation_history_messages(conv)

    # Build message history cleanly before entering SSE generator
    history_messages: List[Dict[str, Any]] = []
    if not use_openai:
        ollama_sys = ollama_sys_prompt
        if conversation_summary_block:
            ollama_sys = f"{ollama_sys}\n\n{conversation_summary_block}".strip()
        if ollama_sys:
            history_messages.append({"role": "system", "content": ollama_sys})
    history_messages.extend(history_messages_raw)

    # Create placeholder assistant message
    assistant_msg = Message(
        conversation_id=conversation_id,
        role="assistant",
        content="",
        model=active_model,
        status="streaming",
    )
    db.add(assistant_msg)
    db.commit()
    db.refresh(assistant_msg)

    assistant_msg_id = assistant_msg.id
    user_msg_serialized = _serialize_message(user_msg) if user_msg else None
    conv_title = conv.title
    user_goal = req.content.strip()
    desktop_mode_flag = bool(req.desktop_mode)

    async def event_generator():
        yield f"data: {json.dumps({'type': 'meta', 'user_message': user_msg_serialized, 'assistant_message_id': assistant_msg_id, 'conversation_title': conv_title, 'memory_candidates': extracted_candidates, 'forget_candidates': forget_candidates, 'automation_proposal': automation_proposal, 'tool_events': tool_events, 'tool_approvals': tool_approvals})}\n\n"

        accumulated_content: List[str] = []
        accumulated_thinking: List[str] = []
        turn_tool_activity: List[Dict[str, Any]] = []
        final_status = "completed"
        error_msg = None
        token_count = None
        duration_ms = None
        ttft_ms = None
        tokens_per_second = None
        extra_done_meta: Dict[str, Any] = {}
        stream_start_perf = time.perf_counter()

        if use_openai:
            with SessionLocal() as agent_db:
                async for ev in run_openai_agent_turn(
                    db=agent_db,
                    model=active_model,
                    conversation_id=conversation_id,
                    history_messages=history_messages,
                    system_prompt=static_system_prompt,
                    task_goal=user_goal,
                    desktop_mode=desktop_mode_flag,
                    voice_mode=voice_mode_flag,
                    turn_context=per_turn_context,
                    conversation_summary=conversation_summary_block,
                ):
                    etype = ev.get("type")
                    if etype == "token":
                        accumulated_content.append(ev["token"])
                        yield f"data: {json.dumps({'type': 'token', 'delta': ev['token']})}\n\n"
                    elif etype == "thinking":
                        accumulated_thinking.append(ev["thinking"])
                        yield f"data: {json.dumps({'type': 'thinking', 'delta': ev['thinking']})}\n\n"
                    elif etype == "tool_event":
                        yield f"data: {json.dumps({'type': 'tool_event', 'event': ev['event']})}\n\n"
                    elif etype == "tool_approval_required":
                        yield f"data: {json.dumps({'type': 'tool_approval_required', 'task_id': ev.get('task_id'), 'approval': ev.get('approval')})}\n\n"
                    elif etype == "task_update":
                        yield f"data: {json.dumps({'type': 'task_update', 'task': ev.get('task')})}\n\n"
                    elif etype == "budget_update":
                        yield f"data: {json.dumps({'type': 'budget_update', 'budget': ev.get('budget')})}\n\n"
                    elif etype == "awaiting_approval":
                        final_status = "completed"
                        if ev.get("tool_activity"):
                            turn_tool_activity = list(ev["tool_activity"])
                        if ev.get("full_response") and not accumulated_content:
                            accumulated_content.append(ev["full_response"])
                        elif ev.get("full_response"):
                            accumulated_content = [ev["full_response"]]
                        usage = ev.get("usage") or {}
                        token_count = usage.get("output_tokens")
                        duration_ms = int((time.perf_counter() - stream_start_perf) * 1000)
                        extra_done_meta = {
                            "task_id": ev.get("task_id"),
                            "awaiting_approval_id": ev.get("approval_id"),
                            "estimated_cost_usd": usage.get("estimated_cost_usd"),
                            "budget": ev.get("budget"),
                        }
                    elif etype == "cancelled":
                        final_status = "cancelled"
                        yield f"data: {json.dumps({'type': 'cancelled'})}\n\n"
                        break
                    elif etype == "error":
                        final_status = "error"
                        error_msg = ev.get("error", "OpenAI inference error")
                        create_notification(
                            category="connectivity",
                            title="ChatGPT Inference Error",
                            message=error_msg[:220],
                            severity="error",
                            dedupe_key="openai_stream_error",
                            source_type="chat",
                            source_id=conversation_id,
                        )
                        yield f"data: {json.dumps({'type': 'error', 'error': error_msg})}\n\n"
                        break
                    elif etype == "loop_complete":
                        if ev.get("tool_activity"):
                            turn_tool_activity = list(ev["tool_activity"])
                        usage = ev.get("usage") or {}
                        token_count = usage.get("output_tokens")
                        duration_ms = int((time.perf_counter() - stream_start_perf) * 1000)
                        extra_done_meta = {
                            "task_id": ev.get("task_id"),
                            "estimated_cost_usd": usage.get("estimated_cost_usd"),
                            "budget": ev.get("budget"),
                        }
        else:
            async for chunk in ollama_engine.stream_chat(
                model=active_model,
                messages=history_messages,
                stream_id=conversation_id,
                temperature=temperature,
                keep_alive=keep_alive,
                think=bool(req.think),
            ):
                ctype = chunk["type"]
                if ctype == "token":
                    accumulated_content.append(chunk["delta"])
                    yield f"data: {json.dumps({'type': 'token', 'delta': chunk['delta']})}\n\n"
                elif ctype == "thinking":
                    accumulated_thinking.append(chunk["delta"])
                    yield f"data: {json.dumps({'type': 'thinking', 'delta': chunk['delta']})}\n\n"
                elif ctype == "cancelled":
                    final_status = "cancelled"
                    yield f"data: {json.dumps({'type': 'cancelled'})}\n\n"
                    break
                elif ctype == "error":
                    final_status = "error"
                    error_msg = chunk["error"]
                    create_notification(
                        category="connectivity",
                        title="AI Inference Error",
                        message=error_msg[:220],
                        severity="error",
                        dedupe_key="ollama_stream_error",
                        source_type="chat",
                        source_id=conversation_id,
                    )
                    yield f"data: {json.dumps({'type': 'error', 'error': error_msg})}\n\n"
                    break
                elif ctype == "done":
                    token_count = chunk.get("token_count")
                    duration_ms = chunk.get("duration_ms")
                    ttft_ms = chunk.get("ttft_ms")
                    tokens_per_second = chunk.get("tokens_per_second")

        full_text = "".join(accumulated_content)
        full_thinking = "".join(accumulated_thinking)

        # Extract inline <think>...</think> if present
        if "<think>" in full_text and "</think>" in full_text:
            s_idx = full_text.find("<think>")
            e_idx = full_text.find("</think>")
            inline_think = full_text[s_idx + 7 : e_idx].strip()
            if inline_think:
                full_thinking = (full_thinking + "\n" + inline_think).strip()
            full_text = (full_text[:s_idx] + full_text[e_idx + 8 :]).strip()

        with SessionLocal() as write_db:
            msg_rec = write_db.query(Message).filter(Message.id == assistant_msg_id).first()
            conv_rec = write_db.query(Conversation).filter(Conversation.id == conversation_id).first()
            if msg_rec:
                msg_rec.content = full_text
                msg_rec.thinking = full_thinking or None
                msg_rec.tool_activity_json = json.dumps(turn_tool_activity, default=str)
                msg_rec.status = final_status
                msg_rec.error_message = error_msg
                msg_rec.token_count = token_count
                msg_rec.duration_ms = duration_ms
                msg_rec.ttft_ms = ttft_ms
                msg_rec.tokens_per_second = tokens_per_second
            if conv_rec:
                conv_rec.updated_at = utc_now()
            write_db.commit()
            if msg_rec:
                write_db.refresh(msg_rec)
                final_serialized = _serialize_message(msg_rec)
            else:
                final_serialized = None

        yield f"data: {json.dumps({'type': 'done', 'message': final_serialized, **extra_done_meta})}\n\n"

        # Background LLM memory extraction after each genuinely completed turn (skip paused-for-approval turns)
        if final_status == "completed" and user_goal and not extra_done_meta.get("awaiting_approval_id"):
            async def _bg_extract() -> None:
                try:
                    with SessionLocal() as ext_db:
                        await extract_memories_llm(
                            db=ext_db,
                            user_message=user_goal,
                            assistant_message=full_text,
                            conversation_id=conversation_id,
                        )
                except Exception as exc:
                    logger.debug(f"Background memory extraction error: {exc}")

            asyncio.create_task(_bg_extract())

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Persistent Memory Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/memories")
async def list_memories(
    q: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    approved: Optional[bool] = Query(default=None),
    include_superseded: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    query = db.query(MemoryRecord)
    if not include_superseded:
        query = query.filter(MemoryRecord.superseded_by.is_(None))
    if category and category != "all":
        norm_cat = normalize_category(category)
        # Match both normalized Phase 03 category and legacy Phase 01 alias
        matching_cats = {norm_cat, category}
        query = query.filter(MemoryRecord.category.in_(list(matching_cats)))
    if approved is not None:
        query = query.filter(MemoryRecord.approved == approved)
    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                MemoryRecord.content.ilike(term),
                MemoryRecord.category.ilike(term),
                MemoryRecord.source.ilike(term),
            )
        )
    records = query.order_by(MemoryRecord.importance.desc(), MemoryRecord.updated_at.desc()).all()
    return [_serialize_memory(r) for r in records]


@app.post("/api/memories")
async def create_memory(req: MemoryCreateRequest, db: Session = Depends(get_db)):
    if not req.content.strip():
        raise HTTPException(status_code=400, detail="Memory content cannot be empty.")
    clean_cat = req.category.strip().lower() or "custom"
    record = MemoryRecord(
        content=req.content.strip(),
        category=clean_cat,
        source=req.source,
        retention=req.retention,
        importance=max(1, min(5, req.importance)),
        approved=req.approved,
        tags_json=json.dumps(req.tags),
    )
    ensure_local_embedding(record)
    db.add(record)
    db.commit()
    db.refresh(record)
    sync_memory_fts(db, record)
    sync_core_profile_from_memory(db, record)
    db.commit()
    log_activity(
        "memory",
        f"Memory added ({record.category})",
        details=record.content[:140],
        severity="info",
        source_event=req.source,
        status="completed",
        db=db,
    )
    return _serialize_memory(record)


@app.patch("/api/memories/{memory_id}")
async def update_memory(
    memory_id: str,
    req: MemoryUpdateRequest,
    db: Session = Depends(get_db),
):
    record = db.query(MemoryRecord).filter(MemoryRecord.id == memory_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Memory record not found")
    was_approved = record.approved
    if req.content is not None:
        record.content = req.content.strip()
        record.embedding_blob = None
        ensure_local_embedding(record)
    if req.category is not None:
        record.category = normalize_category(req.category)
    if req.retention is not None:
        record.retention = req.retention
    if req.importance is not None:
        record.importance = max(1, min(5, req.importance))
    if req.tags is not None:
        record.tags_json = json.dumps([str(t).strip().lower() for t in req.tags if str(t).strip()])
    if req.approved is True and not was_approved:
        approve_memory_record(db, record)
    else:
        if req.approved is not None:
            record.approved = req.approved
        record.updated_at = utc_now()
        db.commit()
        db.refresh(record)
        sync_memory_fts(db, record)
        sync_core_profile_from_memory(db, record)
        db.commit()
    if not was_approved and record.approved:
        log_activity(
            "memory",
            "Memory added with user approval",
            details=record.content[:140],
            severity="success",
            source_event="user_approval",
            status="completed",
            db=db,
        )
    return _serialize_memory(record)


@app.delete("/api/memories/{memory_id}")
async def delete_memory(memory_id: str, db: Session = Depends(get_db)):
    record = db.query(MemoryRecord).filter(MemoryRecord.id == memory_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Memory record not found")
    remove_memory_fts(db, memory_id)
    db.delete(record)
    db.commit()
    log_activity(
        "memory",
        f"Deleted memory record {memory_id[:8]}",
        severity="info",
        source_event="user_delete",
        status="completed",
        db=db,
    )
    return {"deleted": True, "id": memory_id}


@app.post("/api/memories/batch")
async def batch_decide_memories(req: MemoryBatchRequest, db: Session = Depends(get_db)):
    action = req.action.strip().lower()
    if action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="Action must be 'approve' or 'reject'.")
    if not req.ids:
        return {"action": action, "processed": 0}

    records = db.query(MemoryRecord).filter(MemoryRecord.id.in_(req.ids)).all()
    processed = 0
    for rec in records:
        if action == "approve":
            approve_memory_record(db, rec)
            processed += 1
        else:
            remove_memory_fts(db, rec.id)
            db.delete(rec)
            processed += 1
    if action == "reject":
        db.commit()
    log_activity(
        "memory",
        f"Batch {action}d {processed} memory candidate(s)",
        severity="success" if action == "approve" else "info",
        source_event="memory_inbox_batch",
        status="completed",
        db=db,
    )
    return {"action": action, "processed": processed}


@app.post("/api/memories/consolidate")
async def trigger_memory_consolidation(db: Session = Depends(get_db)):
    return consolidate_memories(db, force_weekly_digest=False)


# ---------------------------------------------------------------------------
# Automations & Scheduler Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/automations")
async def list_automations(db: Session = Depends(get_db)):
    tasks = db.query(ScheduledTask).order_by(ScheduledTask.created_at.asc()).all()
    executions = (
        db.query(TaskExecution)
        .order_by(TaskExecution.started_at.desc())
        .limit(50)
        .all()
    )
    paused = bool(_get_setting_val(db, "automations_paused", False))
    return {
        "tasks": [_serialize_task(t) for t in tasks],
        "executions": [_serialize_execution(e) for e in executions],
        "paused": paused,
    }


@app.post("/api/automations")
async def create_automation(req: TaskCreateRequest, db: Session = Depends(get_db)):
    if req.routine_key == "canvas_monitor" and req.enabled:
        canvas_int = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
        if not canvas_int or canvas_int.status != "connected":
            raise HTTPException(
                status_code=400,
                detail="Canvas LMS integration must be authenticated before enabling Canvas monitoring.",
            )

    parsed_run_at = None
    if req.run_at:
        try:
            parsed_run_at = datetime.fromisoformat(req.run_at)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid ISO datetime for run_at.")

    task = ScheduledTask(
        name=req.name.strip(),
        description=req.description.strip(),
        task_type="routine",
        routine_key=req.routine_key,
        schedule_type=req.schedule_type,
        cron_expression=req.cron_expression.strip(),
        run_at=parsed_run_at,
        interval_seconds=req.interval_seconds,
        timezone=req.timezone,
        prompt_or_config=json.dumps(req.prompt_or_config),
        natural_language_summary=req.natural_language_summary,
        approval_status="approved",
        enabled=req.enabled,
        notify_on_completion=req.notify_on_completion,
        notify_on_failure=req.notify_on_failure,
        max_retries=max(0, min(5, req.max_retries)),
        timeout_seconds=max(10, min(600, req.timeout_seconds)),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    baymax_scheduler.reload_jobs_from_db()
    db.refresh(task)
    log_activity(
        "automation",
        f"Created scheduled task: {task.name}",
        details=task.natural_language_summary or task.cron_expression,
        severity="info",
        source_event="user_create",
        status="completed",
        related_task_id=task.id,
        db=db,
    )
    return _serialize_task(task)


@app.post("/api/automations/{task_id}/approve")
async def approve_proposed_automation(
    task_id: str,
    req: TaskApprovalRequest,
    db: Session = Depends(get_db),
):
    task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Scheduled task not found")

    if req.approve:
        if task.routine_key == "canvas_monitor":
            canvas_int = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
            if not canvas_int or canvas_int.status != "connected":
                raise HTTPException(
                    status_code=400,
                    detail="Canvas LMS integration must be authenticated before activating Canvas monitoring.",
                )
        task.approval_status = "approved"
        task.enabled = True
        log_activity(
            "automation",
            f"Approved & activated automation: {task.name}",
            details=task.natural_language_summary or task.description,
            severity="success",
            source_event="user_approval",
            status="completed",
            related_task_id=task.id,
            db=db,
        )
    else:
        task.approval_status = "rejected"
        task.enabled = False
        log_activity(
            "automation",
            f"Rejected proposed automation: {task.name}",
            severity="info",
            source_event="user_rejection",
            status="rejected",
            related_task_id=task.id,
            db=db,
        )

    task.updated_at = utc_now()
    db.commit()
    baymax_scheduler.reload_jobs_from_db()
    db.refresh(task)
    return _serialize_task(task)


@app.post("/api/automations/pause-all")
async def pause_all_automations(db: Session = Depends(get_db)):
    row = db.query(AppSetting).filter(AppSetting.key == "automations_paused").first()
    if not row:
        row = AppSetting(key="automations_paused", value_json=json.dumps(True), category="automation")
        db.add(row)
    else:
        row.value_json = json.dumps(True)
    db.commit()
    baymax_scheduler.reload_jobs_from_db()
    log_activity(
        "automation",
        "Emergency pause: All automations paused",
        severity="warning",
        source_event="emergency_pause",
        status="paused",
        db=db,
    )
    create_notification(
        category="warning",
        title="All Automations Paused",
        message="Emergency automation pause is active. Scheduled jobs will not run until resumed.",
        severity="warning",
        dedupe_key="emergency_pause",
        source_type="automation",
        db=db,
    )
    return {"paused": True}


@app.post("/api/automations/resume-all")
async def resume_all_automations(db: Session = Depends(get_db)):
    row = db.query(AppSetting).filter(AppSetting.key == "automations_paused").first()
    if not row:
        row = AppSetting(key="automations_paused", value_json=json.dumps(False), category="automation")
        db.add(row)
    else:
        row.value_json = json.dumps(False)
    db.commit()
    baymax_scheduler.reload_jobs_from_db()
    log_activity(
        "automation",
        "Resumed scheduled automations",
        severity="success",
        source_event="resume_all",
        status="completed",
        db=db,
    )
    return {"paused": False}


@app.patch("/api/automations/{task_id}")
async def update_automation(
    task_id: str,
    req: TaskUpdateRequest,
    db: Session = Depends(get_db),
):
    task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Scheduled task not found")
    if req.enabled is True and task.routine_key == "canvas_monitor":
        canvas_int = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
        if not canvas_int or canvas_int.status != "connected":
            raise HTTPException(
                status_code=400,
                detail="Canvas LMS integration must be connected before enabling Canvas monitoring.",
            )
    if req.name is not None:
        task.name = req.name.strip()
    if req.description is not None:
        task.description = req.description.strip()
    if req.schedule_type is not None:
        task.schedule_type = req.schedule_type
    if req.cron_expression is not None:
        task.cron_expression = req.cron_expression.strip()
    if req.run_at is not None:
        task.run_at = datetime.fromisoformat(req.run_at)
    if req.interval_seconds is not None:
        task.interval_seconds = req.interval_seconds
    if req.enabled is not None:
        task.enabled = req.enabled
    if req.prompt_or_config is not None:
        task.prompt_or_config = json.dumps(req.prompt_or_config)
    if req.notify_on_completion is not None:
        task.notify_on_completion = req.notify_on_completion
    if req.notify_on_failure is not None:
        task.notify_on_failure = req.notify_on_failure
    if req.max_retries is not None:
        task.max_retries = max(0, min(5, req.max_retries))
    if req.timeout_seconds is not None:
        task.timeout_seconds = max(10, min(600, req.timeout_seconds))
    task.updated_at = utc_now()
    db.commit()
    baymax_scheduler.reload_jobs_from_db()
    db.refresh(task)
    return _serialize_task(task)


@app.delete("/api/automations/{task_id}")
async def delete_automation(task_id: str, db: Session = Depends(get_db)):
    task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Scheduled task not found")
    db.delete(task)
    db.commit()
    baymax_scheduler.reload_jobs_from_db()
    log_activity(
        "automation",
        f"Deleted scheduled task: {task.name}",
        severity="info",
        source_event="user_delete",
        status="completed",
        db=db,
    )
    return {"deleted": True, "id": task_id}


@app.post("/api/automations/{task_id}/run")
async def trigger_automation_now(task_id: str, trigger_type: str = "manual"):
    result = await baymax_scheduler.execute_task_wrapper(task_id, trigger_type=trigger_type)
    return result


# ---------------------------------------------------------------------------
# Proactive Notifications & Activity Timeline Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/notifications")
async def list_notifications(
    include_dismissed: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    query = db.query(NotificationItem)
    if not include_dismissed:
        query = query.filter(NotificationItem.dismissed == False)
    items = query.order_by(NotificationItem.created_at.desc()).limit(60).all()
    unread_count = (
        db.query(NotificationItem)
        .filter(NotificationItem.read == False, NotificationItem.dismissed == False)
        .count()
    )
    return {
        "unread_count": unread_count,
        "quiet_hours_active": is_in_quiet_hours(db),
        "notifications": [serialize_notification(n) for n in items],
    }


@app.post("/api/notifications/{notification_id}/read")
async def mark_notification_read(notification_id: str, db: Session = Depends(get_db)):
    item = db.query(NotificationItem).filter(NotificationItem.id == notification_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Notification not found")
    item.read = True
    db.commit()
    return serialize_notification(item)


@app.post("/api/notifications/read-all")
async def mark_all_notifications_read(db: Session = Depends(get_db)):
    db.query(NotificationItem).filter(NotificationItem.read == False).update({"read": True})
    db.commit()
    return {"ok": True}


@app.post("/api/notifications/{notification_id}/dismiss")
async def dismiss_notification(notification_id: str, db: Session = Depends(get_db)):
    item = db.query(NotificationItem).filter(NotificationItem.id == notification_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Notification not found")
    item.dismissed = True
    item.read = True
    db.commit()
    return {"dismissed": True, "id": notification_id}


@app.delete("/api/notifications/clear")
async def clear_notifications(db: Session = Depends(get_db)):
    db.query(NotificationItem).update({"dismissed": True, "read": True})
    db.commit()
    return {"cleared": True}


@app.get("/api/activity")
async def get_activity_timeline(
    event_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
):
    query = db.query(ActivityLog)
    if event_type and event_type != "all":
        query = query.filter(ActivityLog.event_type == event_type)
    if status and status != "all":
        query = query.filter(ActivityLog.status == status)
    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                ActivityLog.title.ilike(term),
                ActivityLog.details.ilike(term),
                ActivityLog.error_details.ilike(term),
            )
        )
    rows = query.order_by(ActivityLog.created_at.desc()).limit(limit).all()
    return [_serialize_activity(a) for a in rows]


# ---------------------------------------------------------------------------
# Tool Execution & Permission Approvals Endpoints
# ---------------------------------------------------------------------------

def _serialize_tool_approval(a: ToolActionApproval) -> Dict[str, Any]:
    return {
        "id": a.id,
        "tool_id": a.tool_id,
        "tool_name": a.tool_name,
        "permission_level": a.permission_level,
        "permission_decision": a.permission_decision,
        "trigger_source": a.trigger_source,
        "parameters": json.loads(a.parameters_json or "{}"),
        "reason": a.reason,
        "status": a.status,
        "summary": a.summary,
        "duration_ms": a.duration_ms,
        "result": json.loads(a.result_json) if a.result_json else None,
        "error_message": a.error_message,
        "expires_at": a.expires_at.isoformat() if a.expires_at else None,
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
    }


@app.get("/api/tools")
async def get_tools_and_approvals(db: Session = Depends(get_db)):
    approvals = (
        db.query(ToolActionApproval)
        .order_by(ToolActionApproval.created_at.desc())
        .limit(80)
        .all()
    )
    external_tools_enabled = bool(_get_setting_val(db, "external_tools_enabled", True))
    return {
        "tools": list_registered_tools(),
        "approvals": [_serialize_tool_approval(a) for a in approvals],
        "external_tools_enabled": external_tools_enabled,
        "active_tools": list(ACTIVE_TOOL_EXECUTIONS.values()),
    }


@app.post("/api/tools/invoke")
async def invoke_tool_endpoint(req: ToolInvocationRequest, db: Session = Depends(get_db)):
    try:
        return await request_or_execute_tool(
            db=db,
            tool_id=req.tool_id,
            parameters=req.parameters,
            reason=req.reason,
            conversation_id=req.conversation_id,
            trigger_source="api",
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=redact_secrets(str(exc)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc)))
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=redact_secrets(str(exc)))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=redact_secrets(str(exc)))


@app.post("/api/tools/approvals/{approval_id}/decide")
async def decide_approval_endpoint(
    approval_id: str,
    req: ToolApprovalDecisionRequest,
    db: Session = Depends(get_db),
):
    try:
        decision = await decide_tool_approval(db=db, approval_id=approval_id, approve=req.approve)
        paused_task = db.query(AgentTask).filter(AgentTask.pending_approval_id == approval_id).first()
        if paused_task:
            approval_rec = db.query(ToolActionApproval).filter(ToolActionApproval.id == approval_id).first()
            resumed = await resume_agent_task_after_approval(db, paused_task.id, approval_rec, decision)
            if resumed.get("response") and paused_task.conversation_id:
                follow_msg = Message(
                    conversation_id=paused_task.conversation_id,
                    role="assistant",
                    content=resumed["response"],
                    model=DEFAULT_OPENAI_MODEL,
                    status="completed",
                )
                db.add(follow_msg)
                db.commit()
            return {**decision, "agent_resume": resumed}
        return decision
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=redact_secrets(str(exc)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc)))
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=redact_secrets(str(exc)))


@app.post("/api/tools/global-toggle")
async def toggle_external_tools(req: GlobalToolsToggleRequest, db: Session = Depends(get_db)):
    row = db.query(AppSetting).filter(AppSetting.key == "external_tools_enabled").first()
    if row:
        row.value_json = json.dumps(bool(req.enabled))
    else:
        db.add(AppSetting(key="external_tools_enabled", value_json=json.dumps(bool(req.enabled))))
    db.commit()
    log_activity(
        "tool",
        f"External AI tools {'enabled' if req.enabled else 'paused'} globally",
        severity="info" if req.enabled else "warning",
        db=db,
    )
    return {"external_tools_enabled": bool(req.enabled)}


@app.delete("/api/tools/history")
async def clear_tool_history(db: Session = Depends(get_db)):
    deleted = (
        db.query(ToolActionApproval)
        .filter(ToolActionApproval.status != "pending")
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"deleted": deleted}


# ---------------------------------------------------------------------------
# Integrations Endpoints
# ---------------------------------------------------------------------------

GOOGLE_INTEGRATION_IDS = {"gmail", "google_calendar", "google_drive"}


@app.get("/api/integrations")
async def list_integrations(db: Session = Depends(get_db)):
    records = db.query(IntegrationConfig).all()
    google_cfg = get_google_client_config()
    oauth_tokens = None
    try:
        from backend.security.credentials import get_json_secret
        oauth_tokens = get_json_secret("google_oauth_tokens")
    except Exception:
        oauth_tokens = None

    result = []
    for r in records:
        if r.id in GOOGLE_INTEGRATION_IDS:
            has_secret = bool(oauth_tokens and oauth_tokens.get("refresh_token"))
        else:
            has_secret = bool(get_secret(f"integration_{r.id}"))
        result.append(
            {
                "id": r.id,
                "name": r.name,
                "category": r.category,
                "enabled": r.enabled,
                "status": r.status,
                "permissions_scope": r.permissions_scope,
                "account_identifier": r.account_identifier,
                "granted_scopes": json.loads(r.granted_scopes_json or "[]"),
                "config": json.loads(r.config_json or "{}"),
                "has_stored_credential": has_secret,
                "oauth_client_configured": bool(google_cfg and google_cfg.get("client_id"))
                if r.id in GOOGLE_INTEGRATION_IDS
                else None,
                "oauth_redirect_uri": get_redirect_uri() if r.id in GOOGLE_INTEGRATION_IDS else None,
                "last_verified_at": r.last_verified_at.isoformat() if r.last_verified_at else None,
                "last_synced_at": r.last_synced_at.isoformat() if r.last_synced_at else None,
                "last_error": r.last_error,
            }
        )
    return result


@app.post("/api/integrations/{integration_id}/configure")
async def configure_integration(
    integration_id: str,
    req: IntegrationConfigureRequest,
    db: Session = Depends(get_db),
):
    rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == integration_id).first()
    if not rec:
        raise HTTPException(status_code=404, detail="Integration not found")

    current_cfg = json.loads(rec.config_json or "{}")
    current_cfg.update(req.config)
    rec.config_json = json.dumps(current_cfg)

    if req.secret_token is not None:
        if req.secret_token.strip():
            store_secret(f"integration_{integration_id}", req.secret_token.strip())
        else:
            delete_secret(f"integration_{integration_id}")

    if integration_id == "canvas_lms":
        token = get_secret("integration_canvas_lms")
        base_url = current_cfg.get("base_url", "")
        if base_url and token:
            try:
                verification = await verify_canvas_connection(base_url, token)
                rec.status = "connected"
                rec.enabled = True if req.enabled is None else req.enabled
                rec.account_identifier = verification.get("user_name")
                rec.last_verified_at = utc_now()
                rec.last_error = None
                current_cfg["verified_user"] = verification["user_name"]
                current_cfg["active_courses"] = verification["courses"]
                rec.config_json = json.dumps(current_cfg)
                log_activity("integration", f"Verified Canvas LMS for {verification['user_name']}", severity="success", db=db)
            except Exception as exc:
                rec.status = "error"
                rec.enabled = False
                rec.last_error = redact_secrets(str(exc))
        else:
            rec.status = "not_configured" if not base_url else "authentication_required"
            rec.enabled = False
    elif integration_id == "local_files":
        rec.enabled = True if req.enabled is None else req.enabled
        rec.status = "connected" if rec.enabled else "disconnected"
        rec.last_verified_at = utc_now()
        rec.last_error = None
    elif integration_id in GOOGLE_INTEGRATION_IDS:
        google_cfg = get_google_client_config()
        if req.enabled is False:
            rec.enabled = False
            if rec.status == "connected":
                rec.status = "disconnected"
        elif not google_cfg or not google_cfg.get("client_id"):
            rec.status = "not_configured"
            rec.enabled = False
            rec.last_error = "Google OAuth client ID is not configured yet."
        elif rec.status != "connected":
            rec.status = "authentication_required"
            rec.enabled = False
            rec.last_error = "Complete Google OAuth sign-in to connect."
        else:
            rec.enabled = True

    db.commit()
    db.refresh(rec)
    invalidate_tool_schema_cache()
    invalidate_turn_context_cache()
    return {
        "id": rec.id,
        "status": rec.status,
        "enabled": rec.enabled,
        "account_identifier": rec.account_identifier,
        "granted_scopes": json.loads(rec.granted_scopes_json or "[]"),
        "config": json.loads(rec.config_json or "{}"),
        "last_verified_at": rec.last_verified_at.isoformat() if rec.last_verified_at else None,
        "last_synced_at": rec.last_synced_at.isoformat() if rec.last_synced_at else None,
        "last_error": rec.last_error,
    }


@app.post("/api/integrations/canvas_lms/sync")
async def sync_canvas_endpoint(db: Session = Depends(get_db)):
    try:
        overview = await sync_canvas_and_diff(db, notify_changes=True)
        changes = overview.get("changes") or {}
        changes_detected = (
            changes.get("new_assignments", [])
            + changes.get("changed_deadlines", [])
            + changes.get("new_announcements", [])
        )
        return {
            "synced_at": overview.get("retrieved_at"),
            "courses_count": len(overview.get("courses") or []),
            "assignments_count": len(overview.get("assignments") or []),
            "announcements_count": len(overview.get("announcements") or []),
            "changes_detected": changes_detected,
            "overview": overview,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc)))


@app.get("/api/integrations/canvas_lms/overview")
async def get_canvas_overview(db: Session = Depends(get_db)):
    rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
    snap = db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").first()
    payload = json.loads(snap.payload_json or "{}") if snap else {}
    raw_assign = payload.get("assignments") or []
    assignments = list(raw_assign.values()) if isinstance(raw_assign, dict) else list(raw_assign)
    raw_courses = payload.get("courses") or []
    courses = list(raw_courses.values()) if isinstance(raw_courses, dict) else list(raw_courses)
    now_iso = utc_now().isoformat()
    upcoming = payload.get("upcoming_assignments") or sorted(
        [a for a in assignments if (a.get("due_at_utc") or a.get("due_at")) and str(a.get("due_at_utc") or a.get("due_at")) >= now_iso],
        key=lambda item: str(item.get("due_at_utc") or item.get("due_at")),
    )
    overdue = payload.get("overdue_assignments") or sorted(
        [
            a
            for a in assignments
            if (a.get("due_at_utc") or a.get("due_at"))
            and str(a.get("due_at_utc") or a.get("due_at")) < now_iso
            and a.get("workflow_state") not in {"submitted", "graded"}
        ],
        key=lambda item: str(item.get("due_at_utc") or item.get("due_at")),
        reverse=True,
    )
    return {
        "status": rec.status if rec else "not_configured",
        "account_identifier": rec.account_identifier if rec else None,
        "last_synced_at": rec.last_synced_at.isoformat() if rec and rec.last_synced_at else None,
        "courses": courses,
        "upcoming_assignments": upcoming[:15],
        "overdue_assignments": overdue[:10],
        "announcements": payload.get("announcements") or [],
    }


@app.post("/api/integrations/google/client")
async def save_google_oauth_client(req: GoogleClientConfigRequest, db: Session = Depends(get_db)):
    try:
        save_google_client_config(req.client_id, req.client_secret)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    for gid in GOOGLE_INTEGRATION_IDS:
        rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == gid).first()
        if rec and rec.status == "not_configured":
            rec.status = "authentication_required"
            rec.last_error = "OAuth client saved. Click Connect Google Account to authorize."
    db.commit()
    log_activity("integration", "Saved Google OAuth desktop client configuration", severity="info", db=db)
    return {"saved": True, "redirect_uri": get_redirect_uri()}


@app.post("/api/integrations/google/start-oauth")
async def start_google_oauth(req: GoogleStartOAuthRequest):
    try:
        return build_pkce_authorization_url(
            requested_services=req.services,
            include_write_scopes=req.include_write_scopes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/integrations/google/callback")
async def google_oauth_callback(
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    if error:
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0a0b0e;color:#f4f4f5;padding:32px'>"
            f"<h2>Google Authorization Cancelled / Failed</h2>"
            f"<p style='color:#fbbf24'>{redact_secrets(error)}</p>"
            f"<p>You can close this tab and return to Baymax.</p></body></html>",
            status_code=400,
        )
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth code or state parameter.")

    try:
        result = await exchange_google_code(code=code, state=state)
    except Exception as exc:
        msg = redact_secrets(str(exc))
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0a0b0e;color:#f4f4f5;padding:32px'>"
            f"<h2>Google OAuth Exchange Failed</h2>"
            f"<p style='color:#f87171'>{msg}</p>"
            f"<p>You can close this tab and retry from Baymax Integrations.</p></body></html>",
            status_code=400,
        )

    granted_scopes = result.get("scopes") or []
    account = result.get("account_email") or "Google Account"
    scope_set = set(granted_scopes)
    now = utc_now()

    service_scope_checks = {
        "google_calendar": {"https://www.googleapis.com/auth/calendar.readonly", "https://www.googleapis.com/auth/calendar.events"},
        "gmail": {"https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose", "https://www.googleapis.com/auth/gmail.send"},
        "google_drive": {"https://www.googleapis.com/auth/drive.readonly", "https://www.googleapis.com/auth/drive.file"},
    }
    connected_services = []
    for gid, expected_scopes in service_scope_checks.items():
        rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == gid).first()
        if not rec:
            continue
        if scope_set & expected_scopes:
            rec.status = "connected"
            rec.enabled = True
            rec.account_identifier = account
            rec.granted_scopes_json = json.dumps(granted_scopes)
            rec.last_verified_at = now
            rec.last_error = None
            connected_services.append(gid)
        else:
            rec.status = "limited_permissions"
            rec.enabled = False
            rec.account_identifier = account
            rec.granted_scopes_json = json.dumps(granted_scopes)

    db.commit()
    log_activity(
        "integration",
        f"Connected Google OAuth ({account})",
        details=f"Services connected: {', '.join(connected_services) or 'none'}",
        severity="success",
        db=db,
    )
    return HTMLResponse(
        f"<html><body style='font-family:sans-serif;background:#0a0b0e;color:#f4f4f5;padding:32px'>"
        f"<h2 style='color:#34d399'>Google Account Connected to Baymax</h2>"
        f"<p>Signed in as <strong>{account}</strong></p>"
        f"<p>Connected services: {', '.join(connected_services) or 'profile only'}</p>"
        f"<p>You may close this browser window and return to Baymax.</p></body></html>"
    )


@app.post("/api/integrations/{integration_id}/disconnect")
async def disconnect_integration(integration_id: str, db: Session = Depends(get_db)):
    rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == integration_id).first()
    if not rec:
        raise HTTPException(status_code=404, detail="Integration not found")

    if integration_id == "canvas_lms":
        delete_secret("integration_canvas_lms")
        rec.status = "disconnected"
        rec.enabled = False
        rec.account_identifier = None
        rec.last_error = None
    elif integration_id in GOOGLE_INTEGRATION_IDS:
        await revoke_and_disconnect_google()
        for gid in GOOGLE_INTEGRATION_IDS:
            g_rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == gid).first()
            if g_rec:
                g_rec.status = "disconnected"
                g_rec.enabled = False
                g_rec.account_identifier = None
                g_rec.granted_scopes_json = "[]"
                g_rec.last_error = None
    elif integration_id == "local_files":
        rec.enabled = False
        rec.status = "disconnected"

    db.commit()
    invalidate_tool_schema_cache()
    invalidate_turn_context_cache()
    log_activity("integration", f"Disconnected integration: {rec.name}", severity="info", db=db)
    return {"disconnected": True, "id": integration_id}


# ---------------------------------------------------------------------------
# System Telemetry & Settings Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/system")
async def system_details(db: Session = Depends(get_db)):
    ollama_info = await ollama_engine.check_status()
    metrics = get_system_metrics()
    logs = read_recent_logs(150)
    activities = (
        db.query(ActivityLog)
        .order_by(ActivityLog.created_at.desc())
        .limit(30)
        .all()
    )
    return {
        "metrics": metrics,
        "ollama": ollama_info,
        "logs": logs,
        "activities": [
            {
                "id": a.id,
                "event_type": a.event_type,
                "severity": a.severity,
                "title": a.title,
                "details": a.details,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in activities
        ],
    }


@app.post("/api/system/reload-scheduler")
async def reload_scheduler_endpoint(db: Session = Depends(get_db)):
    baymax_scheduler.reload_jobs_from_db()
    log_activity("system", "Autonomous task scheduler reloaded", severity="info", db=db)
    return {"reloaded": True}


@app.get("/api/settings")
async def get_all_settings(db: Session = Depends(get_db)):
    settings_dict = get_all_cached_settings(db)
    settings_dict["has_cloud_api_key"] = bool(get_secret("cloud_provider_api_key"))
    settings_dict["has_openai_api_key"] = has_openai_api_key()
    settings_dict["has_picovoice_access_key"] = bool(get_secret("picovoice_access_key"))
    return settings_dict


@app.put("/api/settings")
async def update_settings(req: SettingsUpdateRequest, db: Session = Depends(get_db)):
    voice_dirty = False
    for key, val in req.updates.items():
        if key.startswith("voice_") or key.startswith("stt_"):
            voice_dirty = True
        row = db.query(AppSetting).filter(AppSetting.key == key).first()
        if not row:
            row = AppSetting(key=key, value_json=json.dumps(val), category="general")
            db.add(row)
        else:
            row.value_json = json.dumps(val)
            row.updated_at = utc_now()

        if key == "ollama_base_url" and isinstance(val, str) and val.strip():
            ollama_engine.set_base_url(val.strip())

    if req.cloud_api_key is not None:
        if req.cloud_api_key.strip():
            store_secret("cloud_provider_api_key", req.cloud_api_key.strip())
        else:
            delete_secret("cloud_provider_api_key")

    db.commit()
    invalidate_settings_cache()
    invalidate_tool_schema_cache()
    if voice_dirty:
        voice_coordinator.reload_from_db()
    log_activity("system", "Updated Baymax application settings", severity="info", db=db)
    return await get_all_settings(db)


# ---------------------------------------------------------------------------
# Minecraft Server, Unified Logs & Persistent Workspace Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/minecraft")
async def get_minecraft_status(
    include_logs: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    return await collect_minecraft_telemetry(db, include_logs=include_logs)


@app.get("/api/minecraft/discover")
async def discover_minecraft_endpoint():
    return discover_local_minecraft_server()


@app.put("/api/minecraft/config")
async def update_minecraft_config_endpoint(
    req: MinecraftConfigRequest,
    db: Session = Depends(get_db),
):
    cfg = save_minecraft_config(
        db,
        req.model_dump(exclude={"rcon_password"}),
        rcon_password=req.rcon_password,
    )
    log_activity("minecraft", "Updated Minecraft server monitoring config", severity="info", db=db)
    return cfg


@app.post("/api/minecraft/control")
async def control_minecraft_endpoint(
    req: MinecraftControlRequest,
    db: Session = Depends(get_db),
):
    try:
        return await control_minecraft_server(db, action=req.action, confirm=req.confirm)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/minecraft/command")
async def run_minecraft_command_endpoint(
    req: MinecraftCommandRequest,
    db: Session = Depends(get_db),
):
    try:
        return await run_minecraft_command(db, req.command)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/logs/unified")
async def get_unified_logs_endpoint(
    sources: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default="all"),
    q: Optional[str] = Query(default=None),
    since_minutes: Optional[int] = Query(default=None),
    include_mc_history: bool = Query(default=False),
    limit: int = Query(default=350, ge=20, le=1000),
    db: Session = Depends(get_db),
):
    src_list = [s.strip() for s in sources.split(",") if s.strip()] if sources else None
    return query_unified_logs(
        db=db,
        sources=src_list,
        severity=severity,
        query=q,
        since_minutes=since_minutes,
        include_mc_history=include_mc_history,
        limit=limit,
    )


@app.get("/api/workspace")
async def get_workspace_layout(db: Session = Depends(get_db)):
    row = db.query(AppSetting).filter(AppSetting.key == "ui_workspace_v2").first()
    if not row:
        return {"workspace": None}
    try:
        return {"workspace": json.loads(row.value_json)}
    except Exception:
        return {"workspace": None}


@app.put("/api/workspace")
async def save_workspace_layout(
    req: WorkspaceUpdateRequest,
    db: Session = Depends(get_db),
):
    row = db.query(AppSetting).filter(AppSetting.key == "ui_workspace_v2").first()
    if row:
        row.value_json = json.dumps(req.workspace)
        row.updated_at = utc_now()
    else:
        db.add(AppSetting(key="ui_workspace_v2", value_json=json.dumps(req.workspace), category="ui"))
    db.commit()
    return {"saved": True, "workspace": req.workspace}


# ---------------------------------------------------------------------------
# OpenAI (ChatGPT) API Key, $10/mo Budget, Computer Control & Agent Tasks
# ---------------------------------------------------------------------------

@app.post("/api/ai/openai/key")
async def save_openai_key_endpoint(req: OpenAIKeyRequest, db: Session = Depends(get_db)):
    saved = save_openai_api_key(req.api_key)
    configured = has_openai_api_key()
    log_activity(
        "system",
        "OpenAI ChatGPT API key updated" if req.api_key and req.api_key.strip() else "OpenAI API key cleared",
        severity="info",
        db=db,
    )
    return {"saved": saved, "api_key_configured": configured, "models": OPENAI_SUPPORTED_MODELS}


@app.post("/api/ai/openai/test")
async def test_openai_endpoint(req: Optional[OpenAITestRequest] = None, db: Session = Depends(get_db)):
    target = req.model if req and req.model else DEFAULT_OPENAI_MODEL
    return await openai_engine.test_connection(db, model=target)


@app.get("/api/ai/budget")
async def get_ai_budget_endpoint(limit: int = Query(default=25, ge=1, le=100), db: Session = Depends(get_db)):
    summary = get_budget_summary(db)
    recent_rows = (
        db.query(ApiUsageLog)
        .order_by(ApiUsageLog.created_at.desc())
        .limit(limit)
        .all()
    )
    history = [
        {
            "id": r.id,
            "model": r.model,
            "task_id": r.task_id,
            "conversation_id": r.conversation_id,
            "input_tokens": r.input_tokens,
            "output_tokens": r.output_tokens,
            "cache_read_tokens": r.cache_read_tokens,
            "cache_write_tokens": r.cache_write_tokens,
            "estimated_cost_usd": round(float(r.estimated_cost_usd or 0.0), 6),
            "prompt_tier": r.prompt_tier,
            "duration_ms": r.duration_ms,
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in recent_rows
    ]
    return {"summary": summary, "recent_usage": history}


@app.get("/api/agent/tasks")
async def list_agent_tasks_endpoint(limit: int = Query(default=25, ge=1, le=100), db: Session = Depends(get_db)):
    return {
        "tasks": list_agent_tasks(db, limit=limit),
        "emergency_stop": dict(EMERGENCY_STOP_STATE),
    }


@app.post("/api/agent/tasks")
async def run_agent_task_endpoint(req: AgentTaskRequest, db: Session = Depends(get_db)):
    if not req.goal.strip():
        raise HTTPException(status_code=400, detail="Goal cannot be empty.")
    return await run_openai_agent_task_sync(
        db=db,
        goal=req.goal.strip(),
        conversation_id=req.conversation_id,
        desktop_mode=req.desktop_mode,
    )


@app.post("/api/agent/tasks/{task_id}/cancel")
async def cancel_agent_task_endpoint(task_id: str, db: Session = Depends(get_db)):
    task = cancel_agent_task(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Agent task not found.")
    return {"cancelled": True, "task": task}


@app.get("/api/agent/emergency-stop")
async def get_emergency_stop_status():
    return dict(EMERGENCY_STOP_STATE)


@app.post("/api/agent/emergency-stop")
async def trigger_emergency_stop_endpoint(
    req: Optional[EmergencyStopRequest] = None,
    db: Session = Depends(get_db),
):
    reason = req.reason if req else "User triggered Emergency STOP"
    stopped_count = cancel_all_running_tasks(db, reason=reason)
    ollama_engine.cancel_all() if hasattr(ollama_engine, "cancel_all") else None
    tts_service.cancel_session(reason=reason)
    state = trigger_emergency_stop(db=db, reason=reason)
    return {"emergency_stop": state, "cancelled_tasks": stopped_count}


@app.post("/api/agent/resume")
async def clear_emergency_stop_endpoint(db: Session = Depends(get_db)):
    state = clear_emergency_stop(db=db)
    return {"emergency_stop": state}


@app.post("/api/computer/screenshot")
async def capture_screen_endpoint(monitor_index: int = Query(default=1, ge=1, le=4)):
    from backend.computer.desktop import capture_screenshot
    return await asyncio.to_thread(capture_screenshot, monitor_index)


# ---------------------------------------------------------------------------
# Windows Startup Orchestration, Task Validation & Service Recovery
# ---------------------------------------------------------------------------

@app.get("/api/services/startup")
async def get_startup_status_endpoint(db: Session = Depends(get_db)):
    return get_startup_overview(db)


@app.post("/api/services/startup/validate")
async def validate_startup_tasks_endpoint(db: Session = Depends(get_db)):
    return validate_task_definitions(db)


@app.post("/api/services/startup/configure")
async def configure_startup_tasks_endpoint(req: StartupConfigureRequest, db: Session = Depends(get_db)):
    try:
        return await apply_startup_task_config(
            db=db,
            target=req.target,
            enabled=req.enabled,
            confirm=req.confirm,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/services/recovery")
async def update_recovery_settings_endpoint(req: StartupRecoveryUpdateRequest, db: Session = Depends(get_db)):
    updates = req.model_dump(exclude_none=True)
    for k, val in updates.items():
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value_json = json.dumps(val)
            row.updated_at = utc_now()
        else:
            db.add(AppSetting(key=k, value_json=json.dumps(val), category="startup"))
    db.commit()
    log_activity("system", "Updated service crash recovery policy", details=json.dumps(updates), severity="info", db=db)
    return get_startup_overview(db)


@app.post("/api/services/{service_name}/restart")
async def restart_service_endpoint(
    service_name: str,
    req: ServiceRestartRequest,
    db: Session = Depends(get_db),
):
    try:
        return await restart_service(db=db, service_name=service_name, confirm=req.confirm)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# Local Real-Time Neural TTS (Kokoro 82M + Piper Fallback, PCM16 24kHz)
# ---------------------------------------------------------------------------

@app.get("/api/tts/status")
async def get_tts_status(db: Session = Depends(get_db)):
    return tts_service.get_status(db)


@app.post("/api/tts/warmup")
async def warmup_tts_endpoint(db: Session = Depends(get_db)):
    return await tts_service.warmup(db, force_reset_fallback=True)


@app.post("/api/tts/benchmark")
async def benchmark_tts_endpoint(db: Session = Depends(get_db)):
    res = await tts_service.run_benchmark(db)
    log_activity("system", "Ran local neural TTS benchmark", details=json.dumps(res)[:300], severity="info", db=db)
    return res


@app.post("/api/tts/cancel")
async def cancel_tts_endpoint(utterance_id: Optional[str] = Query(default=None)):
    count = tts_service.cancel_session(utterance_id=utterance_id, reason="Cancelled via API")
    return {"cancelled": count}


@app.post("/api/tts/speak")
async def speak_tts_endpoint(req: TTSSpeakRequest, db: Session = Depends(get_db)):
    cfg = tts_service.read_config(db)
    if not cfg["enabled"]:
        raise HTTPException(status_code=403, detail="Local neural TTS is disabled in Settings.")
    if req.voice:
        cfg["voice"] = req.voice
    if req.speed is not None:
        cfg["speed"] = req.speed
    if req.pitch is not None:
        cfg["pitch"] = req.pitch
    if req.expressiveness is not None:
        cfg["expressiveness"] = req.expressiveness
    if req.engine:
        cfg["engine"] = req.engine

    try:
        result = await tts_service.synthesize_one_shot(req.text, cfg)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    headers = {
        "X-TTS-Engine": result.engine_name,
        "X-TTS-Voice": result.voice,
        "X-TTS-Sample-Rate": str(result.sample_rate),
        "X-TTS-Synth-Ms": str(result.synth_ms),
        "X-TTS-RTF": str(result.rtf),
    }
    if req.format.lower() == "pcm":
        return Response(content=result.pcm16_bytes, media_type="audio/pcm", headers=headers)
    wav_bytes = pcm16_to_wav_bytes(result.pcm16_bytes, sample_rate=result.sample_rate, channels=result.channels)
    return Response(content=wav_bytes, media_type="audio/wav", headers=headers)


@app.websocket("/ws/tts")
async def tts_binary_websocket(ws: WebSocket):
    """Duplex real-time TTS WebSocket: receives text tokens/cancel, streams JSON phrase_meta + raw PCM16 binary frames."""
    if not await authenticate_websocket(ws):
        return
    await ws.accept()
    send_lock = asyncio.Lock()
    active_pump: Optional[asyncio.Task[None]] = None
    active_utterance_id: Optional[str] = None

    async def _safe_send_json(payload: Dict[str, Any]) -> None:
        async with send_lock:
            await ws.send_text(json.dumps(payload))

    async def _safe_send_audio(meta: Dict[str, Any], pcm_bytes: bytes) -> None:
        async with send_lock:
            await ws.send_text(json.dumps(meta))
            await ws.send_bytes(pcm_bytes)

    async def _pump_session(sess) -> None:
        try:
            await _safe_send_json(
                {
                    "type": "audio_start",
                    "utterance_id": sess.utterance_id,
                    "sample_rate": 24000,
                    "channels": 1,
                    "sample_format": "pcm_s16le",
                }
            )
            async for ev in sess.events():
                etype = ev.get("type")
                if etype == "audio_chunk":
                    pcm_bytes = ev.pop("pcm16_bytes", b"")
                    ev["type"] = "phrase_meta"
                    ev["byte_length"] = len(pcm_bytes)
                    if ev.get("seq") == 0 and getattr(sess, "_first_audio_ms", None) is not None:
                        voice_coordinator.latency_metrics["tts_first_audio_ms"] = float(sess._first_audio_ms)
                    if pcm_bytes:
                        voice_coordinator.set_playback_state(True, str(ev.get("display_text") or ""))
                        await _safe_send_audio(ev, pcm_bytes)
                else:
                    if etype == "audio_end" and ev.get("first_audio_latency_ms") is not None:
                        voice_coordinator.latency_metrics["tts_first_audio_ms"] = float(ev["first_audio_latency_ms"])
                    await _safe_send_json(ev)
        except Exception as exc:
            logger.debug(f"TTS WS pump stopped: {exc}")
        finally:
            tts_service.remove_session(sess.utterance_id)

    try:
        while True:
            raw_msg = await ws.receive_text()
            cmd = json.loads(raw_msg)
            action = cmd.get("action")
            uid = str(cmd.get("utterance_id") or active_utterance_id or f"utt_{int(time.time() * 1000)}")

            if action == "cancel":
                target_id = cmd.get("utterance_id")
                tts_service.cancel_session(utterance_id=target_id, reason="Interrupted by user")
                voice_coordinator.set_playback_state(False)
                if active_pump and not active_pump.done():
                    active_pump.cancel()
                await _safe_send_json({"type": "audio_cancelled", "utterance_id": target_id or active_utterance_id})
                active_utterance_id = None
                continue

            if action in ("start", "speak"):
                if active_pump and not active_pump.done():
                    tts_service.cancel_session(reason="Replaced by new utterance")
                    active_pump.cancel()
                with SessionLocal() as cfg_db:
                    cfg = tts_service.read_config(cfg_db)
                if cmd.get("voice"):
                    cfg["voice"] = str(cmd["voice"])
                if cmd.get("speed") is not None:
                    cfg["speed"] = float(cmd["speed"])
                if cmd.get("pitch") is not None:
                    cfg["pitch"] = float(cmd["pitch"])
                if cmd.get("expressiveness") is not None:
                    cfg["expressiveness"] = float(cmd["expressiveness"])
                if cmd.get("engine"):
                    cfg["engine"] = str(cmd["engine"])

                if not cfg["enabled"] or cfg["engine"] == "browser":
                    await _safe_send_json(
                        {"type": "audio_error", "utterance_id": uid, "error": "Neural TTS disabled or set to browser mode."}
                    )
                    continue

                sess = tts_service.create_session(uid, cfg)
                active_utterance_id = uid
                active_pump = asyncio.create_task(_pump_session(sess))
                if action == "speak":
                    text = str(cmd.get("text") or "")
                    if text:
                        await sess.append_token(text)
                    await sess.finish_input()
                continue

            if action == "append_token":
                sess = tts_service.get_session(uid)
                if not sess:
                    with SessionLocal() as cfg_db:
                        cfg = tts_service.read_config(cfg_db)
                    if not cfg["enabled"] or cfg["engine"] == "browser":
                        continue
                    sess = tts_service.create_session(uid, cfg)
                    active_utterance_id = uid
                    active_pump = asyncio.create_task(_pump_session(sess))
                await sess.append_token(str(cmd.get("delta") or ""))
                continue

            if action == "flush":
                sess = tts_service.get_session(uid)
                if sess:
                    await sess.finish_input()

    except WebSocketDisconnect:
        if active_utterance_id:
            tts_service.cancel_session(active_utterance_id, reason="WebSocket closed")
        voice_coordinator.set_playback_state(False)
    except Exception as exc:
        logger.debug(f"TTS WS error: {exc}")
        if active_utterance_id:
            tts_service.cancel_session(active_utterance_id, reason="WebSocket error")
        voice_coordinator.set_playback_state(False)


# ---------------------------------------------------------------------------
# Local Wake Word, Conversational Voice Activation & User-Session Worker Bridge
# ---------------------------------------------------------------------------


class VoiceMuteRequest(BaseModel):
    muted: bool


class VoiceTestRequest(BaseModel):
    phrase: Optional[str] = None


class PicovoiceKeyRequest(BaseModel):
    access_key: str


@app.get("/api/voice/status")
async def get_voice_status_endpoint():
    return voice_coordinator.get_status()


@app.get("/api/voice/devices")
async def get_voice_devices_endpoint(refresh: bool = Query(default=False)):
    return {"devices": await asyncio.to_thread(list_input_devices, refresh)}


@app.post("/api/voice/mute")
async def set_voice_mute_endpoint(req: VoiceMuteRequest, db: Session = Depends(get_db)):
    return await voice_coordinator.set_muted(req.muted, db)


@app.post("/api/voice/trigger")
async def trigger_voice_listen_endpoint():
    try:
        return await voice_coordinator.trigger_manual_listen()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/voice/interrupt")
async def interrupt_voice_endpoint():
    await voice_coordinator.handle_barge_in(reason="Manual voice interruption")
    return voice_coordinator.get_status()


@app.post("/api/voice/test")
async def test_wake_word_endpoint(req: Optional[VoiceTestRequest] = None):
    try:
        return await voice_coordinator.run_wake_self_test(req.phrase if req else None)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/voice/calibrate")
async def calibrate_voice_microphone_endpoint(seconds: float = Query(default=1.2, ge=0.5, le=3.0)):
    return await voice_coordinator.calibrate_microphone(sample_seconds=seconds)


@app.post("/api/voice/picovoice-key")
async def save_picovoice_key_endpoint(req: PicovoiceKeyRequest):
    val = req.access_key.strip()
    if val:
        store_secret("picovoice_access_key", val)
    else:
        delete_secret("picovoice_access_key")
    voice_coordinator.reload_from_db()
    return {"configured": bool(val)}


@app.websocket("/ws/voice")
async def voice_ui_websocket(ws: WebSocket):
    """Push live wake-word state, STT activity, transcripts, responses, and follow-up timers to UI tabs."""
    if not await authenticate_websocket(ws):
        return
    await ws.accept()
    await voice_coordinator.register_ui_client(ws)
    try:
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            await voice_coordinator.handle_ui_message(ws, msg)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug(f"Voice UI WS error: {exc}")
    finally:
        voice_coordinator.unregister_ui_client(ws)


@app.websocket("/ws/voice/worker")
async def voice_worker_websocket(ws: WebSocket):
    """Bridge dedicated user-session Voice Daemon (Session > 0) to persistent Baymax Backend."""
    if not await authenticate_websocket(ws):
        return
    await ws.accept()
    try:
        hello_raw = await ws.receive_text()
        hello = json.loads(hello_raw)
        await voice_coordinator.register_worker(ws, hello)
        while True:
            raw = await ws.receive_text()
            payload = json.loads(raw)
            await voice_coordinator.handle_worker_event(payload)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug(f"Voice worker WS error: {exc}")
    finally:
        await voice_coordinator.unregister_worker(ws)


# ---------------------------------------------------------------------------
# Mount Modular Domain APIRouters (Triggers, Feedback, MCP, Multi-Account/Notion)
# ---------------------------------------------------------------------------
from backend.api.routers.feedback import router as feedback_router
from backend.api.routers.integrations_extra import router as integrations_extra_router
from backend.api.routers.mcp import router as mcp_router
from backend.api.routers.triggers import router as triggers_router
from backend.modules.api import router as modules_router

app.include_router(triggers_router)
app.include_router(feedback_router)
app.include_router(mcp_router)
app.include_router(integrations_extra_router)
app.include_router(modules_router)


# ---------------------------------------------------------------------------
# Serve Compiled Web Interface (Single-Port Local & Remote Hosting)
# ---------------------------------------------------------------------------

WEB_DIST_DIR = BASE_DIR / "apps" / "web" / "dist"
if (WEB_DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(WEB_DIST_DIR / "assets")), name="web_assets")


@app.get("/")
async def serve_spa_index(request: Request, db: Session = Depends(get_db)):
    timeout_minutes = _get_setting_val(db, "session_timeout_minutes", 480)
    try:
        timeout_int = int(timeout_minutes)
    except Exception:
        timeout_int = 480

    index_file = WEB_DIST_DIR / "index.html"
    if index_file.exists():
        response: Response = FileResponse(str(index_file))
    else:
        response = JSONResponse({"service": "Baymax API", "status": "ok", "ui": "Run npm run build in apps/web"})

    set_spa_auth_cookie(response, request, session_timeout_minutes=timeout_int)
    return response

