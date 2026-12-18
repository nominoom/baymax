"""Outbound Polling-Only Social Notifiers (RSS/Atom, YouTube RSS, Reddit RSS, Bluesky/Mastodon)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Dict, List, Set


def parse_rss_or_atom_xml(xml_text: str) -> List[Dict[str, str]]:
    """Parse standard RSS 2.0 or Atom XML feeds into normalized {id, title, link} entries."""
    root = ET.fromstring(xml_text)
    entries: List[Dict[str, str]] = []

    # RSS 2.0 <item>
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or title).strip()
        if guid:
            entries.append({"id": guid, "title": title, "link": link})

    # Atom <entry> (YouTube channel RSS, Reddit RSS)
    if not entries:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//a:entry", ns):
            title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
            eid = (entry.findtext("a:id", default="", namespaces=ns) or title).strip()
            link_el = entry.find("a:link", ns)
            link = link_el.attrib.get("href", "") if link_el is not None else ""
            if eid:
                entries.append({"id": eid, "title": title, "link": link})
    return entries


class FeedDedupeTracker:
    """Tracks seen feed entry IDs per guild+feed so polling never posts duplicates."""

    def __init__(self) -> None:
        self._seen: Dict[str, Set[str]] = {}

    def filter_new(self, feed_key: str, entries: List[Dict[str, str]]) -> List[Dict[str, str]]:
        seen = self._seen.setdefault(feed_key, set())
        fresh = [e for e in entries if e["id"] not in seen]
        for e in fresh:
            seen.add(e["id"])
        return fresh
