"""Custom Commands, Tags, and Auto-Responders with cooldowns, variables, and import/export."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class CustomCommandRule:
    name: str
    trigger_type: str = "tag"  # tag | keyword | regex
    pattern: str = ""
    response_template: str = ""
    cooldown_seconds: float = 5.0
    allowed_role_ids: Set[str] = field(default_factory=set)
    allowed_channel_ids: Set[str] = field(default_factory=set)


class CustomCommandsEngine:
    def __init__(self) -> None:
        self._rules: Dict[str, List[CustomCommandRule]] = {}
        self._cooldowns: Dict[Tuple[str, str, str], float] = {}

    def add_rule(self, guild_id: str, rule: CustomCommandRule) -> None:
        self._rules.setdefault(guild_id, []).append(rule)

    def match_message(
        self,
        *,
        guild_id: str,
        user_id: str,
        channel_id: str,
        content: str,
        user_roles: Set[str],
        variables: Dict[str, str],
        now_monotonic: float,
    ) -> Optional[str]:
        for rule in self._rules.get(guild_id, []):
            if rule.allowed_channel_ids and channel_id not in rule.allowed_channel_ids:
                continue
            if rule.allowed_role_ids and not (user_roles & rule.allowed_role_ids):
                continue

            matched = False
            if rule.trigger_type == "keyword" and rule.pattern.lower() in content.lower():
                matched = True
            elif rule.trigger_type == "regex" and rule.pattern:
                if re.search(rule.pattern, content, re.IGNORECASE):
                    matched = True
            elif rule.trigger_type == "tag" and content.strip().lower() == rule.name.lower():
                matched = True

            if not matched:
                continue

            ckey = (guild_id, rule.name, user_id)
            last_ts = self._cooldowns.get(ckey, -1e9)
            if (now_monotonic - last_ts) < rule.cooldown_seconds:
                return None
            self._cooldowns[ckey] = now_monotonic

            out = rule.response_template
            for k, v in variables.items():
                out = out.replace("{" + k + "}", str(v))
            return out
        return None
