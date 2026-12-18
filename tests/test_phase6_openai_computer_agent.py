"""Phase 06 Automated Acceptance Tests: ChatGPT (OpenAI) Computer Agent, $10/mo Budget & Safety."""
import asyncio
import http.server
import json
import socketserver
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from backend.agents.tools import (
    clear_emergency_stop,
    export_openai_tools,
)
from backend.ai.openai_client import (
    DEFAULT_OPENAI_MODEL,
    BudgetExceededError,
    calculate_openai_cost,
    get_budget_summary,
    get_openai_api_key,
    is_openai_model,
    openai_engine,
    save_openai_api_key,
)
from backend.api.main import app
from backend.computer.browser import browser_service
from backend.computer.desktop import capture_screenshot, list_monitors
from backend.computer.minecraft_diagnostics import diagnose_minecraft_performance
from backend.computer.shell_and_files import (
    classify_shell_command,
    get_approved_directories,
    is_path_approved,
    read_file_safe,
)
from backend.db.database import (
    AgentTask,
    ApiUsageLog,
    AppSetting,
    Conversation,
    NotificationItem,
    SessionLocal,
    ToolActionApproval,
    init_db,
)
from backend.security.credentials import get_or_create_api_token, redact_secrets


def _restore_settings_and_key(prev_key: str | None, prev_budget: float, prev_warn: float, prev_cutoff: bool):
    save_openai_api_key(prev_key or "")
    clear_emergency_stop()
    with SessionLocal() as db:
        for k, v in [
            ("monthly_budget_usd", prev_budget),
            ("budget_warning_usd", prev_warn),
            ("hard_budget_cutoff_enabled", prev_cutoff),
            ("selected_model", DEFAULT_OPENAI_MODEL),
        ]:
            row = db.query(AppSetting).filter(AppSetting.key == k).first()
            if row:
                row.value_json = json.dumps(v)
        db.commit()


def test_openai_pricing_math_model_detection_and_secret_redaction():
    assert is_openai_model("gpt-5-mini") is True
    assert is_openai_model("gpt-4o") is True
    assert is_openai_model("o4-mini") is True
    assert is_openai_model("qwen3:4b") is False

    # gpt-5-mini: $0.25/1M uncached input, $0.025/1M cached input, $2.00/1M output
    cost = calculate_openai_cost(
        "gpt-5-mini",
        input_tokens=100_000,
        output_tokens=10_000,
        cached_tokens=40_000,
    )
    expected = (60_000 / 1e6) * 0.25 + (40_000 / 1e6) * 0.025 + (10_000 / 1e6) * 2.00
    assert abs(cost - expected) < 1e-9

    leaked = "Error connecting with key sk-proj-TESTSECRETKEY1234567890"
    redacted = redact_secrets(leaked)
    assert "TESTSECRETKEY1234567890" not in redacted
    assert "[REDACTED_CREDENTIAL]" in redacted


def test_path_allowlist_shell_tiers_and_openai_tool_export():
    init_db()
    with SessionLocal() as db:
        approved = get_approved_directories(db)
        assert is_path_approved(Path(r"C:\Baymax\data\notes"), approved) is True
        assert is_path_approved(Path(r"C:\Windows\System32\drivers\etc\hosts"), approved) is False

        with pytest.raises(PermissionError):
            read_file_safe(db, r"C:\Windows\System32\drivers\etc\hosts")

        no_gui_tools, mapping = export_openai_tools(db, include_computer_use=False)
        assert "windows__system_metrics" in mapping
        assert "files__recycle" in mapping
        assert "windows__desktop_action" not in mapping
        assert "system__shell_exec" not in mapping
        assert all(t["type"] == "function" for t in no_gui_tools)

        with_gui_tools, gui_map = export_openai_tools(db, include_computer_use=True)
        assert "windows__desktop_action" in gui_map
        assert any(t["function"]["name"] == "windows__desktop_action" for t in with_gui_tools)

    assert classify_shell_command("Get-Process") == "automatic"
    assert classify_shell_command("mkdir temp_folder") == "managed"
    assert classify_shell_command("Remove-Item C:\\Baymax\\data\\foo.txt -Force") == "protected"
    assert classify_shell_command("shutdown /r /t 0") == "protected"


def test_real_desktop_capture_and_minecraft_diagnostics():
    init_db()
    mons = list_monitors()
    assert len(mons) >= 1
    try:
        shot = capture_screenshot(monitor_index=1, max_width=1024)
        assert shot["scaled_width"] <= 1024
        assert shot["scaled_height"] > 0
        assert len(shot["base64"]) > 100
    except RuntimeError as exc:
        assert "Desktop screen capture unavailable" in str(exc)

    with SessionLocal() as db:
        diag = asyncio.run(diagnose_minecraft_performance(db))
        assert "system_snapshot" in diag
        assert "minecraft_snapshot" in diag
        assert isinstance(diag["findings"], list)


@pytest.mark.asyncio
async def test_budget_warning_hard_cutoff_and_local_fallback():
    init_db()
    prev_key = get_openai_api_key()
    with SessionLocal() as db:
        b_row = db.query(AppSetting).filter(AppSetting.key == "monthly_budget_usd").first()
        w_row = db.query(AppSetting).filter(AppSetting.key == "budget_warning_usd").first()
        c_row = db.query(AppSetting).filter(AppSetting.key == "hard_budget_cutoff_enabled").first()
        prev_budget = float(json.loads(b_row.value_json)) if b_row else 10.0
        prev_warn = float(json.loads(w_row.value_json)) if w_row else 8.0
        prev_cutoff = bool(json.loads(c_row.value_json)) if c_row else True

    test_log_ids: list[str] = []
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
            key_res = await client.post("/api/ai/openai/key", json={"api_key": "sk-proj-mocked-budget-key-123456"})
            assert key_res.status_code == 200
            assert key_res.json()["api_key_configured"] is True

            await client.put(
                "/api/settings",
                json={"updates": {"monthly_budget_usd": 10.0, "budget_warning_usd": 8.0, "hard_budget_cutoff_enabled": True}},
            )

            with SessionLocal() as db:
                log1 = ApiUsageLog(
                    id=f"test-usage-{uuid.uuid4().hex[:8]}",
                    provider="openai",
                    model=DEFAULT_OPENAI_MODEL,
                    input_tokens=1000,
                    output_tokens=500,
                    estimated_cost_usd=8.50,
                    prompt_tier="openai",
                    status="completed",
                )
                test_log_ids.append(log1.id)
                db.add(log1)
                db.commit()

            b1 = await client.get("/api/ai/budget")
            assert b1.status_code == 200
            summary1 = b1.json()["summary"]
            assert summary1["warning_reached"] is True
            assert summary1["cutoff_reached"] is False

            with SessionLocal() as db:
                log2 = ApiUsageLog(
                    id=f"test-usage-{uuid.uuid4().hex[:8]}",
                    provider="openai",
                    model=DEFAULT_OPENAI_MODEL,
                    input_tokens=1000,
                    output_tokens=500,
                    estimated_cost_usd=1.75,
                    prompt_tier="openai",
                    status="completed",
                )
                test_log_ids.append(log2.id)
                db.add(log2)
                db.commit()

            b2 = await client.get("/api/ai/budget")
            summary2 = b2.json()["summary"]
            assert summary2["cutoff_reached"] is True

            with SessionLocal() as db:
                with pytest.raises(BudgetExceededError):
                    async for _ in openai_engine.stream_turn(
                        db=db,
                        model=DEFAULT_OPENAI_MODEL,
                        messages=[{"role": "user", "content": "Hello"}],
                    ):
                        pass

            tel_res = await client.get("/api/telemetry")
            assert tel_res.status_code == 200
            assert tel_res.json()["openai"]["budget"]["cutoff_reached"] is True
            mc_res = await client.get("/api/minecraft")
            assert mc_res.status_code == 200
    finally:
        with SessionLocal() as db:
            if test_log_ids:
                db.query(ApiUsageLog).filter(ApiUsageLog.id.in_(test_log_ids)).delete(synchronize_session=False)
            db.query(NotificationItem).filter(NotificationItem.dedupe_key.like("budget_%")).delete(synchronize_session=False)
            db.commit()
        _restore_settings_and_key(prev_key, prev_budget, prev_warn, prev_cutoff)


@pytest.mark.asyncio
async def test_openai_agent_loop_real_file_ops_recycle_protected_approval_and_emergency_stop():
    init_db()
    prev_key = get_openai_api_key()
    with SessionLocal() as db:
        b_row = db.query(AppSetting).filter(AppSetting.key == "monthly_budget_usd").first()
        w_row = db.query(AppSetting).filter(AppSetting.key == "budget_warning_usd").first()
        c_row = db.query(AppSetting).filter(AppSetting.key == "hard_budget_cutoff_enabled").first()
        prev_budget = float(json.loads(b_row.value_json)) if b_row else 10.0
        prev_warn = float(json.loads(w_row.value_json)) if w_row else 8.0
        prev_cutoff = bool(json.loads(c_row.value_json)) if c_row else True

    scratch_file = Path(r"C:\Baymax\data") / f"phase6_oai_{uuid.uuid4().hex[:6]}.txt"
    conv_id = None
    created_task_ids: list[str] = []

    try:
        save_openai_api_key("sk-proj-mocked-agent-key-123456")

        async def _make_stream(text: str = "", tc: dict | None = None):
            if text:
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=None))],
                    usage=None,
                )
            if tc:
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content=None,
                                tool_calls=[
                                    SimpleNamespace(
                                        index=0,
                                        id=tc["id"],
                                        function=SimpleNamespace(
                                            name=tc["name"],
                                            arguments=json.dumps(tc["input"]),
                                        ),
                                    )
                                ],
                            )
                        )
                    ],
                    usage=None,
                )
            yield SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(
                    prompt_tokens=320,
                    completion_tokens=48,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=0),
                ),
            )

        call_queue = [
            (
                "Writing your file first. ",
                {
                    "id": "call_write_1",
                    "name": "files__write_or_edit",
                    "input": {
                        "path": str(scratch_file),
                        "content": "Phase 06 ChatGPT GPT-5-mini verification note",
                        "mode": "write",
                    },
                },
            ),
            (
                "Requesting Protected Recycle Bin confirmation.",
                {
                    "id": "call_recycle_2",
                    "name": "files__recycle",
                    "input": {"path": str(scratch_file)},
                },
            ),
            (
                "Done! Moved to the Windows Recycle Bin after your confirmation.",
                None,
            ),
        ]

        class _FakeCompletions:
            @staticmethod
            async def create(**kwargs):
                txt, tc = call_queue.pop(0)
                return _make_stream(txt, tc)

        class _FakeOpenAI:
            chat = SimpleNamespace(completions=_FakeCompletions())

            async def close(self):
                return None

        with patch("openai.AsyncOpenAI", return_value=_FakeOpenAI()):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
                c_res = await client.post("/api/conversations", json={"title": "ChatGPT Agent Test", "model": DEFAULT_OPENAI_MODEL})
                assert c_res.status_code == 200
                conv_id = c_res.json()["id"]

                events = []
                async with client.stream(
                    "POST",
                    f"/api/conversations/{conv_id}/messages/stream",
                    json={"content": f"Create {scratch_file} and recycle it", "model": DEFAULT_OPENAI_MODEL},
                ) as resp:
                    assert resp.status_code == 200
                    async for line in resp.aiter_lines():
                        if line.startswith("data:"):
                            events.append(json.loads(line.replace("data:", "", 1).strip()))

                tool_evs = [e for e in events if e.get("type") == "tool_event"]
                approval_evs = [e for e in events if e.get("type") == "tool_approval_required"]
                done_evs = [e for e in events if e.get("type") == "done"]

                assert any(e["event"]["tool_id"] == "files.write_or_edit" and e["event"]["status"] == "executed" for e in tool_evs)
                assert scratch_file.exists() and "GPT-5-mini" in scratch_file.read_text(encoding="utf-8")
                assert len(approval_evs) == 1
                approval_id = approval_evs[0]["approval"]["id"]
                created_task_ids.append(approval_evs[0]["task_id"])
                assert len(done_evs) == 1

                dec_res = await client.post(f"/api/tools/approvals/{approval_id}/decide", json={"approve": True})
                assert dec_res.status_code == 200
                dec_data = dec_res.json()
                assert dec_data["status"] == "executed"
                assert not scratch_file.exists()
                assert dec_data["agent_resume"]["task"]["status"] == "completed"
                assert "Recycle Bin" in dec_data["agent_resume"]["response"]

                stop_res = await client.post("/api/agent/emergency-stop", json={"reason": "Test halt"})
                assert stop_res.status_code == 200
                assert stop_res.json()["emergency_stop"]["active"] is True

                blocked_tool = await client.post("/api/tools/invoke", json={"tool_id": "windows.system_metrics", "parameters": {}})
                assert blocked_tool.status_code == 403

                res_res = await client.post("/api/agent/resume")
                assert res_res.status_code == 200
                assert res_res.json()["emergency_stop"]["active"] is False

                ok_tool = await client.post("/api/tools/invoke", json={"tool_id": "windows.system_metrics", "parameters": {}})
                assert ok_tool.status_code == 200
                assert ok_tool.json()["status"] == "executed"
                assert "cpu_usage_percent" in ok_tool.json()["result"]
    finally:
        if scratch_file.exists():
            scratch_file.unlink(missing_ok=True)
        with SessionLocal() as db:
            if conv_id:
                db.query(Conversation).filter(Conversation.id == conv_id).delete(synchronize_session=False)
                db.query(ApiUsageLog).filter(ApiUsageLog.conversation_id == conv_id).delete(synchronize_session=False)
                db.query(ToolActionApproval).filter(ToolActionApproval.conversation_id == conv_id).delete(synchronize_session=False)
            if created_task_ids:
                db.query(AgentTask).filter(AgentTask.id.in_(created_task_ids)).delete(synchronize_session=False)
            db.commit()
        _restore_settings_and_key(prev_key, prev_budget, prev_warn, prev_cutoff)


@pytest.mark.asyncio
async def test_playwright_browser_navigation_and_captcha_guard():
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/captcha":
                body = b"<html><title>Security Check</title><body><div class='g-recaptcha'>Verify you are human</div></body></html>"
            else:
                body = (
                    b"<html><title>Baymax Local Page</title><body>"
                    b"<h1>Test Portal</h1><input id='q' name='q' placeholder='Search'/>"
                    b"<button id='go' onclick=\"document.querySelector('h1').textContent='Clicked!'\">Go</button>"
                    b"</body></html>"
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        nav = await browser_service.open_url(f"http://127.0.0.1:{port}/")
        assert "Baymax Local Page" in nav["title"]
        assert not nav.get("blocked")

        fill = await browser_service.fill_field("#q", "hello baymax")
        assert fill["filled"] == "#q"

        click = await browser_service.click_element("#go")
        assert click["clicked"] == "#go"
        dom = await browser_service.extract_dom_summary()
        assert "Clicked!" in dom["text"]

        cap = await browser_service.open_url(f"http://127.0.0.1:{port}/captcha")
        assert cap.get("blocked") is True
        assert "blocked by anti-bot/captcha" in cap.get("reason", "").lower()
    finally:
        await browser_service.close()
        httpd.shutdown()
        httpd.server_close()
