"""Notion REST API Adapter (token stored in Windows Credential Manager via keyring)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from backend.security.credentials import delete_secret, get_secret, redact_secrets, store_secret

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
NOTION_TOKEN_KEY = "notion_api_token"


def save_notion_token(token: Optional[str]) -> bool:
    if token is None or not token.strip():
        return delete_secret(NOTION_TOKEN_KEY)
    return store_secret(NOTION_TOKEN_KEY, token.strip())


def get_notion_token() -> Optional[str]:
    tok = get_secret(NOTION_TOKEN_KEY)
    return tok.strip() if tok and tok.strip() else None


def _headers() -> Dict[str, str]:
    tok = get_notion_token()
    if not tok:
        raise PermissionError("Notion API token is not configured. Add it in Integrations -> Notion.")
    return {
        "Authorization": f"Bearer {tok}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


def _plain_text_from_rich(rich: List[Dict[str, Any]]) -> str:
    return "".join(str(r.get("plain_text") or "") for r in (rich or []) if isinstance(r, dict)).strip()


def _extract_title(obj: Dict[str, Any]) -> str:
    props = obj.get("properties") or {}
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            t = _plain_text_from_rich(prop.get("title") or [])
            if t:
                return t
    if obj.get("title"):
        return _plain_text_from_rich(obj.get("title") or [])
    return "(Untitled)"


async def search_notion(query: str = "", filter_type: Optional[str] = None, max_results: int = 10) -> Dict[str, Any]:
    """Search Notion pages and databases."""
    body: Dict[str, Any] = {"page_size": max(1, min(25, max_results))}
    if query and query.strip():
        body["query"] = query.strip()
    if filter_type in ("page", "database"):
        body["filter"] = {"value": filter_type, "property": "object"}

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(f"{NOTION_API_BASE}/search", headers=_headers(), json=body)
        if resp.status_code != 200:
            raise RuntimeError(f"Notion search failed ({resp.status_code}): {redact_secrets(resp.text[:200])}")
        data = resp.json()

    items = []
    for r in data.get("results", []):
        items.append(
            {
                "id": r.get("id"),
                "object": r.get("object"),
                "title": _extract_title(r),
                "url": r.get("url"),
                "last_edited_time": r.get("last_edited_time"),
            }
        )
    return {"query": query, "count": len(items), "results": items}


async def read_notion_page(page_id: str) -> Dict[str, Any]:
    """Read a Notion page's metadata and child text blocks."""
    hdrs = _headers()
    async with httpx.AsyncClient(timeout=15.0) as client:
        p_resp = await client.get(f"{NOTION_API_BASE}/pages/{page_id}", headers=hdrs)
        if p_resp.status_code != 200:
            raise RuntimeError(f"Notion page read failed ({p_resp.status_code}): {redact_secrets(p_resp.text[:200])}")
        page = p_resp.json()
        b_resp = await client.get(
            f"{NOTION_API_BASE}/blocks/{page_id}/children",
            headers=hdrs,
            params={"page_size": 50},
        )
        blocks = b_resp.json().get("results", []) if b_resp.status_code == 200 else []

    lines: List[str] = []
    for blk in blocks:
        btype = blk.get("type", "")
        bobj = blk.get(btype) or {}
        txt = _plain_text_from_rich(bobj.get("rich_text") or [])
        if txt:
            lines.append(txt)
    return {
        "id": page.get("id"),
        "title": _extract_title(page),
        "url": page.get("url"),
        "content_untrusted": "\n".join(lines)[:6000],
    }


async def create_notion_page(
    parent_id: str,
    title: str,
    content: str = "",
    parent_type: str = "page_id",
) -> Dict[str, Any]:
    """Create a new Notion page (or database row when parent_type='database_id')."""
    parent = {parent_type: parent_id}
    if parent_type == "database_id":
        props: Dict[str, Any] = {
            "Name": {"title": [{"text": {"content": title[:200]}}]},
        }
    else:
        props = {
            "title": {"title": [{"text": {"content": title[:200]}}]},
        }
    body: Dict[str, Any] = {"parent": parent, "properties": props}
    if content and content.strip():
        body["children"] = [
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": line[:1900]}}]},
            }
            for line in content.strip().splitlines()[:20]
            if line.strip()
        ]
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(f"{NOTION_API_BASE}/pages", headers=_headers(), json=body)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Notion create page failed ({resp.status_code}): {redact_secrets(resp.text[:200])}")
        created = resp.json()
    return {"created": True, "id": created.get("id"), "title": title, "url": created.get("url")}


async def append_notion_blocks(page_id: str, text: str) -> Dict[str, Any]:
    """Append paragraph blocks to an existing Notion page."""
    children = [
        {
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": line[:1900]}}]},
        }
        for line in (text or "").strip().splitlines()[:20]
        if line.strip()
    ]
    if not children:
        raise ValueError("text cannot be empty when appending to a Notion page.")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.patch(
            f"{NOTION_API_BASE}/blocks/{page_id}/children",
            headers=_headers(),
            json={"children": children},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Notion append failed ({resp.status_code}): {redact_secrets(resp.text[:200])}")
    return {"appended": True, "page_id": page_id, "blocks_added": len(children)}
