"""Proactive Event-Driven Triggers & Missed-Notifications Router."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import ProactiveTriggerRule, get_db

router = APIRouter(tags=["triggers"])


class TriggerRuleCreateRequest(BaseModel):
    name: str
    source: str  # gmail | canvas | calendar | minecraft
    condition: Dict[str, Any] = {}
    agent_instruction: str
    enabled: bool = True
    cooldown_seconds: int = 300


class TriggerRuleUpdateRequest(BaseModel):
    name: Optional[str] = None
    condition: Optional[Dict[str, Any]] = None
    agent_instruction: Optional[str] = None
    enabled: Optional[bool] = None
    cooldown_seconds: Optional[int] = None


def _serialize_trigger_rule(rule: ProactiveTriggerRule) -> Dict[str, Any]:
    try:
        cond = json.loads(rule.condition_json or "{}")
    except Exception:
        cond = {}
    return {
        "id": rule.id,
        "name": rule.name,
        "source": rule.source,
        "condition": cond,
        "agent_instruction": rule.agent_instruction,
        "enabled": bool(rule.enabled),
        "cooldown_seconds": int(rule.cooldown_seconds or 300),
        "last_triggered_at": rule.last_triggered_at.isoformat() if rule.last_triggered_at else None,
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
    }


@router.get("/api/triggers")
async def list_trigger_rules(db: Session = Depends(get_db)):
    rules = db.query(ProactiveTriggerRule).order_by(ProactiveTriggerRule.created_at.desc()).all()
    return {"triggers": [_serialize_trigger_rule(r) for r in rules]}


@router.post("/api/triggers")
async def create_trigger_rule(req: TriggerRuleCreateRequest, db: Session = Depends(get_db)):
    src = req.source.strip().lower()
    if src not in ("gmail", "canvas", "calendar", "minecraft"):
        raise HTTPException(status_code=400, detail="source must be one of: gmail, canvas, calendar, minecraft")
    rule = ProactiveTriggerRule(
        name=req.name.strip()[:160],
        source=src,
        condition_json=json.dumps(req.condition or {}),
        agent_instruction=req.agent_instruction.strip(),
        enabled=bool(req.enabled),
        cooldown_seconds=max(30, int(req.cooldown_seconds or 300)),
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return _serialize_trigger_rule(rule)


@router.patch("/api/triggers/{rule_id}")
async def update_trigger_rule(rule_id: str, req: TriggerRuleUpdateRequest, db: Session = Depends(get_db)):
    rule = db.query(ProactiveTriggerRule).filter(ProactiveTriggerRule.id == rule_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="Trigger rule not found")
    if req.name is not None:
        rule.name = req.name.strip()[:160]
    if req.condition is not None:
        rule.condition_json = json.dumps(req.condition)
    if req.agent_instruction is not None:
        rule.agent_instruction = req.agent_instruction.strip()
    if req.enabled is not None:
        rule.enabled = bool(req.enabled)
    if req.cooldown_seconds is not None:
        rule.cooldown_seconds = max(30, int(req.cooldown_seconds))
    db.commit()
    db.refresh(rule)
    return _serialize_trigger_rule(rule)


@router.delete("/api/triggers/{rule_id}")
async def delete_trigger_rule(rule_id: str, db: Session = Depends(get_db)):
    rule = db.query(ProactiveTriggerRule).filter(ProactiveTriggerRule.id == rule_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="Trigger rule not found")
    db.delete(rule)
    db.commit()
    return {"deleted": True, "id": rule_id}


@router.get("/api/notifications/what-did-i-miss")
async def what_did_i_miss_endpoint(db: Session = Depends(get_db)):
    from backend.services.proactive_speech import build_what_did_i_miss_summary

    return {"summary": build_what_did_i_miss_summary(db)}
