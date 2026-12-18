"""Ollama and optional cloud inference client for Baymax."""
import asyncio
import json
import time
import weakref
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from backend.core.config import logger, settings


class OllamaEngine:
    """Manages local Ollama connection, model discovery, streaming chat, and real inference telemetry."""

    def __init__(self, base_url: Optional[str] = None):
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self._semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()
        self._active_streams: Dict[str, asyncio.Event] = {}
        self._active_inference_count: int = 0
        self.last_inference: Dict[str, Any] = {
            "model": None,
            "ttft_ms": None,
            "duration_ms": None,
            "tokens_per_second": None,
            "token_count": None,
            "status": None,
            "error": None,
            "timestamp": None,
        }

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(settings.max_concurrent_inferences)
            self._semaphores[loop] = sem
        return sem

    def set_base_url(self, url: str) -> None:
        self.base_url = url.rstrip("/")

    @property
    def active_inference_count(self) -> int:
        return self._active_inference_count

    async def check_status(self) -> Dict[str, Any]:
        """Verify if Ollama is reachable and return installed and loaded models."""
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                tags_resp = await client.get(f"{self.base_url}/api/tags")
                tags_resp.raise_for_status()
                tags_data = tags_resp.json()

                ps_data = {"models": []}
                try:
                    ps_resp = await client.get(f"{self.base_url}/api/ps")
                    if ps_resp.status_code == 200:
                        ps_data = ps_resp.json()
                except Exception:
                    pass

                models = []
                for m in tags_data.get("models", []):
                    details = m.get("details", {})
                    models.append(
                        {
                            "name": m.get("name"),
                            "model": m.get("model"),
                            "size_bytes": m.get("size", 0),
                            "size_gb": round(m.get("size", 0) / (1024**3), 2),
                            "family": details.get("family", ""),
                            "parameter_size": details.get("parameter_size", ""),
                            "quantization_level": details.get("quantization_level", ""),
                            "modified_at": m.get("modified_at", ""),
                        }
                    )

                running_models = []
                for rm in ps_data.get("models", []):
                    running_models.append(
                        {
                            "name": rm.get("name"),
                            "size_vram": rm.get("size_vram", 0),
                            "size_bytes": rm.get("size", 0),
                            "expires_at": rm.get("expires_at", ""),
                        }
                    )

                latency_ms = round((time.perf_counter() - start) * 1000, 1)
                return {
                    "connected": True,
                    "base_url": self.base_url,
                    "latency_ms": latency_ms,
                    "models": models,
                    "running_models": running_models,
                    "error": None,
                }
        except Exception as exc:
            logger.warning(f"Ollama status check failed ({self.base_url}): {exc}")
            return {
                "connected": False,
                "base_url": self.base_url,
                "latency_ms": None,
                "models": [],
                "running_models": [],
                "error": str(exc),
                "setup_instructions": (
                    "Ensure Ollama is running (`ollama serve` or launch the Ollama Windows app) "
                    "and that the default model is installed (`ollama pull qwen3:4b`)."
                ),
            }

    def register_stream(self, stream_id: str) -> asyncio.Event:
        cancel_event = asyncio.Event()
        self._active_streams[stream_id] = cancel_event
        return cancel_event

    def cancel_stream(self, stream_id: str) -> bool:
        ev = self._active_streams.get(stream_id)
        if ev:
            ev.set()
            return True
        return False

    def unregister_stream(self, stream_id: str) -> None:
        self._active_streams.pop(stream_id, None)

    async def stream_chat(
        self,
        model: str,
        messages: List[Dict[str, str]],
        stream_id: str,
        temperature: float = 0.6,
        keep_alive: str = "10m",
        think: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream chat tokens from Ollama with TTFT, token/s tracking, cancellation, and thinking extraction."""
        cancel_event = self.register_stream(stream_id)
        start_time = time.perf_counter()
        first_token_time: Optional[float] = None

        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "keep_alive": keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": 8192,
                "num_thread": 6,  # Optimized for i5-1145G7 (4C/8T) leaving headroom for OS & services
            },
        }
        if "qwen3" in model.lower():
            payload["think"] = think

        self._active_inference_count += 1
        try:
            async with self._get_semaphore():
                timeout = httpx.Timeout(connect=10.0, read=settings.ollama_timeout_seconds, write=10.0, pool=10.0)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream("POST", f"{self.base_url}/api/chat", json=payload) as response:
                        if response.status_code != 200:
                            err_body = await response.aread()
                            err_text = err_body.decode("utf-8", errors="replace")
                            raise RuntimeError(f"Ollama returned HTTP {response.status_code}: {err_text}")

                        async for line in response.aiter_lines():
                            if cancel_event.is_set():
                                self.last_inference = {
                                    "model": model,
                                    "ttft_ms": int((first_token_time - start_time) * 1000) if first_token_time else None,
                                    "duration_ms": int((time.perf_counter() - start_time) * 1000),
                                    "tokens_per_second": None,
                                    "token_count": None,
                                    "status": "cancelled",
                                    "error": None,
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                }
                                yield {"type": "cancelled"}
                                return

                            if not line.strip():
                                continue

                            data = json.loads(line)
                            if "error" in data:
                                raise RuntimeError(str(data["error"]))

                            msg = data.get("message", {})
                            content_delta = msg.get("content", "")
                            thinking_delta = msg.get("thinking", "")

                            if (content_delta or thinking_delta) and first_token_time is None:
                                first_token_time = time.perf_counter()

                            if thinking_delta:
                                yield {"type": "thinking", "delta": thinking_delta}

                            if content_delta:
                                yield {"type": "token", "delta": content_delta}

                            if data.get("done"):
                                duration_ms = int((time.perf_counter() - start_time) * 1000)
                                ttft_ms = (
                                    int((first_token_time - start_time) * 1000)
                                    if first_token_time is not None
                                    else None
                                )
                                eval_count = data.get("eval_count")
                                eval_duration_ns = data.get("eval_duration")
                                tps = None
                                if isinstance(eval_count, int) and isinstance(eval_duration_ns, int) and eval_duration_ns > 0:
                                    tps = round(eval_count / (eval_duration_ns / 1e9), 1)

                                self.last_inference = {
                                    "model": data.get("model", model),
                                    "ttft_ms": ttft_ms,
                                    "duration_ms": duration_ms,
                                    "tokens_per_second": tps,
                                    "token_count": eval_count,
                                    "status": "completed",
                                    "error": None,
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                }

                                yield {
                                    "type": "done",
                                    "duration_ms": duration_ms,
                                    "ttft_ms": ttft_ms,
                                    "tokens_per_second": tps,
                                    "token_count": eval_count,
                                    "model": data.get("model", model),
                                }
                                return
        except asyncio.CancelledError:
            yield {"type": "cancelled"}
        except Exception as exc:
            err_str = str(exc)
            logger.error(f"Ollama stream error on model '{model}': {err_str}")
            self.last_inference = {
                "model": model,
                "ttft_ms": None,
                "duration_ms": int((time.perf_counter() - start_time) * 1000),
                "tokens_per_second": None,
                "token_count": None,
                "status": "error",
                "error": err_str,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            yield {"type": "error", "error": err_str}
        finally:
            self._active_inference_count = max(0, self._active_inference_count - 1)
            self.unregister_stream(stream_id)

    async def generate_sync(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.5,
        think: bool = False,
    ) -> Dict[str, Any]:
        """Non-streaming completion for background automations and briefings."""
        chunks: List[str] = []
        thinking_chunks: List[str] = []
        stream_id = f"bg-{time.time_ns()}"
        token_count = None
        duration_ms = 0
        ttft_ms = None
        tokens_per_second = None

        async for event in self.stream_chat(
            model=model,
            messages=messages,
            stream_id=stream_id,
            temperature=temperature,
            think=think,
        ):
            if event["type"] == "token":
                chunks.append(event["delta"])
            elif event["type"] == "thinking":
                thinking_chunks.append(event["delta"])
            elif event["type"] == "done":
                token_count = event.get("token_count")
                duration_ms = event.get("duration_ms", 0)
                ttft_ms = event.get("ttft_ms")
                tokens_per_second = event.get("tokens_per_second")
            elif event["type"] == "error":
                raise RuntimeError(event["error"])

        content = "".join(chunks).strip()
        if "<think>" in content and "</think>" in content:
            start_idx = content.find("<think>")
            end_idx = content.find("</think>")
            extracted_think = content[start_idx + 7 : end_idx].strip()
            if extracted_think:
                thinking_chunks.append(extracted_think)
            content = (content[:start_idx] + content[end_idx + 8 :]).strip()

        return {
            "content": content,
            "thinking": "".join(thinking_chunks).strip() or None,
            "token_count": token_count,
            "duration_ms": duration_ms,
            "ttft_ms": ttft_ms,
            "tokens_per_second": tokens_per_second,
        }


ollama_engine = OllamaEngine()
