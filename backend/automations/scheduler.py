"""Durable Autonomous Task Scheduler using APScheduler for Baymax."""
import asyncio
import json
import time
import weakref
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.ai.ollama_client import ollama_engine
from backend.core.config import logger, settings
from backend.db.database import (
    AppSetting,
    IntegrationConfig,
    MemoryRecord,
    ScheduledTask,
    SessionLocal,
    TaskExecution,
    utc_now,
)
from backend.services.notifications import create_notification
from backend.services.system_monitor import get_system_metrics, log_activity


class BaymaxScheduler:
    """Manages durable cron, interval, and one-time jobs with idempotency, timeouts, retries, and notifications."""

    def __init__(self) -> None:
        self.scheduler: Optional[AsyncIOScheduler] = None
        self._running_tasks: set[str] = set()
        self._semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()
        self._started = False

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self._get_max_concurrency())
            self._semaphores[loop] = sem
        return sem

    @property
    def running_count(self) -> int:
        return len(self._running_tasks)

    def _get_max_concurrency(self) -> int:
        with SessionLocal() as db:
            row = db.query(AppSetting).filter(AppSetting.key == "scheduler_max_concurrency").first()
            if row:
                try:
                    return max(1, min(4, int(json.loads(row.value_json))))
                except Exception:
                    pass
        return 2

    def _is_globally_paused(self) -> bool:
        with SessionLocal() as db:
            row = db.query(AppSetting).filter(AppSetting.key == "automations_paused").first()
            if row:
                try:
                    return bool(json.loads(row.value_json))
                except Exception:
                    pass
        return False

    def _recover_stale_executions(self) -> None:
        """Mark any executions left in 'running' state by a crash/restart as interrupted."""
        with SessionLocal() as db:
            stale = db.query(TaskExecution).filter(TaskExecution.status == "running").all()
            for ex in stale:
                ex.status = "failed"
                ex.error_details = "Interrupted by backend restart before completion."
                ex.completed_at = utc_now()
                task = db.query(ScheduledTask).filter(ScheduledTask.id == ex.task_id).first()
                if task and task.last_status == "running":
                    task.last_status = "failed"
            if stale:
                db.commit()
                logger.warning(f"Recovered {len(stale)} stale running task execution(s) after restart.")

    def start(self) -> None:
        if self._started:
            return
        self._recover_stale_executions()
        self.scheduler = AsyncIOScheduler(
            timezone=ZoneInfo(settings.timezone),
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 300,
            },
        )
        self.scheduler.start()
        self._started = True
        self.reload_jobs_from_db()
        logger.info("Baymax Autonomous Scheduler started.")

    def shutdown(self) -> None:
        if self._started and self.scheduler:
            try:
                self.scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._started = False
            self.scheduler = None

    def reload_jobs_from_db(self) -> None:
        """Synchronize APScheduler jobs with approved, enabled SQLite ScheduledTask records."""
        if not self._started or not self.scheduler:
            return

        self.scheduler.remove_all_jobs()
        globally_paused = self._is_globally_paused()
        self._semaphores.clear()

        with SessionLocal() as db:
            tasks = db.query(ScheduledTask).all()
            now_utc = utc_now()
            for task in tasks:
                if globally_paused or not task.enabled or task.approval_status != "approved":
                    task.next_run_at = None
                    continue

                # Integration guard: canvas_monitor stays unscheduled if Canvas is not connected
                if task.routine_key == "canvas_monitor":
                    canvas_int = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
                    if not canvas_int or canvas_int.status != "connected":
                        task.enabled = False
                        task.next_run_at = None
                        continue

                try:
                    tz = ZoneInfo(task.timezone or settings.timezone)
                    trigger = None

                    if task.schedule_type == "once" and task.run_at:
                        run_dt = task.run_at
                        if run_dt.tzinfo is None:
                            run_dt = run_dt.replace(tzinfo=tz)
                        if run_dt <= now_utc:
                            # Past one-time job that didn't run — mark missed or skip
                            task.next_run_at = None
                            continue
                        trigger = DateTrigger(run_date=run_dt, timezone=tz)
                    elif task.schedule_type == "interval" and task.interval_seconds:
                        trigger = IntervalTrigger(seconds=max(60, task.interval_seconds), timezone=tz)
                    else:
                        trigger = CronTrigger.from_crontab(task.cron_expression, timezone=tz)

                    job = self.scheduler.add_job(
                        self.execute_task_wrapper,
                        trigger=trigger,
                        id=task.id,
                        name=task.name,
                        args=[task.id, "scheduled"],
                        replace_existing=True,
                        max_instances=1,
                        coalesce=True,
                        misfire_grace_time=task.misfire_grace_seconds or 300,
                    )
                    task.next_run_at = job.next_run_time
                except Exception as exc:
                    logger.error(f"Invalid schedule for task '{task.name}': {exc}")
                    task.last_status = "error"
            db.commit()

        # Always keep lightweight deterministic Minecraft crash-recovery watchdog active
        try:
            self.scheduler.add_job(
                self._run_minecraft_watchdog,
                trigger=IntervalTrigger(seconds=30),
                id="__internal_mc_watchdog__",
                name="Minecraft Crash Recovery Watchdog",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        except Exception as exc:
            logger.debug(f"Could not attach Minecraft watchdog job: {exc}")

        # Daily expired memory purge & nightly consolidation (moved off the retrieval hot path)
        try:
            tz = ZoneInfo(settings.timezone)
            self.scheduler.add_job(
                self._run_daily_memory_purge,
                trigger=CronTrigger(hour=3, minute=30, timezone=tz),
                id="__internal_memory_purge__",
                name="Daily Expired Memory Purge",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            self.scheduler.add_job(
                self._run_nightly_memory_consolidation,
                trigger=CronTrigger(hour=3, minute=45, timezone=tz),
                id="__internal_memory_consolidation__",
                name="Nightly Memory Consolidation",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            with SessionLocal() as db:
                row = db.query(AppSetting).filter(AppSetting.key == "low_priority_digest_hour").first()
                digest_hour = 19
                if row:
                    try:
                        digest_hour = max(0, min(23, int(json.loads(row.value_json))))
                    except Exception:
                        digest_hour = 19
                trig_row = db.query(AppSetting).filter(AppSetting.key == "proactive_triggers_enabled").first()
                triggers_enabled = True
                if trig_row:
                    try:
                        triggers_enabled = bool(json.loads(trig_row.value_json))
                    except Exception:
                        triggers_enabled = True

            self.scheduler.add_job(
                self._run_daily_low_priority_digest,
                trigger=CronTrigger(hour=digest_hour, minute=0, timezone=tz),
                id="__internal_daily_digest__",
                name="Daily Low-Priority Notification Digest",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            if triggers_enabled and not globally_paused:
                self.scheduler.add_job(
                    self._run_gmail_trigger_poll,
                    trigger=IntervalTrigger(seconds=300),
                    id="__internal_trigger_poll_gmail__",
                    name="Proactive Gmail History Trigger Poll",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
                self.scheduler.add_job(
                    self._run_calendar_trigger_poll,
                    trigger=IntervalTrigger(seconds=600),
                    id="__internal_trigger_poll_calendar__",
                    name="Proactive Calendar Change Trigger Poll",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
                self.scheduler.add_job(
                    self._run_minecraft_trigger_poll,
                    trigger=IntervalTrigger(seconds=120),
                    id="__internal_trigger_poll_minecraft__",
                    name="Proactive Minecraft Event Trigger Poll",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
        except Exception as exc:
            logger.debug(f"Could not attach memory/proactive maintenance jobs: {exc}")

    async def _run_daily_low_priority_digest(self) -> None:
        try:
            from backend.services.proactive_speech import build_and_send_daily_digest

            with SessionLocal() as db:
                build_and_send_daily_digest(db)
        except Exception as exc:
            logger.debug(f"Daily digest job error: {exc}")

    async def _run_gmail_trigger_poll(self) -> None:
        try:
            from backend.automations.triggers import poll_gmail_history

            with SessionLocal() as db:
                await poll_gmail_history(db)
        except Exception as exc:
            logger.debug(f"Gmail trigger poll error: {exc}")

    async def _run_calendar_trigger_poll(self) -> None:
        try:
            from backend.automations.triggers import poll_calendar_changes

            with SessionLocal() as db:
                await poll_calendar_changes(db)
        except Exception as exc:
            logger.debug(f"Calendar trigger poll error: {exc}")

    async def _run_minecraft_trigger_poll(self) -> None:
        try:
            from backend.automations.triggers import poll_minecraft_events

            with SessionLocal() as db:
                await poll_minecraft_events(db)
        except Exception as exc:
            logger.debug(f"Minecraft trigger poll error: {exc}")

    async def _run_daily_memory_purge(self) -> None:
        try:
            from backend.memory.manager import purge_expired_memories

            with SessionLocal() as db:
                removed = purge_expired_memories(db)
                if removed:
                    log_activity("memory", f"Purged {removed} expired memory record(s)", severity="info", db=db)
        except Exception as exc:
            logger.debug(f"Daily memory purge error: {exc}")

    async def _run_nightly_memory_consolidation(self) -> None:
        try:
            from backend.memory.manager import consolidate_memories

            with SessionLocal() as db:
                res = consolidate_memories(db)
                if res["duplicates_merged"] or res["expired_removed"] or res["weekly_digest_sent"]:
                    log_activity(
                        "memory",
                        "Nightly memory consolidation completed",
                        details=json.dumps(res),
                        severity="info",
                        db=db,
                    )
        except Exception as exc:
            logger.debug(f"Nightly memory consolidation error: {exc}")

    async def _run_minecraft_watchdog(self) -> None:
        try:
            from backend.services.startup_manager import check_and_recover_minecraft

            with SessionLocal() as db:
                await check_and_recover_minecraft(db)
        except Exception as exc:
            logger.debug(f"Minecraft watchdog tick error: {exc}")

    async def execute_task_wrapper(
        self,
        task_id: str,
        trigger_type: str = "scheduled",
        retry_count: int = 0,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute a scheduled task with idempotency, concurrency semaphore, timeout, retries, and notifications."""
        if task_id in self._running_tasks:
            logger.warning(f"Skipping duplicate execution of task {task_id} (already running).")
            return {"status": "skipped", "reason": "Task is already running"}

        # Construct scheduled-slot idempotency key for scheduled triggers
        if trigger_type == "scheduled" and idempotency_key is None:
            slot = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
            idempotency_key = f"{task_id}:{slot}"

        with SessionLocal() as db:
            if idempotency_key:
                dup = (
                    db.query(TaskExecution)
                    .filter(
                        TaskExecution.idempotency_key == idempotency_key,
                        TaskExecution.status.in_(["running", "success"]),
                    )
                    .first()
                )
                if dup:
                    logger.info(f"Idempotency guard skipped duplicate scheduled run: {idempotency_key}")
                    return {"status": "skipped", "reason": "Duplicate execution prevented by idempotency key"}

            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                return {"status": "error", "reason": "Task not found"}
            if task.approval_status != "approved":
                return {"status": "skipped", "reason": "Task has not been approved by user"}

            execution = TaskExecution(
                task_id=task.id,
                idempotency_key=idempotency_key,
                status="running",
                trigger_type=trigger_type,
                retry_count=retry_count,
                started_at=utc_now(),
            )
            task.last_run_at = utc_now()
            task.last_status = "running"
            db.add(execution)
            db.commit()
            db.refresh(execution)

            exec_id = execution.id
            routine_key = task.routine_key
            task_name = task.name
            schedule_type = task.schedule_type
            max_retries = task.max_retries
            timeout_seconds = max(10, task.timeout_seconds or 120)
            notify_complete = task.notify_on_completion
            notify_failure = task.notify_on_failure
            config_str = task.prompt_or_config

        self._running_tasks.add(task_id)
        start_perf = time.perf_counter()
        sem = self._get_semaphore()

        try:
            async with sem:
                summary = await asyncio.wait_for(
                    self._run_routine(routine_key, task_name, config_str),
                    timeout=timeout_seconds,
                )
            duration_ms = int((time.perf_counter() - start_perf) * 1000)

            with SessionLocal() as db:
                exec_rec = db.query(TaskExecution).filter(TaskExecution.id == exec_id).first()
                task_rec = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
                if exec_rec:
                    exec_rec.status = "success"
                    exec_rec.output_summary = summary
                    exec_rec.duration_ms = duration_ms
                    exec_rec.completed_at = utc_now()
                if task_rec:
                    task_rec.last_status = "success"
                    if schedule_type == "once":
                        task_rec.enabled = False
                        task_rec.next_run_at = None
                    else:
                        job = self.scheduler.get_job(task_id) if (self._started and self.scheduler) else None
                        if job:
                            task_rec.next_run_at = job.next_run_time
                db.commit()

                log_activity(
                    "automation",
                    f"Automation completed: {task_name}",
                    details=summary[:300],
                    severity="success",
                    source_event=trigger_type,
                    status="completed",
                    related_task_id=task_id,
                    db=db,
                )
                if notify_complete:
                    cat = "reminder" if routine_key == "project_reminder" else "automation_complete"
                    create_notification(
                        category=cat,
                        title=f"{task_name}",
                        message=summary[:280],
                        severity="success" if cat != "reminder" else "info",
                        dedupe_key=f"auto_ok_{task_id}_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}",
                        source_type="automation",
                        source_id=task_id,
                        db=db,
                    )

            return {"status": "success", "execution_id": exec_id, "output_summary": summary, "duration_ms": duration_ms}

        except Exception as exc:
            duration_ms = int((time.perf_counter() - start_perf) * 1000)
            err_msg = f"Execution timed out after {timeout_seconds}s" if isinstance(exc, asyncio.TimeoutError) else str(exc)
            logger.error(f"Task '{task_name}' failed (attempt {retry_count + 1}): {err_msg}")

            with SessionLocal() as db:
                exec_rec = db.query(TaskExecution).filter(TaskExecution.id == exec_id).first()
                task_rec = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
                if exec_rec:
                    exec_rec.status = "timeout" if isinstance(exc, asyncio.TimeoutError) else "failed"
                    exec_rec.error_details = err_msg
                    exec_rec.duration_ms = duration_ms
                    exec_rec.completed_at = utc_now()
                if task_rec:
                    task_rec.last_status = "failed"
                db.commit()

                log_activity(
                    "automation",
                    f"Automation failed: {task_name}",
                    details=f"Attempt {retry_count + 1}",
                    severity="error",
                    source_event=trigger_type,
                    status="failed",
                    error_details=err_msg,
                    related_task_id=task_id,
                    db=db,
                )

            # Retry logic for scheduled/manual runs if retries remain
            if retry_count < max_retries and trigger_type != "retry_exhausted":
                self._running_tasks.discard(task_id)
                await asyncio.sleep(min(10, 2 * (retry_count + 1)))
                return await self.execute_task_wrapper(
                    task_id=task_id,
                    trigger_type="retry",
                    retry_count=retry_count + 1,
                    idempotency_key=f"{idempotency_key or exec_id}:r{retry_count + 1}",
                )

            if notify_failure:
                create_notification(
                    category="automation_failure",
                    title=f"Automation Failed: {task_name}",
                    message=err_msg[:260],
                    severity="error",
                    dedupe_key=f"auto_fail_{task_id}",
                    source_type="automation",
                    source_id=task_id,
                )

            return {"status": "failed", "execution_id": exec_id, "error": err_msg, "duration_ms": duration_ms}
        finally:
            self._running_tasks.discard(task_id)

    async def _run_routine(self, routine_key: str, task_name: str, config_str: str) -> str:
        """Execute specific routine logic truthfully using verified local state only."""
        try:
            cfg = json.loads(config_str or "{}")
        except Exception:
            cfg = {}

        with SessionLocal() as db:
            memories = (
                db.query(MemoryRecord)
                .filter(MemoryRecord.approved == True)
                .order_by(MemoryRecord.importance.desc(), MemoryRecord.updated_at.desc())
                .limit(8)
                .all()
            )
            memory_lines = [f"- [{m.category}] {m.content}" for m in memories]
            integrations = {i.id: i for i in db.query(IntegrationConfig).all()}

        canvas_cfg = integrations.get("canvas_lms")
        gmail_cfg = integrations.get("gmail")
        gcal_cfg = integrations.get("google_calendar")

        if routine_key == "canvas_monitor":
            if not canvas_cfg or canvas_cfg.status != "connected":
                return (
                    "Canvas LMS check skipped: Canvas integration is currently disconnected. "
                    "Configure your institution Canvas URL and API token in the Integrations tab before enabling Canvas monitoring."
                )
            from backend.integrations.adapters.canvas import sync_canvas_and_diff
            with SessionLocal() as db:
                try:
                    overview = await sync_canvas_and_diff(db, notify_changes=True)
                except Exception as exc:
                    rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
                    if rec:
                        rec.status = "error"
                        rec.last_error = str(exc)
                        db.commit()
                    raise
            chg = overview.get("changes", {})
            return (
                f"Canvas LMS Sync Complete ({overview.get('retrieved_at')}): "
                f"{len(overview.get('courses', []))} courses, "
                f"{len(overview.get('upcoming_assignments', []))} due within 7d, "
                f"{len(overview.get('overdue_assignments', []))} overdue, "
                f"{len(chg.get('new_assignments', []))} new assignment(s), "
                f"{len(chg.get('changed_deadlines', []))} deadline change(s), "
                f"{len(chg.get('new_announcements', []))} new announcement(s)."
            )

        if routine_key == "deadline_nudges":
            from backend.automations.triggers import check_canvas_deadline_nudges

            thresholds = cfg.get("thresholds_minutes") or [1440, 180, 30]
            with SessionLocal() as db:
                res = await check_canvas_deadline_nudges(db, thresholds_minutes=thresholds)
            sent = res.get("nudges_sent") or []
            if not sent:
                return f"Checked {res.get('checked', 0)} upcoming Canvas assignment(s); no new deadline nudges due."
            labels = ", ".join(f"{n['name']} ({n['tier_minutes']}m)" for n in sent[:5])
            return f"Sent {len(sent)} escalating deadline nudge(s): {labels}."

        if routine_key == "spoken_reminder":
            msg = str(cfg.get("message") or task_name or "Reminder from Baymax.")
            from backend.services.proactive_speech import deliver_proactive_alert

            with SessionLocal() as db:
                await deliver_proactive_alert(
                    db=db,
                    category="reminder",
                    title=task_name,
                    message=msg,
                    severity="info",
                    dedupe_key=f"spoken_rem_{task_name}_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}",
                    source_type="reminder",
                    importance_score=88,
                )
            try:
                from backend.services.voice.coordinator import voice_coordinator

                voice_coordinator.set_active_reminder(title=task_name, message=msg)
                await voice_coordinator.broadcast(
                    {
                        "type": "voice_reminder",
                        "title": task_name,
                        "text": msg,
                    }
                )
            except Exception:
                pass
            return f"Spoken reminder delivered: {msg}"

        if routine_key == "system_health":
            metrics = get_system_metrics()
            ollama_status = await ollama_engine.check_status()
            status_line = (
                f"System Health Check: CPU {metrics['cpu_usage_percent']}%, "
                f"RAM {metrics['ram_used_gb']}/{metrics['ram_total_gb']} GB ({metrics['ram_available_gb']} GB free), "
                f"Baymax RSS {metrics['backend_memory_mb']} MB, "
                f"Ollama {'CONNECTED (' + str(ollama_status['latency_ms']) + ' ms)' if ollama_status['connected'] else 'OFFLINE'}."
            )
            if not ollama_status["connected"]:
                create_notification(
                    category="connectivity",
                    title="AI Engine Offline Detected",
                    message="System health check could not reach local Ollama on 127.0.0.1:11434.",
                    severity="warning",
                    dedupe_key="ollama_offline_health",
                    source_type="system",
                )
            elif metrics["cpu_usage_percent"] >= float(cfg.get("cpu_warn_threshold", 90)):
                create_notification(
                    category="warning",
                    title="High Host CPU Utilization",
                    message=f"System CPU utilization measured at {metrics['cpu_usage_percent']}%.",
                    severity="warning",
                    dedupe_key="high_cpu_health",
                    source_type="system",
                )
            return status_line

        if routine_key == "project_reminder":
            reminder_text = cfg.get("reminder_text") or cfg.get("action") or task_name
            proj_memories = [m for m in memory_lines if "[projects]" in m or "[tasks]" in m or "[dates]" in m]
            if proj_memories:
                return f"Reminder: {reminder_text}\n\nRelated saved items:\n" + "\n".join(proj_memories[:5])
            return f"Reminder: {reminder_text}"

        # Build routine instruction for the real OpenAI agent (with presets for built-in routines)
        preset_instructions = {
            "morning_briefing": (
                "Prepare a calm, concise Morning Briefing for today using your read-only tools: "
                "1) today's Google Calendar events (if connected), "
                "2) Canvas items due today and within the next 48 hours (if connected), "
                "3) important unread Gmail messages (if connected), "
                "4) current local weather via weather.current_and_forecast, and "
                "5) one concrete suggested focus block based on open time and highest-priority deadlines. "
                "Keep it crisp and spoken-friendly."
            ),
            "evening_review": (
                "Prepare a concise Evening Wrap-Up using your read-only tools: "
                "1) tomorrow's calendar load and classes/meetings, "
                "2) any overdue or due-tomorrow Canvas assignments, and "
                "3) one quick prep suggestion for tomorrow morning."
            ),
            "weekly_planning": (
                "Review the user's Google Calendar and Canvas deadlines for the next 7 days using your read-only tools. "
                "Identify open free slots and propose 1-3 focused study blocks by calling calendar.create_event "
                "(remember unattended runs will queue them safely as pending approvals for the user to confirm)."
            ),
        }
        custom_instruction = (
            cfg.get("custom_prompt")
            or cfg.get("action")
            or preset_instructions.get(routine_key)
            or f"Execute scheduled routine '{task_name}' using your tools and produce a concise summary."
        )

        # 1. Primary path: Real OpenAI Agent with full tool framework, background sub-budget, and unattended Protected approval guard
        from backend.ai.openai_client import BudgetExceededError, has_openai_api_key
        from backend.core.settings_cache import get_cached_setting

        if has_openai_api_key():
            try:
                from backend.agents.context import build_turn_context
                from backend.agents.openai_agent import run_openai_agent_task_sync

                with SessionLocal() as db:
                    default_cap = float(get_cached_setting(db, "routine_default_cost_cap_usd", 0.15) or 0.15)
                    cost_cap = float(cfg.get("cost_cap_usd") or default_cap)
                    turn_ctx = await build_turn_context(db)
                    agent_res = await run_openai_agent_task_sync(
                        db=db,
                        goal=custom_instruction,
                        unattended=True,
                        max_cost_usd=cost_cap,
                        max_steps=8,
                        usage_source="background",
                        turn_context=turn_ctx,
                    )
                if agent_res.get("error"):
                    raise RuntimeError(str(agent_res["error"]))
                summary_text = str(agent_res.get("response") or "").strip()
                if not summary_text and agent_res.get("pending_approval"):
                    pa = agent_res["pending_approval"]
                    summary_text = (
                        f"Routine '{task_name}' proposed Protected action '{pa.get('tool_name', pa.get('tool_id'))}' "
                        "and queued it for your approval."
                    )
                if summary_text:
                    if routine_key == "morning_briefing":
                        from backend.services.proactive_speech import deliver_proactive_alert

                        with SessionLocal() as db:
                            await deliver_proactive_alert(
                                db=db,
                                category="morning_briefing",
                                title="Morning Briefing",
                                message=summary_text[:360],
                                severity="info",
                                dedupe_key=f"morning_briefing_{datetime.now(timezone.utc).strftime('%Y%m%d')}",
                                source_type="automation",
                                is_morning_briefing=True,
                            )
                    return summary_text
            except BudgetExceededError as exc:
                return f"Routine '{task_name}' skipped: {exc}"
            except Exception as exc:
                logger.warning(f"OpenAI routine execution failed for '{task_name}', falling back to offline path: {exc}")

        # 2. Offline fallback path: Ollama summary (never returns a raw context dump)
        metrics = get_system_metrics()
        integration_status_report = (
            f"Google Calendar: {gcal_cfg.status if gcal_cfg else 'disconnected'}; "
            f"Gmail: {gmail_cfg.status if gmail_cfg else 'disconnected'}; "
            f"Canvas LMS: {canvas_cfg.status if canvas_cfg else 'disconnected'}"
        )
        ollama_status = await ollama_engine.check_status()
        local_models = [m.get("name") for m in (ollama_status.get("models") or []) if m.get("name")]
        if not ollama_status["connected"] or not local_models:
            return (
                f"{task_name} completed in offline mode (OpenAI and local Ollama unavailable). "
                f"Integrations — {integration_status_report}. "
                f"Host CPU {metrics['cpu_usage_percent']}%, RAM {metrics['ram_used_gb']}/{metrics['ram_total_gb']} GB."
            )

        routine_model = settings.default_model if settings.default_model in local_models else local_models[0]
        prompt = (
            "You are Baymax executing an autonomous scheduled routine offline. "
            "Based strictly on the verified local state below (never fabricate events, emails, or assignments), "
            "produce a concise 2-4 sentence summary for the user.\n\n"
            f"Routine: {task_name} ({routine_key})\n"
            f"Instruction: {custom_instruction}\n"
            f"Integrations: {integration_status_report}\n"
            f"Approved Memories ({len(memory_lines)}): " + ("; ".join(memory_lines[:6]) if memory_lines else "None")
        )
        res = await ollama_engine.generate_sync(
            model=routine_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.4,
            think=False,
        )
        return (res.get("content") or "").strip() or f"{task_name} completed offline ({integration_status_report})."


baymax_scheduler = BaymaxScheduler()
