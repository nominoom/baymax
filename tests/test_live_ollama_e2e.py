"""End-to-end live Ollama (qwen3:4b) streaming chat and SQLite persistence test."""
import json
import pytest
from httpx import ASGITransport, AsyncClient

from backend.api.main import app
from backend.db.database import init_db
from backend.security.credentials import get_or_create_api_token


@pytest.mark.asyncio
async def test_live_ollama_streaming_chat_and_persistence():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        # 1. Verify Ollama is connected and qwen3:4b is available
        health_res = await client.get("/api/health")
        assert health_res.status_code == 200
        health_data = health_res.json()
        assert health_data["ollama"]["connected"] is True, f"Ollama not connected: {health_data['ollama']}"
        model_names = [m["name"] for m in health_data["ollama"]["models"]]
        assert "qwen3:4b" in model_names

        # 2. Create a new conversation
        conv_res = await client.post(
            "/api/conversations",
            json={"title": "Live Inference Verification", "model": "qwen3:4b"},
        )
        assert conv_res.status_code == 200
        conv_id = conv_res.json()["id"]

        # 3. Stream a real chat message and also include an explicit memory trigger
        events = []
        async with client.stream(
            "POST",
            f"/api/conversations/{conv_id}/messages/stream",
            json={
                "content": "Remember that my EECS 482 Operating Systems final project is due December 8. Also reply with a one-sentence greeting confirming you are Baymax.",
                "model": "qwen3:4b",
                "think": False,
            },
            timeout=90.0,
        ) as stream_resp:
            assert stream_resp.status_code == 200
            async for line in stream_resp.aiter_lines():
                if line.startswith("data:"):
                    payload = json.loads(line.replace("data:", "", 1).strip())
                    events.append(payload)

        event_types = [e["type"] for e in events]
        assert "meta" in event_types
        assert "token" in event_types
        assert "done" in event_types

        done_ev = next(e for e in events if e["type"] == "done")
        assistant_msg = done_ev["message"]
        assert assistant_msg["status"] == "completed"
        assert len(assistant_msg["content"].strip()) > 5

        # 4. Verify conversation messages persisted in SQLite
        conv_detail = await client.get(f"/api/conversations/{conv_id}")
        assert conv_detail.status_code == 200
        messages = conv_detail.json()["messages"]
        assert len(messages) == 2
        assert messages[0]["role"] == "user"
        assert messages[1]["role"] == "assistant"
        assert messages[1]["content"] == assistant_msg["content"]
