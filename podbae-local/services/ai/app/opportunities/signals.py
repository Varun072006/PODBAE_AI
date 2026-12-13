"""Phase 5: proactive, creator-level "timely ideas" (Fay's opportunity triggers that are about the member's OWN show).
Rule-based, deterministic, every idea carries its evidence; when the data is not good enough there is no idea.

  anniversary         the show's first stored episode is N years old within the next lead_days, ONLY when we hold the
                      show's full episode history (otherwise the "first" episode we see is not the real first)
  episode_milestone   the show is about to publish episode 50 / 100 / 150 / 200 / 250 / 300 / 500 (full history only)
  cultural_event      an event in cultural_events.yaml starts within lead_days (or is running) and matches the show's topics

Not built yet (they need data we do not have): listener-city growth, episode out-performance, audience milestones
(need hosting analytics uploads over time), brand product launches (need a news feed)."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..intel.config import get_settings
from ..intel.models import Episode, Show, now
from ..intel.trust.provenance import live_rows, pick_key
from ..intel.understanding.signals import taxonomy

EVENTS_PATH = Path(__file__).with_name("cultural_events.yaml")
MILESTONES = (50, 100, 150, 200, 250, 300, 400, 500)


@lru_cache(maxsize=1)
def calendar() -> dict:
    d = yaml.safe_load(EVENTS_PATH.read_text(encoding="utf-8"))
    tax = taxonomy()
    for e in d["events"]:
        bad = [t for t in e["topics"] if t not in tax]
        if bad:
            raise ValueError(f"cultural_events.yaml {e['id']}: unknown topics {bad}")
    return d


def _field(s: Session, sid: str, f: str):
    rows = sorted(live_rows(s, "show", sid, f), key=pick_key)
    return rows[0].value_json if rows else None


def show_topics(s: Session, sid: str) -> set[str]:
    out = {t["id"] for t in (_field(s, sid, "topics") or []) if isinstance(t, dict) and t.get("id")}
    out |= {t for t in (_field(s, sid, "declared_topics") or []) if isinstance(t, str)}
    return out


def _occurrence(mmdd: str, year: int) -> date:
    m, d = (int(x) for x in mmdd.split("-"))
    if m == 2 and d == 29:
        d = 28
    return date(year, m, d)


def upcoming_events(topics: set[str], today: date, lead_days: int | None = None) -> list[dict]:
    cal = calendar()
    lead = int(lead_days if lead_days is not None else cal.get("lead_days", 45))
    names = {k: v["label"] for k, v in taxonomy().items()}
    out = []
    for e in cal["events"]:
        for y in (today.year, today.year + 1):
            start, end = _occurrence(e["start"], y), _occurrence(e["end"], y)
            if end < start:
                end = _occurrence(e["end"], y + 1)
            if end < today or (start - today).days > lead:
                continue
            match = [t for t in e["topics"] if t in topics]
            if match:
                out.append({"code": "cultural_event", "event_id": e["id"], "title": e["name"], "region": e.get("region"),
                            "starts": start.isoformat(), "ends": end.isoformat(), "running": start <= today <= end,
                            "days_until": max(0, (start - today).days), "matched_topics": [names.get(t, t) for t in match],
                            "suggestion": "Plan an episode, a cross-promo or a timely sponsor pitch around it.",
                            "evidence": {"source": f"cultural calendar {cal['version']}", "topics_from": "your show profile"}})
            break
    return sorted(out, key=lambda x: (not x["running"], x["days_until"], x["title"]))


def member_signals(s: Session, member: str, as_of: datetime | None = None) -> dict:
    at = as_of or now()
    today = at.date()
    sh = s.get(Show, member)
    if sh is None:
        raise ValueError("show not found")
    cfg = get_settings()
    lead = int(calendar().get("lead_days", 45))
    n_stored = s.scalar(select(func.count()).select_from(Episode).where(Episode.show_id == member, Episode.removed.is_(False))) or 0
    first = s.scalar(select(Episode).where(Episode.show_id == member, Episode.removed.is_(False), Episode.published_at.is_not(None))
                     .order_by(Episode.published_at, Episode.id).limit(1))
    declared_count = _field(s, member, "episode_count")
    full_history = 0 < n_stored < int(cfg.keep_episodes)
    total = n_stored if full_history else (int(declared_count) if isinstance(declared_count, (int, float)) and declared_count > 0 else None)
    ideas: list[dict] = []
    notes: list[str] = []
    if first is not None and full_history:
        fd = first.published_at.date()
        for yrs in range(1, 51):
            try:
                ann = fd.replace(year=fd.year + yrs)
            except ValueError:                                   # 29 Feb
                ann = date(fd.year + yrs, 2, 28)
            if ann >= today:
                break
        if 0 <= (ann - today).days <= lead:
            ideas.append({"code": "anniversary", "title": f"Your show's {yrs}-year anniversary",
                          "date": ann.isoformat(), "days_until": (ann - today).days,
                          "suggestion": "A branded anniversary episode is a natural moment for a sponsor or a cross-promo.",
                          "evidence": {"first_episode": first.title[:200], "first_episode_date": fd.isoformat(), "source": "RSS"}})
    elif first is not None:
        notes.append("Anniversary not computed: we hold only the latest episodes of this show, so its true first episode is unknown.")
    if total:
        nxt = next((m for m in MILESTONES if m > total), None)
        if nxt and nxt - total <= 3:
            ideas.append({"code": "episode_milestone", "title": f"Episode {nxt} is coming up",
                          "episodes_to_go": nxt - total, "suggestion": "Milestone episodes attract guests and sponsors: plan it now.",
                          "evidence": {"episodes_so_far": total, "source": "RSS" if full_history else "directory episode count"}})
    topics = show_topics(s, member)
    ideas += upcoming_events(topics, today, lead)
    if not topics:
        notes.append("No topics on the profile yet, so the cultural calendar cannot be matched.")
    not_yet = ["Listener city growth -> local venues and businesses (needs hosting analytics uploads over time)",
               "Episode topic out-performing the average (needs episode performance data)",
               "Audience milestone -> revisit sponsorship rates (needs download data)",
               "Brand launches an aligned product (needs a news / product feed)"]
    return {"member_show_id": member, "as_of": today.isoformat(), "ideas": ideas, "notes": notes,
            "needs_data": not_yet, "calendar_version": calendar()["version"]}
