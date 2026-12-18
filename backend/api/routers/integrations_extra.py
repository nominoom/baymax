"""Multi-Account Google & Notion Integration Endpoints Router."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.integrations.adapters.notion import get_notion_token, save_notion_token
from backend.security.google_oauth import (
    list_google_accounts,
    revoke_and_disconnect_google,
    update_google_account_label,
)

router = APIRouter(prefix="/api/integrations", tags=["integrations-extra"])


class AccountLabelRequest(BaseModel):
    label: str


class NotionConnectRequest(BaseModel):
    token: str


@router.get("/google/accounts")
async def get_google_accounts():
    return {"accounts": list_google_accounts()}


@router.patch("/google/accounts/{account_id}")
async def patch_google_account_label(account_id: str, req: AccountLabelRequest):
    updated = update_google_account_label(account_id, req.label)
    if not updated:
        raise HTTPException(status_code=404, detail="Google account not found")
    return updated


@router.delete("/google/accounts/{account_id}")
async def delete_google_account(account_id: str):
    return await revoke_and_disconnect_google(account_id=account_id)


@router.get("/notion/status")
async def notion_status():
    return {"connected": bool(get_notion_token())}


@router.post("/notion/connect")
async def connect_notion(req: NotionConnectRequest, db: Session = Depends(get_db)):
    if not req.token.strip():
        raise HTTPException(status_code=400, detail="Notion token is required")
    save_notion_token(req.token.strip())
    return {"connected": True}


@router.delete("/notion/disconnect")
async def disconnect_notion():
    save_notion_token(None)
    return {"connected": False}
