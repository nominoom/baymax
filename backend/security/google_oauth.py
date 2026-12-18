"""Shared Google OAuth 2.0 PKCE Authorization Code Flow & Token Refresh Manager."""
import base64
import hashlib
import secrets
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx

from backend.core.config import logger, settings
from backend.security.credentials import (
    delete_secret,
    get_json_secret,
    redact_secrets,
    store_json_secret,
)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

# Incremental least-privilege scopes per Google integration
GOOGLE_SERVICE_SCOPES: Dict[str, Dict[str, str]] = {
    "google_calendar": {
        "read": "https://www.googleapis.com/auth/calendar.readonly",
        "write": "https://www.googleapis.com/auth/calendar.events",
    },
    "gmail": {
        "read": "https://www.googleapis.com/auth/gmail.readonly",
        "compose": "https://www.googleapis.com/auth/gmail.compose",
        "send": "https://www.googleapis.com/auth/gmail.send",
    },
    "google_drive": {
        "file": "https://www.googleapis.com/auth/drive.file",
        "read": "https://www.googleapis.com/auth/drive.readonly",
    },
}

GOOGLE_CLIENT_KEY = "google_oauth_client"
GOOGLE_TOKENS_KEY = "google_oauth_tokens"  # legacy single-account key (auto-migrated)
GOOGLE_ACCOUNTS_INDEX_KEY = "google_oauth_accounts_index"
GOOGLE_ACCOUNT_TOKEN_PREFIX = "google_oauth_tokens:"

# Ephemeral PKCE state sessions (in-memory, short-lived)
_PENDING_PKCE_FLOWS: Dict[str, Dict[str, Any]] = {}


def _account_token_key(account_id: str) -> str:
    return f"{GOOGLE_ACCOUNT_TOKEN_PREFIX}{account_id}"


def _make_account_id(email: str) -> str:
    clean = (email or "").strip().lower()
    if clean:
        return hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]
    return secrets.token_hex(8)


def _migrate_legacy_google_account_if_needed() -> List[Dict[str, Any]]:
    """Migrate legacy single-account google_oauth_tokens into namespaced multi-account keyring storage."""
    index = get_json_secret(GOOGLE_ACCOUNTS_INDEX_KEY)
    if isinstance(index, list) and len(index) > 0:
        return index
    legacy = get_json_secret(GOOGLE_TOKENS_KEY)
    if isinstance(legacy, dict) and legacy.get("access_token"):
        email = str(legacy.get("account_email") or "default@google")
        acc_id = _make_account_id(email)
        store_json_secret(_account_token_key(acc_id), legacy)
        entry = {
            "account_id": acc_id,
            "email": email,
            "label": "Personal",
            "scopes": list(legacy.get("scopes") or []),
            "is_default": True,
        }
        store_json_secret(GOOGLE_ACCOUNTS_INDEX_KEY, [entry])
        return [entry]
    return []


def list_google_accounts() -> List[Dict[str, Any]]:
    """List all connected Google accounts (metadata only, never returning tokens)."""
    accounts = _migrate_legacy_google_account_if_needed()
    return [
        {
            "account_id": str(a.get("account_id") or ""),
            "email": str(a.get("email") or ""),
            "label": str(a.get("label") or "Personal"),
            "scopes": list(a.get("scopes") or []),
            "is_default": bool(a.get("is_default", False)),
        }
        for a in accounts
        if isinstance(a, dict) and a.get("account_id")
    ]


def save_google_account_tokens(
    email: str,
    access_token: str,
    refresh_token: Optional[str],
    expires_at: float,
    scopes: List[str],
    label: str = "Personal",
    account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Store tokens for a specific Google account under its isolated namespaced keyring key."""
    accounts = list_google_accounts()
    acc_id = account_id or _make_account_id(email)
    bundle = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "scopes": list(scopes),
        "account_email": email,
        "account_id": acc_id,
        "label": label or "Personal",
    }
    store_json_secret(_account_token_key(acc_id), bundle)

    updated = False
    for a in accounts:
        if a["account_id"] == acc_id or (email and a["email"].lower() == email.lower()):
            a["account_id"] = acc_id
            a["email"] = email or a["email"]
            if label:
                a["label"] = label
            a["scopes"] = list(scopes)
            updated = True
            break
    if not updated:
        accounts.append(
            {
                "account_id": acc_id,
                "email": email,
                "label": label or "Personal",
                "scopes": list(scopes),
                "is_default": len(accounts) == 0,
            }
        )
    store_json_secret(GOOGLE_ACCOUNTS_INDEX_KEY, accounts)
    if len(accounts) == 1:
        store_json_secret(GOOGLE_TOKENS_KEY, bundle)
    return {
        "account_id": acc_id,
        "email": email,
        "label": label or "Personal",
        "scopes": list(scopes),
    }


def update_google_account_label(account_id: str, label: str) -> Optional[Dict[str, Any]]:
    accounts = list_google_accounts()
    for a in accounts:
        if a["account_id"] == account_id:
            a["label"] = (label or "Personal").strip()[:48]
            store_json_secret(GOOGLE_ACCOUNTS_INDEX_KEY, accounts)
            return a
    return None


def resolve_google_account(
    account: Optional[str] = None,
    *,
    require_explicit: bool = False,
) -> Dict[str, Any]:
    """Resolve an account by account_id, email, or label (case-insensitive).

    For writes (`require_explicit=True`), if >1 Google account is connected and no `account`
    is specified, raises ValueError listing the available accounts so the model/user specifies which one.
    """
    accounts = list_google_accounts()
    if not accounts:
        raise PermissionError("Google account is not authenticated. Connect your Google account in Integrations.")

    hint = (account or "").strip().lower()
    if hint:
        for a in accounts:
            if (
                a["account_id"].lower() == hint
                or a["email"].lower() == hint
                or a["label"].lower() == hint
            ):
                return a
        avail = ", ".join(f"{a['label']} ({a['email']})" for a in accounts)
        raise ValueError(f"Google account '{account}' not found. Connected accounts: {avail}")

    if require_explicit and len(accounts) > 1:
        avail = ", ".join(f"{a['label']} ({a['email']})" for a in accounts)
        raise ValueError(
            f"Multiple Google accounts are connected ({avail}). "
            "Specify the `account` parameter (label or email) before performing a write action."
        )

    for a in accounts:
        if a.get("is_default"):
            return a
    return accounts[0]


def save_google_client_config(client_id: str, client_secret: Optional[str] = None) -> None:
    existing = get_json_secret(GOOGLE_CLIENT_KEY) or {}
    payload = {
        "client_id": client_id.strip(),
        "client_secret": (client_secret.strip() if client_secret is not None else existing.get("client_secret", "")),
    }
    store_json_secret(GOOGLE_CLIENT_KEY, payload)


def get_google_client_config() -> Optional[Dict[str, str]]:
    cfg = get_json_secret(GOOGLE_CLIENT_KEY)
    if not cfg or not cfg.get("client_id"):
        return None
    return cfg


def get_redirect_uri() -> str:
    return f"http://{settings.host}:{settings.port}/api/integrations/google/callback"


def build_pkce_authorization_url(
    requested_services: List[str],
    include_write_scopes: bool = False,
    label: str = "Personal",
    account_id: Optional[str] = None,
) -> Dict[str, str]:
    """Generate a standards-compliant Google OAuth 2.0 PKCE URL with incremental scopes."""
    client_cfg = get_google_client_config()
    if not client_cfg:
        raise ValueError(
            "Google OAuth Client ID is not configured. Enter your Desktop/Web OAuth Client ID in the Google Setup wizard first."
        )

    scopes: List[str] = [
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
    ]
    for svc in requested_services:
        svc_scopes = GOOGLE_SERVICE_SCOPES.get(svc)
        if not svc_scopes:
            continue
        if svc == "google_drive":
            scopes.append(svc_scopes["read"] if include_write_scopes else svc_scopes["file"])
            if include_write_scopes and svc_scopes["file"] not in scopes:
                scopes.append(svc_scopes["file"])
        elif svc == "gmail":
            scopes.append(svc_scopes["read"])
            if include_write_scopes:
                scopes.append(svc_scopes["compose"])
                scopes.append(svc_scopes["send"])
        elif svc == "google_calendar":
            scopes.append(svc_scopes["read"])
            if include_write_scopes:
                scopes.append(svc_scopes["write"])

    # Merge any previously granted scopes so incremental consent preserves prior access
    existing_tokens = get_json_secret(GOOGLE_TOKENS_KEY) or {}
    for prev_scope in existing_tokens.get("scopes", []):
        if prev_scope not in scopes:
            scopes.append(prev_scope)

    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)

    _PENDING_PKCE_FLOWS[state] = {
        "code_verifier": code_verifier,
        "requested_services": requested_services,
        "scopes": scopes,
        "label": (label or "Personal").strip()[:48],
        "account_id": account_id,
        "created_at": time.time(),
    }

    params = {
        "client_id": client_cfg["client_id"],
        "redirect_uri": get_redirect_uri(),
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
    }
    url = f"{GOOGLE_AUTH_URL}?{urlencode(params)}"
    return {
        "auth_url": url,
        "authorization_url": url,
        "state": state,
        "redirect_uri": get_redirect_uri(),
        "scopes": scopes,
    }


async def exchange_google_code(code: str, state: str) -> Dict[str, Any]:
    """Exchange OAuth authorization code + PKCE verifier for access/refresh tokens stored in OS Keyring."""
    flow = _PENDING_PKCE_FLOWS.pop(state, None)
    if not flow:
        raise ValueError("Invalid or expired OAuth state parameter. Restart the connection flow.")
    if time.time() - flow["created_at"] > 900:
        raise ValueError("OAuth authorization session expired (15 min limit). Please try connecting again.")

    client_cfg = get_google_client_config()
    if not client_cfg:
        raise ValueError("Google OAuth Client configuration is missing.")

    form_data = {
        "client_id": client_cfg["client_id"],
        "code": code,
        "code_verifier": flow["code_verifier"],
        "grant_type": "authorization_code",
        "redirect_uri": get_redirect_uri(),
    }
    if client_cfg.get("client_secret"):
        form_data["client_secret"] = client_cfg["client_secret"]

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(GOOGLE_TOKEN_URL, data=form_data)
        if resp.status_code != 200:
            raise ValueError(f"Google token exchange failed (HTTP {resp.status_code}): {redact_secrets(resp.text)}")
        token_data = resp.json()

    access_token = token_data.get("access_token")
    if not access_token:
        raise ValueError("Google token response did not include an access_token.")

    existing = get_json_secret(GOOGLE_TOKENS_KEY) or {}
    refresh_token = token_data.get("refresh_token") or existing.get("refresh_token")
    expires_in = int(token_data.get("expires_in", 3600))
    granted_scopes = (token_data.get("scope") or "").split() or flow["scopes"]

    # Fetch user account email safely
    account_email = existing.get("account_email", "")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            u_resp = await client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if u_resp.status_code == 200:
                account_email = u_resp.json().get("email", account_email)
    except Exception:
        pass

    acc_meta = save_google_account_tokens(
        email=account_email,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=time.time() + expires_in - 60,
        scopes=granted_scopes,
        label=str(flow.get("label") or "Personal"),
        account_id=flow.get("account_id"),
    )
    if len(list_google_accounts()) == 1:
        store_json_secret(
            GOOGLE_TOKENS_KEY,
            {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": time.time() + expires_in - 60,
                "scopes": granted_scopes,
                "account_email": account_email,
            },
        )
    return {
        "account_id": acc_meta["account_id"],
        "account_email": account_email,
        "label": acc_meta["label"],
        "scopes": granted_scopes,
        "requested_services": flow["requested_services"],
    }


async def get_valid_google_access_token(
    required_scope_substring: Optional[str] = None,
    account: Optional[str] = None,
    require_explicit: bool = False,
) -> tuple[str, List[str], str]:
    """Return a fresh Google access token (auto-refreshing if needed), granted scopes, and account email."""
    acc = resolve_google_account(account=account, require_explicit=require_explicit)
    token_key = _account_token_key(acc["account_id"])
    bundle = get_json_secret(token_key)
    if not bundle or not bundle.get("access_token"):
        raise PermissionError(
            f"Google account '{acc['label']} ({acc['email']})' has no valid token. Reconnect in Integrations."
        )

    scopes: List[str] = bundle.get("scopes", [])
    account_email = bundle.get("account_email", acc["email"])

    if required_scope_substring and not any(required_scope_substring in s for s in scopes):
        raise PermissionError(
            f"Missing required Google permission scope ({required_scope_substring}) on {acc['label']} ({account_email})."
        )

    if len(list_google_accounts()) == 1:
        legacy_bundle = get_json_secret(GOOGLE_TOKENS_KEY)
        if isinstance(legacy_bundle, dict) and legacy_bundle.get("expires_at") is not None:
            bundle["expires_at"] = min(float(bundle.get("expires_at", 0)), float(legacy_bundle.get("expires_at", 0)))

    if time.time() < float(bundle.get("expires_at", 0)):
        return bundle["access_token"], scopes, account_email

    # Access token expired -> attempt refresh
    refresh_token = bundle.get("refresh_token")
    client_cfg = get_google_client_config()
    if not refresh_token or not client_cfg:
        raise PermissionError(
            f"Google OAuth access token expired for {account_email} and no refresh token is available. Reconnect Google."
        )

    form_data = {
        "client_id": client_cfg["client_id"],
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    if client_cfg.get("client_secret"):
        form_data["client_secret"] = client_cfg["client_secret"]

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(GOOGLE_TOKEN_URL, data=form_data)
        if resp.status_code != 200:
            raise PermissionError(
                f"Google token refresh failed for {account_email} (HTTP {resp.status_code}). Reconnect your Google account."
            )
        refreshed = resp.json()

    bundle["access_token"] = refreshed["access_token"]
    bundle["expires_at"] = time.time() + int(refreshed.get("expires_in", 3600)) - 60
    if refreshed.get("scope"):
        bundle["scopes"] = refreshed["scope"].split()
    store_json_secret(token_key, bundle)
    if len(list_google_accounts()) == 1:
        store_json_secret(GOOGLE_TOKENS_KEY, bundle)
    return bundle["access_token"], bundle["scopes"], account_email


async def revoke_and_disconnect_google(account_id: Optional[str] = None) -> Dict[str, Any]:
    """Revoke Google OAuth token upstream and delete stored credentials (single account or all)."""
    accounts = list_google_accounts()
    targets = [a for a in accounts if a["account_id"] == account_id] if account_id else accounts
    revoked_upstream = False
    for acc in targets:
        tkey = _account_token_key(acc["account_id"])
        bundle = get_json_secret(tkey) or {}
        token_to_revoke = bundle.get("refresh_token") or bundle.get("access_token")
        if token_to_revoke:
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    r = await client.post(GOOGLE_REVOKE_URL, params={"token": token_to_revoke})
                    if r.status_code == 200:
                        revoked_upstream = True
            except Exception as exc:
                logger.warning(f"Google token revocation warning: {redact_secrets(str(exc))}")
        delete_secret(tkey)

    remaining = [a for a in accounts if a["account_id"] not in {t["account_id"] for t in targets}]
    if remaining:
        if not any(a.get("is_default") for a in remaining):
            remaining[0]["is_default"] = True
        store_json_secret(GOOGLE_ACCOUNTS_INDEX_KEY, remaining)
    else:
        delete_secret(GOOGLE_ACCOUNTS_INDEX_KEY)
        delete_secret(GOOGLE_TOKENS_KEY)
    return {
        "disconnected": True,
        "revoked_upstream": revoked_upstream,
        "remaining_accounts": len(remaining),
    }
