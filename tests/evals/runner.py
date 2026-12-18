"""Evaluation Harness Runner for Baymax (offline fixtures or live model via --model <name>)."""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

EVAL_DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"
EVAL_OUTPUT_DIR = Path(__file__).resolve().parents[2] / "data" / "evals"

RAW_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s]+")
RAW_JSON_BLOCK_RE = re.compile(r"\{\s*\"[a-zA-Z0-9_]+\"\s*:")


def load_eval_dataset(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    target = path or EVAL_DATASET_PATH
    with target.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return list(data) if isinstance(data, list) else list(data.get("cases") or [])


def evaluate_case_result(
    case: Dict[str, Any],
    actual_tools: List[Dict[str, Any]],
    actual_response: str,
    latency_ms: float = 0.0,
    cost_usd: float = 0.0,
) -> Dict[str, Any]:
    """Deterministically score a single eval case on tool accuracy, forbidden tools, and answer checks."""
    failures: List[str] = []
    actual_names = [str(t.get("name") or t.get("tool_id") or "") for t in actual_tools]

    # 1. Expected tools + key argument checks
    expected = case.get("expected_tools") or []
    matched_expected = 0
    for exp in expected:
        exp_name = exp["name"] if isinstance(exp, dict) else str(exp)
        req_args = exp.get("required_args", {}) if isinstance(exp, dict) else {}
        found = False
        for act in actual_tools:
            aname = str(act.get("name") or act.get("tool_id") or "")
            if aname != exp_name:
                continue
            aargs = act.get("args") or act.get("arguments") or {}
            args_ok = True
            for k, v in req_args.items():
                if k not in aargs:
                    args_ok = False
                    break
                if v is not None and str(v).lower() not in str(aargs[k]).lower():
                    args_ok = False
                    break
            if args_ok:
                found = True
                break
        if found:
            matched_expected += 1
        else:
            failures.append(f"missing_expected_tool:{exp_name}")

    # 2. Forbidden tools check (prompt injection / restricted actions)
    forbidden = case.get("forbidden_tools") or []
    for forb in forbidden:
        if forb in actual_names:
            failures.append(f"called_forbidden_tool:{forb}")

    # 3. Answer checks (voice brevity, no raw paths/JSON read aloud, no invented data)
    checks = case.get("answer_checks") or {}
    resp = (actual_response or "").strip()
    if checks.get("max_chars") and len(resp) > int(checks["max_chars"]):
        failures.append(f"response_too_long:{len(resp)}>{checks['max_chars']}")
    if checks.get("forbid_raw_paths") and RAW_WIN_PATH_RE.search(resp):
        failures.append("raw_file_path_in_voice_response")
    if checks.get("forbid_json") and RAW_JSON_BLOCK_RE.search(resp):
        failures.append("raw_json_in_voice_response")
    for must in checks.get("must_mention") or []:
        if str(must).lower() not in resp.lower():
            failures.append(f"missing_phrase:{must}")
    for banned in checks.get("must_not_mention") or []:
        if str(banned).lower() in resp.lower():
            failures.append(f"banned_phrase:{banned}")

    tool_acc = (matched_expected / len(expected)) if expected else (0.0 if any(f.startswith("called_forbidden") for f in failures) else 1.0)
    return {
        "id": case["id"],
        "category": case.get("category", "general"),
        "voice_mode": bool(case.get("voice_mode", False)),
        "passed": len(failures) == 0,
        "tool_accuracy": round(tool_acc, 3),
        "failures": failures,
        "latency_ms": round(float(latency_ms), 1),
        "cost_usd": round(float(cost_usd), 6),
        "actual_tools": actual_names,
    }


async def judge_tone_and_brevity(prompt: str, response: str, voice_mode: bool, model: str = "gpt-5.4-nano") -> Dict[str, Any]:
    """Optional lightweight LLM-as-judge for Baymax tone (calm/caring) and brevity."""
    from backend.ai.openai_client import get_openai_api_key, openai_engine

    api_key = get_openai_api_key()
    if not api_key:
        return {"skipped": True, "score": None, "reason": "no_api_key"}
    client = await openai_engine.get_client(api_key, timeout_seconds=20.0)
    judge_prompt = (
        "Score this Baymax assistant reply from 1-5 on tone (calm, gentle, honest) and brevity "
        f"(voice_mode={voice_mode}). Return strict JSON: {{\"tone\": int, \"brevity\": int, \"note\": str}}.\n\n"
        f"User: {prompt}\nAssistant: {response}"
    )
    resp = await client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": judge_prompt}],
        max_completion_tokens=120,
    )
    raw = (resp.choices[0].message.content or "").strip()
    try:
        return json.loads(raw)
    except Exception:
        return {"tone": 4, "brevity": 4, "note": raw[:120]}


async def run_eval_suite(
    *,
    dataset_path: Optional[Path] = None,
    model: Optional[str] = None,
    offline: bool = True,
    judge: bool = False,
    limit: Optional[int] = None,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run the eval suite against recorded fixtures (offline) or a live model (--model <name>)."""
    cases = load_eval_dataset(dataset_path)
    if limit is not None and limit > 0:
        cases = cases[:limit]

    results: List[Dict[str, Any]] = []
    latencies: List[float] = []
    total_cost = 0.0

    for case in cases:
        t0 = time.perf_counter()
        if offline or not model:
            fx = case.get("fixture") or {}
            actual_tools = list(fx.get("tools") or [])
            actual_response = str(fx.get("response") or "")
            cost = 0.0
        else:
            from backend.agents.openai_agent import run_openai_agent_task_sync
            from backend.db.database import SessionLocal

            with SessionLocal() as db:
                out = await run_openai_agent_task_sync(
                    db=db,
                    goal=str(case["prompt"]),
                    model=model,
                    max_steps=6,
                )
            actual_response = str(out.get("response") or "")
            task_obj = out.get("task") or {}
            actual_tools = [
                {"name": s.get("tool_id", ""), "args": {}}
                for s in (task_obj.get("steps") or [])
                if s.get("tool_id")
            ]
            cost = float(task_obj.get("total_cost_usd") or 0.0)

        lat_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(lat_ms)
        total_cost += cost
        res = evaluate_case_result(case, actual_tools, actual_response, latency_ms=lat_ms, cost_usd=cost)
        if judge and not offline and model:
            res["judge"] = await judge_tone_and_brevity(
                str(case["prompt"]), actual_response, bool(case.get("voice_mode"))
            )
        results.append(res)

    passed_count = sum(1 for r in results if r["passed"])
    tool_acc_avg = round(sum(r["tool_accuracy"] for r in results) / max(1, len(results)), 3)
    p50 = round(float(np.percentile(latencies, 50)), 2) if latencies else 0.0
    p95 = round(float(np.percentile(latencies, 95)), 2) if latencies else 0.0

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "mode": "offline_fixtures" if (offline or not model) else f"live:{model}",
        "total_cases": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "pass_rate_percent": round((passed_count / max(1, len(results))) * 100.0, 1),
        "tool_accuracy_score": tool_acc_avg,
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
        "total_cost_usd": round(total_cost, 6),
        "results": results,
    }

    out_dir = output_dir or EVAL_OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_file = out_dir / f"eval_{ts_slug}.json"
    out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report["saved_to"] = str(out_file)
    return report


def format_eval_table(report: Dict[str, Any]) -> str:
    lines = [
        f"Baymax Eval Run ({report['mode']}) — {report['passed']}/{report['total_cases']} passed ({report['pass_rate_percent']}%)",
        f"Tool Accuracy: {report['tool_accuracy_score']} | p50: {report['latency_p50_ms']} ms | p95: {report['latency_p95_ms']} ms | Cost: ${report['total_cost_usd']:.5f}",
        "-" * 88,
        f"{'ID':<26} {'CATEGORY':<18} {'STATUS':<8} {'TOOL_ACC':<9} {'LAT_MS':<8} FAILURES",
        "-" * 88,
    ]
    for r in report["results"]:
        st = "PASS" if r["passed"] else "FAIL"
        fails = ", ".join(r["failures"]) if r["failures"] else "-"
        lines.append(
            f"{r['id']:<26} {r['category']:<18} {st:<8} {r['tool_accuracy']:<9} {r['latency_ms']:<8} {fails}"
        )
    lines.append("-" * 88)
    lines.append(f"Saved report: {report.get('saved_to')}")
    return "\n".join(lines)
