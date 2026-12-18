"""OS Credential Store (Windows Credential Manager) & Secret Redaction for Baymax."""
import json
import re
from typing import Any, Dict, Optional

import keyring

from backend.core.config import logger

KEYRING_SERVICE = "BaymaxPersonalAssistant"

SECRET_REDACT_PATTERN = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]+|sk-ant-[A-Za-z0-9._-]+|sk-(?:proj-)?[A-Za-z0-9._-]{16,}|ya29\.[A-Za-z0-9._-]+|1//[A-Za-z0-9._-]+|GOCSPX-[A-Za-z0-9._-]+)",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """Strip any accidental bearer tokens or OAuth secrets before logging or surfacing diagnostics."""
    if not text:
        return text
    return SECRET_REDACT_PATTERN.sub("[REDACTED_CREDENTIAL]", text)


def store_secret(key: str, secret_value: str) -> bool:
    """Save a secret into Windows Credential Manager via keyring."""
    try:
        keyring.set_password(KEYRING_SERVICE, key, secret_value)
        return True
    except Exception as exc:
        logger.error(f"Failed to store secret '{key}' in OS credential store: {exc}")
        return False


def get_secret(key: str) -> Optional[str]:
    """Retrieve a secret from Windows Credential Manager."""
    try:
        return keyring.get_password(KEYRING_SERVICE, key)
    except Exception as exc:
        logger.error(f"Failed to retrieve secret '{key}' from OS credential store: {exc}")
        return None


def delete_secret(key: str) -> bool:
    try:
        keyring.delete_password(KEYRING_SERVICE, key)
        return True
    except Exception:
        return False


def store_json_secret(key: str, payload: Dict[str, Any]) -> bool:
    return store_secret(key, json.dumps(payload))


def get_json_secret(key: str) -> Optional[Dict[str, Any]]:
    raw = get_secret(key)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None
