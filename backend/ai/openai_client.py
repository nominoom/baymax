"""OpenAI (ChatGPT) Client, Tiered Cost Calculator, $10/mo Budget Enforcer & Streaming Inference Engine."""
import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from backend.core.config import logger, settings
from backend.db.database import ApiUsageLog, AppSetting, utc_now
from backend.security.credentials import delete_secret, get_secret, redact_secrets, store_secret
from backend.services.notifications import create_notification

OPENAI_KEYRING_KEY = "openai_api_key"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"

OPENAI_SUPPORTED_MODELS: List[str] = [
    "gpt-5.4-mini",
    "gpt-5.4-nano",
    "gpt-5.4",
    "gpt-5.5",
    "gpt-4.1-mini",
    "gpt-4.1",
    "gpt-4o-mini",
    "gpt-4o",
]

# Published USD per 1,000,000 tokens (input, cached_input, output)
OPENAI_PRICING_PER_M: Dict[str, Dict[str, float]] = {
    "gpt-6.2": {"input": 8.00, "cached": 0.40, "output": 40.00},
    "gpt-6.1": {"input": 2.00, "cached": 0.10, "output": 10.00},
    "gpt-6": {"input": 0.10, "cached": 0.01, "output": 0.50},
    "gpt-5.5": {"input": 5.00, "cached": 0.50, "output": 30.00},
    "gpt-5.4-mini": {"input": 0.75, "cached": 0.075, "output": 4.50},
    "gpt-5.4-nano": {"input": 0.20, "cached": 0.02, "output": 1.25},
    "gpt-5.4": {"input": 2.50, "cached": 0.25, "output": 15.00},
    "gpt-5-mini": {"input": 0.25, "cached": 0.025, "output": 2.00},
    "gpt-5-nano": {"input": 0.05, "cached": 0.005, "output": 0.40},
    "gpt-5": {"input": 1.25, "cached": 0.125, "output": 10.00},
    "gpt-4.1-mini": {"input": 0.40, "cached": 0.10, "output": 1.60},
    "gpt-4.1": {"input": 2.00, "cached": 0.50, "output": 8.00},
    "gpt-4o-mini": {"input": 0.15, "cached": 0.075, "output": 0.60},
    "gpt-4o": {"input": 2.50, "cached": 1.25, "output": 10.00},
    "o4-mini": {"input": 1.10, "cached": 0.275, "output": 4.40},
}

COST_DISCLAIMER = (
    "Local cost accounting estimates OpenAI token charges per model rate "
    "(e.g. gpt-5.4-mini $0.75/$4.50 per 1M tokens, cached $0.075). Check OpenAI Platform billing for exact invoices."
)


class BudgetExceededError(PermissionError):
    """Raised when the local monthly USD budget cutoff has been reached."""


def _get_setting(db: Session, key: str, default: Any) -> Any:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row:
        return default
    try:
        return json.loads(row.value_json)
    except Exception:
        return default


def is_openai_model(model_name: Optional[str]) -> bool:
    m = (model_name or "").strip().lower()
    if not m:
        return False
    return m.startswith(("gpt-", "chatgpt-", "o1", "o3", "o4"))


def calculate_openai_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    m = (model or "").strip().lower()
    rates = OPENAI_PRICING_PER_M["gpt-5.4-mini"]
    for prefix in sorted(OPENAI_PRICING_PER_M.keys(), key=len, reverse=True):
        if m.startswith(prefix):
            rates = OPENAI_PRICING_PER_M[prefix]
            break
    uncached_in = max(0, int(input_tokens) - int(cached_tokens))
    cost = (
        (uncached_in / 1_000_000.0) * rates["input"]
        + (max(0, int(cached_tokens)) / 1_000_000.0) * rates["cached"]
        + (max(0, int(output_tokens)) / 1_000_000.0) * rates["output"]
    )
    return round(cost, 8)


def get_openai_api_key() -> Optional[str]:
    key = get_secret(OPENAI_KEYRING_KEY)
    if key and key.strip():
        return key.strip()
    legacy = get_secret("cloud_api_key")
    if legacy and legacy.strip().startswith("sk-") and not legacy.strip().startswith("sk-ant-"):
        return legacy.strip()
    return None


def save_openai_api_key(api_key: Optional[str]) -> bool:
    if api_key is None or not api_key.strip():
        return delete_secret(OPENAI_KEYRING_KEY)
    return store_secret(OPENAI_KEYRING_KEY, api_key.strip())


def has_openai_api_key() -> bool:
    return bool(get_openai_api_key())


def get_budget_summary(db: Session) -> Dict[str, Any]:
    now_local = datetime.now(ZoneInfo(settings.timezone))
    month_start_utc = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    day_start_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

    monthly_limit = float(_get_setting(db, "monthly_budget_usd", 10.0))
    warning_usd = float(_get_setting(db, "budget_warning_usd", 8.0))
    hard_cutoff = bool(_get_setting(db, "hard_budget_cutoff_enabled", True))
    active_model = str(_get_setting(db, "selected_model", DEFAULT_OPENAI_MODEL))

    rows = (
        db.query(ApiUsageLog)
        .filter(ApiUsageLog.created_at >= month_start_utc.replace(tzinfo=None))
        .all()
    )

    monthly_cost = 0.0
    daily_cost = 0.0
    in_tok = 0
    out_tok = 0
    cache_read_tok = 0
    cache_write_tok = 0

    for r in rows:
        row_cost = float(r.estimated_cost_usd or 0.0)
        monthly_cost += row_cost
        in_tok += int(r.input_tokens or 0)
        out_tok += int(r.output_tokens or 0)
        cache_read_tok += int(r.cache_read_tokens or 0)
        cache_write_tok += int(r.cache_write_tokens or 0)

        cdt = r.created_at
        if cdt:
            if cdt.tzinfo is None:
                cdt = cdt.replace(tzinfo=timezone.utc)
            if cdt >= day_start_utc:
                daily_cost += row_cost

    req_count = len(rows)
    avg_cost = (monthly_cost / req_count) if req_count > 0 else 0.0
    remaining = max(0.0, monthly_limit - monthly_cost)

    return {
        "provider": "openai",
        "model": active_model if is_openai_model(active_model) else DEFAULT_OPENAI_MODEL,
        "api_key_configured": has_openai_api_key(),
        "monthly_budget_usd": round(monthly_limit, 2),
        "warning_threshold_usd": round(warning_usd, 2),
        "hard_cutoff_enabled": hard_cutoff,
        "monthly_spent_usd": round(monthly_cost, 5),
        "daily_spent_usd": round(daily_cost, 5),
        "remaining_usd": round(remaining, 5),
        "percent_used": round(min(100.0, (monthly_cost / monthly_limit) * 100.0), 1) if monthly_limit > 0 else 0.0,
        "warning_reached": monthly_cost >= warning_usd,
        "cutoff_reached": hard_cutoff and monthly_cost >= monthly_limit,
        "request_count": req_count,
        "avg_request_cost_usd": round(avg_cost, 6),
        "tokens": {
            "input": in_tok,
            "output": out_tok,
            "cache_read": cache_read_tok,
            "cache_write": cache_write_tok,
        },
        "pricing_per_m": OPENAI_PRICING_PER_M,
        "disclaimer": COST_DISCLAIMER,
    }


def enforce_budget_limit(db: Session) -> Dict[str, Any]:
    summary = get_budget_summary(db)
    month_key = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m")
    if summary["cutoff_reached"]:
        create_notification(
            category="budget",
            title=f"Monthly OpenAI API Budget Reached (${summary['monthly_budget_usd']:.2f})",
            message=(
                f"Estimated monthly spending (${summary['monthly_spent_usd']:.4f}) reached your "
                f"${summary['monthly_budget_usd']:.2f} limit. Chargeable cloud AI requests are paused; local monitoring, STT & TTS remain active."
            ),
            severity="error",
            dedupe_key=f"budget_cutoff_{month_key}",
            source_type="budget",
            db=db,
        )
        raise BudgetExceededError(
            f"Monthly API spending cutoff reached (${summary['monthly_spent_usd']:.4f} / ${summary['monthly_budget_usd']:.2f}). "
            "Adjust budget in Settings or wait until next month. Local monitoring remains active."
        )
    if summary["warning_reached"]:
        create_notification(
            category="budget",
            title=f"OpenAI API Budget Warning (${summary['warning_threshold_usd']:.0f}+ Spent)",
            message=f"Estimated monthly OpenAI spend is ${summary['monthly_spent_usd']:.4f} of ${summary['monthly_budget_usd']:.2f}.",
            severity="warning",
            dedupe_key=f"budget_warn_{month_key}",
            source_type="budget",
            db=db,
        )
    return summary


def record_openai_usage(
    db: Session,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    duration_ms: Optional[int] = None,
    task_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    status: str = "completed",
) -> ApiUsageLog:
    cost = calculate_openai_cost(model, input_tokens, output_tokens, cached_tokens=cached_tokens)
    entry = ApiUsageLog(
        provider="openai",
        model=model,
        task_id=task_id,
        conversation_id=conversation_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cached_tokens,
        cache_write_tokens=0,
        estimated_cost_usd=cost,
        prompt_tier="openai",
        duration_ms=duration_ms,
        status=status,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


class OpenAIEngine:
    """Async streaming OpenAI ChatGPT engine with budget enforcement & tool calling."""

    def __init__(self) -> None:
        self._active_streams: Dict[str, asyncio.Event] = {}
        self.last_status: Dict[str, Any] = {
            "connected": False,
            "model": DEFAULT_OPENAI_MODEL,
            "latency_ms": None,
            "error": None,
            "checked_at": None,
        }
        self.last_inference: Dict[str, Any] = {
            "model": DEFAULT_OPENAI_MODEL,
            "ttft_ms": None,
            "duration_ms": None,
            "tokens_per_second": None,
            "token_count": None,
            "status": None,
            "error": None,
            "timestamp": None,
        }

    def cancel_stream(self, stream_id: str) -> bool:
        ev = self._active_streams.get(stream_id)
        if ev:
            ev.set()
            return True
        return False

    def cancel_all(self) -> None:
        for ev in self._active_streams.values():
            ev.set()

    @property
    def active_count(self) -> int:
        return len(self._active_streams)

    async def test_connection(self, db: Session, model: Optional[str] = None) -> Dict[str, Any]:
        api_key = get_openai_api_key()
        target_model = model or str(_get_setting(db, "openai_model", DEFAULT_OPENAI_MODEL))
        if not api_key:
            self.last_status = {
                "connected": False,
                "model": target_model,
                "latency_ms": None,
                "error": "No OpenAI API key configured in Windows Credential Manager.",
                "checked_at": utc_now().isoformat(),
            }
            return {**self.last_status, "api_key_configured": False, "budget": get_budget_summary(db)}

        enforce_budget_limit(db)
        import openai

        client = openai.AsyncOpenAI(api_key=api_key, timeout=20.0)
        t0 = time.perf_counter()
        try:
            kwargs: Dict[str, Any] = {
                "model": target_model,
                "messages": [{"role": "user", "content": "Reply with OK."}],
            }
            if target_model.lower().startswith(("o1", "o3", "o4", "gpt-5")):
                kwargs["max_completion_tokens"] = 16
            else:
                kwargs["max_tokens"] = 16

            resp = await client.chat.completions.create(**kwargs)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            usage = getattr(resp, "usage", None)
            in_t = int(getattr(usage, "prompt_tokens", 0) or 0)
            out_t = int(getattr(usage, "completion_tokens", 0) or 0)
            details = getattr(usage, "prompt_tokens_details", None)
            cached_t = int(getattr(details, "cached_tokens", 0) or 0) if details else 0

            record_openai_usage(
                db=db,
                model=target_model,
                input_tokens=in_t,
                output_tokens=out_t,
                cached_tokens=cached_t,
                duration_ms=latency_ms,
                status="test_connection",
            )
            self.last_status = {
                "connected": True,
                "model": target_model,
                "latency_ms": latency_ms,
                "error": None,
                "checked_at": utc_now().isoformat(),
            }
            return {**self.last_status, "api_key_configured": True, "budget": get_budget_summary(db)}
        except Exception as exc:
            err = redact_secrets(str(exc))
            self.last_status = {
                "connected": False,
                "model": target_model,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "error": err,
                "checked_at": utc_now().isoformat(),
            }
            return {**self.last_status, "api_key_configured": True, "budget": get_budget_summary(db)}
        finally:
            await client.close()

    async def stream_turn(
        self,
        db: Session,
        model: str,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        stream_id: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: float = 0.35,
        task_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Execute one streaming OpenAI Chat Completions turn with tool calling & budget accounting."""
        enforce_budget_limit(db)

        api_key = get_openai_api_key()
        if not api_key:
            yield {
                "type": "error",
                "error": "OpenAI API key is not configured. Add your sk-... key in Settings -> OpenAI / ChatGPT.",
            }
            return

        import openai

        cancel_event = asyncio.Event()
        sid = stream_id or f"openai_{id(cancel_event)}"
        self._active_streams[sid] = cancel_event

        req_timeout = float(_get_setting(db, "openai_timeout_seconds", 60.0))
        client = openai.AsyncOpenAI(api_key=api_key, timeout=req_timeout)
        t_start = time.perf_counter()
        ttft_ms: Optional[int] = None
        text_parts: List[str] = []
        tool_call_map: Dict[int, Dict[str, str]] = {}
        in_t = 0
        out_t = 0
        cached_t = 0

        is_reasoning_model = model.lower().startswith(("o1", "o3", "o4", "gpt-5", "gpt-6"))
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if is_reasoning_model:
            kwargs["max_completion_tokens"] = max_tokens
            if reasoning_effort and not model.lower().startswith("o1"):
                # OpenAI gpt-5.4+ rejects non-'none' reasoning_effort when function tools are attached on /v1/chat/completions
                if tools and model.lower().startswith(("gpt-5.4", "gpt-5.5", "gpt-6")):
                    kwargs["reasoning_effort"] = "none"
                else:
                    kwargs["reasoning_effort"] = reasoning_effort
        else:
            kwargs["max_tokens"] = max_tokens
            kwargs["temperature"] = temperature
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        try:
            stream = await client.chat.completions.create(**kwargs)
            async for chunk in stream:
                if cancel_event.is_set():
                    yield {"type": "cancelled"}
                    return

                usage = getattr(chunk, "usage", None)
                if usage:
                    in_t = int(getattr(usage, "prompt_tokens", 0) or in_t)
                    out_t = int(getattr(usage, "completion_tokens", 0) or out_t)
                    details = getattr(usage, "prompt_tokens_details", None)
                    if details:
                        cached_t = int(getattr(details, "cached_tokens", 0) or cached_t)

                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if not delta:
                    continue

                content_delta = getattr(delta, "content", None)
                if content_delta:
                    if ttft_ms is None:
                        ttft_ms = int((time.perf_counter() - t_start) * 1000)
                    text_parts.append(content_delta)
                    yield {"type": "token", "delta": content_delta}

                delta_tools = getattr(delta, "tool_calls", None) or []
                for tc in delta_tools:
                    idx = int(getattr(tc, "index", 0) or 0)
                    entry = tool_call_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if getattr(tc, "id", None):
                        entry["id"] = tc.id
                    fn = getattr(tc, "function", None)
                    if fn:
                        if getattr(fn, "name", None):
                            entry["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            entry["arguments"] += fn.arguments

            duration_ms = int((time.perf_counter() - t_start) * 1000)
            full_text = "".join(text_parts)
            if in_t == 0 and out_t == 0 and full_text:
                out_t = max(1, len(full_text) // 4)
                in_t = max(50, sum(len(str(m.get("content", ""))) for m in messages) // 4)

            usage_row = record_openai_usage(
                db=db,
                model=model,
                input_tokens=in_t,
                output_tokens=out_t,
                cached_tokens=cached_t,
                duration_ms=duration_ms,
                task_id=task_id,
                conversation_id=conversation_id,
                status="completed",
            )
            tps = round((out_t / max(0.05, duration_ms / 1000.0)), 1) if out_t else None
            self.last_status = {
                "connected": True,
                "model": model,
                "latency_ms": duration_ms,
                "error": None,
                "checked_at": utc_now().isoformat(),
            }
            self.last_inference = {
                "model": model,
                "ttft_ms": ttft_ms,
                "duration_ms": duration_ms,
                "tokens_per_second": tps,
                "token_count": out_t,
                "status": "completed",
                "error": None,
                "timestamp": utc_now().isoformat(),
            }

            tool_uses: List[Dict[str, Any]] = []
            assistant_tool_calls: List[Dict[str, Any]] = []
            for idx in sorted(tool_call_map.keys()):
                raw_tc = tool_call_map[idx]
                tc_id = raw_tc["id"] or f"call_{idx}_{int(time.time() * 1000)}"
                tc_name = raw_tc["name"]
                raw_args = raw_tc["arguments"] or "{}"
                try:
                    parsed_args = json.loads(raw_args)
                    if not isinstance(parsed_args, dict):
                        parsed_args = {}
                except Exception:
                    parsed_args = {}
                tool_uses.append({"id": tc_id, "name": tc_name, "input": parsed_args})
                assistant_tool_calls.append(
                    {
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": tc_name, "arguments": raw_args},
                    }
                )

            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": full_text or None}
            if assistant_tool_calls:
                assistant_msg["tool_calls"] = assistant_tool_calls

            yield {
                "type": "turn_complete",
                "assistant_message": assistant_msg,
                "tool_uses": tool_uses,
                "usage": {
                    "input_tokens": in_t,
                    "output_tokens": out_t,
                    "cached_tokens": cached_t,
                    "estimated_cost_usd": round(float(usage_row.estimated_cost_usd or 0.0), 6),
                },
            }
        except BudgetExceededError:
            raise
        except Exception as exc:
            err = redact_secrets(str(exc))
            self.last_status = {
                "connected": False,
                "model": model,
                "latency_ms": int((time.perf_counter() - t_start) * 1000),
                "error": err,
                "checked_at": utc_now().isoformat(),
            }
            yield {"type": "error", "error": err}
        finally:
            self._active_streams.pop(sid, None)
            await client.close()


openai_engine = OpenAIEngine()
