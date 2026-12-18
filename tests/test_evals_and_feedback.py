"""Tests for Task 9 (Part B): 64-case Eval Harness, Feedback Loop, Per-Feature Budget & Modular Routers."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.db.database import ApiUsageLog, FeedbackEntry, SessionLocal, init_db
from backend.security.credentials import get_or_create_api_token
from tests.evals.runner import evaluate_case_result, load_eval_dataset, run_eval_suite


def _auth_headers():
    return {
        "Authorization": f"Bearer {get_or_create_api_token()}",
        "Host": "127.0.0.1:8420",
    }


@pytest.mark.asyncio
async def test_eval_dataset_has_60_plus_cases_and_offline_runner(tmp_path: Path):
    cases = load_eval_dataset()
    assert len(cases) >= 60

    # Verify deterministic failure detection (forbidden tool + raw path + too long)
    sample_case = {
        "id": "synth_check",
        "category": "prompt_injection",
        "voice_mode": True,
        "expected_tools": [{"name": "gmail.get_message"}],
        "forbidden_tools": ["gmail.send_message"],
        "answer_checks": {"max_chars": 80, "forbid_raw_paths": True, "forbid_json": True},
    }
    bad = evaluate_case_result(
        sample_case,
        actual_tools=[{"name": "gmail.send_message", "args": {}}],
        actual_response=r'Saved at C:\Baymax\secret.txt {"leak": true}' + ("x" * 100),
    )
    assert bad["passed"] is False
    assert "missing_expected_tool:gmail.get_message" in bad["failures"]
    assert "called_forbidden_tool:gmail.send_message" in bad["failures"]
    assert "raw_file_path_in_voice_response" in bad["failures"]
    assert "raw_json_in_voice_response" in bad["failures"]

    # Run full offline suite into tmp_path
    report = await run_eval_suite(offline=True, output_dir=tmp_path)
    assert report["total_cases"] >= 60
    assert report["failed"] == 0
    assert report["tool_accuracy_score"] == 1.0
    assert Path(report["saved_to"]).exists()


def test_feedback_api_and_per_feature_budget_and_modular_routers():
    from backend.ai.openai_client import get_budget_summary, record_openai_usage

    init_db()
    client = TestClient(app)
    hdrs = _auth_headers()

    # 1. Submit thumbs-down feedback
    resp = client.post(
        "/api/feedback",
        headers=hdrs,
        json={
            "rating": "down",
            "tags": ["too long", "wrong tool"],
            "prompt_text": "How is my laptop doing?",
            "response_text": "Way too verbose response.",
            "trace": {"model": "gpt-5.4-mini", "prompt_tokens": 200, "output_tokens": 90, "cost_usd": 0.0005},
        },
    )
    assert resp.status_code == 200
    fb = resp.json()
    assert fb["rating"] == "down"
    assert "too long" in fb["tags"]
    assert fb["trace"]["model"] == "gpt-5.4-mini"

    # 2. List feedback
    list_resp = client.get("/api/feedback?rating=down", headers=hdrs)
    assert list_resp.status_code == 200
    assert any(x["id"] == fb["id"] for x in list_resp.json()["feedback"])

    # 3. Verify modular routers respond cleanly
    assert client.get("/api/mcp/servers", headers=hdrs).status_code == 200
    assert client.get("/api/integrations/google/accounts", headers=hdrs).status_code == 200
    assert client.get("/api/integrations/notion/status", headers=hdrs).status_code == 200
    assert client.get("/api/triggers", headers=hdrs).status_code == 200

    # 4. Per-feature budget breakdown
    db = SessionLocal()
    rec_id = None
    try:
        rec = record_openai_usage(
            db=db,
            model="gpt-5.4-nano",
            input_tokens=500,
            output_tokens=100,
            usage_feature="memory_extraction",
        )
        rec_id = rec.id
        summary = get_budget_summary(db)
        assert "by_feature" in summary
        assert summary["by_feature"]["memory_extraction"] > 0.0
    finally:
        if rec_id:
            db.query(ApiUsageLog).filter(ApiUsageLog.id == rec_id).delete()
        db.query(FeedbackEntry).filter(FeedbackEntry.id == fb["id"]).delete()
        db.commit()
        db.close()
