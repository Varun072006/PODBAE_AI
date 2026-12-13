"""Phase 5 (cultural intelligence + human validation): creators and PodBae admins can correct a show's classification.

Who wins (provenance tiers, highest first): verified > creator_provided > estimated > inferred
  creator correction -> creator_provided (the creator knows their own show best)
  admin correction   -> estimated        (a human reviewer beats rules / AI, but not the creator's own statement)
The rule / AI value is never deleted: it stays alongside for comparison, and the correction is audited, so corrections are
also systematic human feedback on where the classifiers are wrong (e.g. culturally specific language, humour, dialect)."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .trust.audit import audit
from .trust.provenance import get_source, live_rows, pick_key, record
from .understanding.signals import STYLES, taxonomy

FIELDS = ("conversational_style", "topics", "guest_friendly")


class CorrectionError(ValueError):
    pass


def _current(s: Session, sid: str, field: str) -> Any:
    rows = sorted(live_rows(s, "show", sid, field), key=pick_key)
    return rows[0].value_json if rows else None


def apply(s: Session, show_id: str, field: str, value: Any, actor: str, who: str | None = None, note: str | None = None) -> dict:
    if field not in FIELDS:
        raise CorrectionError(f"field must be one of {FIELDS}")
    if actor not in ("creator", "admin"):
        raise CorrectionError("actor must be creator or admin")
    if actor == "creator":
        src, tier = get_source(s, "creator_declared", "creator", "Self-declared by the creator in PodBae"), "creator_provided"
    else:
        src, tier = get_source(s, "podbae_admin_review", "manual", "Corrected by a PodBae reviewer"), "estimated"
    if field == "conversational_style":
        if value not in STYLES:
            raise CorrectionError(f"style must be one of {STYLES}")
        target, stored = "conversational_style", value
    elif field == "topics":
        tax = taxonomy()
        ids = [v for v in (value or []) if isinstance(v, str)]
        bad = [v for v in ids if v not in tax]
        if bad or not 1 <= len(ids) <= 8:
            raise CorrectionError(f"topics: 1-8 ids from the taxonomy (unknown: {bad})")
        target = "topics"
        stored = [{"id": t, "name": tax[t]["label"], "group": tax[t].get("group"), "weight": 1.0, "basis": [actor]} for t in dict.fromkeys(ids)]
    else:
        if not isinstance(value, bool):
            raise CorrectionError("guest_friendly must be true or false")
        target, stored = "guests_present", {"value": value, "basis": f"{actor} correction"}
    before = _current(s, show_id, target)
    record(s, "show", show_id, target, stored, source=src, tier=tier, method="manual", confidence=1.0 if actor == "creator" else 0.9,
           source_ref=f"{actor} correction" + (f": {note[:200]}" if note else ""))
    audit(s, f"{actor}:{(who or 'unknown')[:48]}", "classification_corrected", "show", show_id,
          {"field": target, "before": before, "after": stored, "note": (note or "")[:200]})
    return {"field": target, "value": stored, "data_tier": tier, "previous_value": before}


def corrections_log(s: Session, limit: int = 100) -> list[dict]:
    """Recent corrections (for the admin dashboard and for evaluation: where were the classifiers wrong?)."""
    from sqlalchemy import select
    from .models import AuditLog
    rows = s.scalars(select(AuditLog).where(AuditLog.action == "classification_corrected").order_by(AuditLog.id.desc()).limit(limit))
    return [{"show_id": r.entity_id, "by": r.actor, "field": (r.detail or {}).get("field"), "before": (r.detail or {}).get("before"),
             "after": (r.detail or {}).get("after"), "note": (r.detail or {}).get("note"), "at": r.ts.isoformat() + "Z" if getattr(r, "ts", None) else None}
            for r in rows]
