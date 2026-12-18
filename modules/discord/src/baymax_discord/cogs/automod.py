"""Auto-Moderation Engine: invites, phishing/lookalike domains, spam, caps/zalgo, mass mentions,
dry-run mode, hit metrics, and 'mark false positive' allowlist."""
from __future__ import annotations

import collections
import re
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

INVITE_RE = re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord\.com/invite|discordapp\.com/invite)/([A-Za-z0-9-]+)", re.IGNORECASE)
URL_RE = re.compile(r"https?://([^\s/<>\"']+)", re.IGNORECASE)
ZALGO_RE = re.compile(r"[\u0300-\u036f\u0489]{4,}")
FREE_NITRO_RE = re.compile(r"\b(?:free\s+nitro|steam\s+gift|airdrop\s+nitro|claim\s+nitro)\b", re.IGNORECASE)

LOOKALIKE_DOMAINS = (
    "dlscord",
    "discorcl",
    "disc0rd",
    "discrod",
    "dicsord",
    "steamcornmunity",
    "steancommunity",
)


@dataclass
class AutoModHit:
    rule: str
    reason: str
    action: str  # delete | warn | timeout | kick | ban | log_only
    dry_run: bool = False
    matched_value: str = ""


@dataclass
class AutoModGuildConfig:
    enabled: bool = True
    dry_run: bool = False
    block_invites: bool = True
    invite_allowlist: Set[str] = field(default_factory=set)
    block_phishing: bool = True
    domain_blocklist: Set[str] = field(default_factory=set)
    domain_allowlist: Set[str] = field(default_factory=set)
    false_positive_allowlist: Set[str] = field(default_factory=set)
    max_mentions: int = 5
    max_caps_ratio: float = 0.75
    min_caps_length: int = 12
    spam_max_messages: int = 5
    spam_window_seconds: float = 6.0
    exempt_role_ids: Set[str] = field(default_factory=set)
    exempt_channel_ids: Set[str] = field(default_factory=set)


class AutoModEngine:
    """Stateless + bounded-window AutoMod rule evaluator with hit metrics and false-positive learning."""

    REQUIRED_INTENTS: tuple[str, ...] = ("message_content",)

    def __init__(self) -> None:
        self._configs: Dict[str, AutoModGuildConfig] = {}
        self._recent_msgs: Dict[Tuple[str, str], Deque[Tuple[float, str]]] = {}
        self.hit_metrics: Dict[str, int] = collections.defaultdict(int)

    def get_config(self, guild_id: str) -> AutoModGuildConfig:
        if guild_id not in self._configs:
            self._configs[guild_id] = AutoModGuildConfig()
        return self._configs[guild_id]

    def mark_false_positive(self, guild_id: str, value: str) -> None:
        cfg = self.get_config(guild_id)
        clean = value.strip().lower()
        if clean:
            cfg.false_positive_allowlist.add(clean)
            cfg.domain_allowlist.add(clean)

    def evaluate_message(
        self,
        *,
        guild_id: str,
        user_id: str,
        channel_id: str,
        content: str,
        mention_count: int = 0,
        role_ids: Optional[Set[str]] = None,
        now_monotonic: float = 0.0,
    ) -> Optional[AutoModHit]:
        cfg = self.get_config(guild_id)
        if not cfg.enabled:
            return None
        if channel_id in cfg.exempt_channel_ids:
            return None
        if role_ids and (role_ids & cfg.exempt_role_ids):
            return None

        text = content or ""
        low = text.lower()

        # Check false-positive allowlist first
        for allowed in cfg.false_positive_allowlist:
            if allowed and allowed in low:
                return None

        # 1. Discord Invite detector
        if cfg.block_invites:
            m_inv = INVITE_RE.search(text)
            if m_inv:
                code = m_inv.group(1).lower()
                if code not in {x.lower() for x in cfg.invite_allowlist}:
                    return self._record("invite_filter", f"Blocked Discord invite ({code})", "delete", cfg.dry_run, code)

        # 2. Phishing / scam / lookalike domain detector
        if cfg.block_phishing:
            urls = URL_RE.findall(text)
            for raw_u in urls:
                host = urlparse("http://" + raw_u).hostname or ""
                host = host.lower()
                if host in cfg.domain_allowlist:
                    continue
                if host in cfg.domain_blocklist or any(bad in host for bad in LOOKALIKE_DOMAINS):
                    return self._record("phishing_filter", f"Suspicious phishing domain: {host}", "timeout", cfg.dry_run, host)
            if urls and FREE_NITRO_RE.search(text):
                return self._record("phishing_filter", "Free Nitro / scam link pattern", "timeout", cfg.dry_run, urls[0])

        # 3. Mass mentions
        if mention_count >= cfg.max_mentions:
            return self._record("mass_mention", f"Mass mention ({mention_count} >= {cfg.max_mentions})", "timeout", cfg.dry_run)

        # 4. Zalgo text
        if ZALGO_RE.search(text):
            return self._record("zalgo_filter", "Excessive combining/zalgo characters", "delete", cfg.dry_run)

        # 5. Excessive CAPS
        letters = [c for c in text if c.isalpha()]
        if len(letters) >= cfg.min_caps_length:
            upper_ratio = sum(1 for c in letters if c.isupper()) / float(len(letters))
            if upper_ratio >= cfg.max_caps_ratio:
                return self._record("caps_filter", f"Excessive caps ({int(upper_ratio * 100)}%)", "delete", cfg.dry_run)

        # 6. Cross-channel rapid spam
        key = (guild_id, user_id)
        dq = self._recent_msgs.setdefault(key, collections.deque(maxlen=20))
        dq.append((now_monotonic, low[:120]))
        recent = [ts for ts, _ in dq if (now_monotonic - ts) <= cfg.spam_window_seconds]
        if len(recent) >= cfg.spam_max_messages:
            return self._record("rapid_spam", f"{len(recent)} messages within {cfg.spam_window_seconds}s", "timeout", cfg.dry_run)

        return None

    def _record(self, rule: str, reason: str, action: str, dry_run: bool, matched_value: str = "") -> AutoModHit:
        self.hit_metrics[rule] += 1
        return AutoModHit(
            rule=rule,
            reason=reason,
            action="log_only" if dry_run else action,
            dry_run=dry_run,
            matched_value=matched_value,
        )
