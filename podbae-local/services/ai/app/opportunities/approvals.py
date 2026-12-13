"""Human approval of recommendations ("AI-powered, human-approved") + Match Drops + outcome tracking.

Every qualified opportunity (partner or sponsor) gets a review row keyed by (member, kind, target), so a decision survives
re-scoring: the engine may re-generate the card, the human verdict stays.

  pending   -> waiting for a PodBae reviewer
  approved  -> released to the creator in a Match Drop (deliver_at = now or a scheduled time)
  rejected  -> never shown to the creator (reason recorded: feedback for Vibe Logic)
  deferred  -> held back until deliver_at (e.g. "good match, wrong time")

INTEL_REQUIRE_APPROVAL=true  -> creators only see approved cards whose Match Drop time has passed (Fay's workflow).
INTEL_REQUIRE_APPROVAL=false -> creators see every qualified card as before; a REJECTED card is still hidden (admin override).
Admins can also add a manually sourced opportunity (curated by the team) with a note; it is delivered like any other."""
from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..intel.models import Show, now
from ..intel.trust.audit import audit
from .models import Opportunity, OpportunityEvent, OpportunityReview

STATUSES = ("pending", "approved", "rejected", "deferred")
REJECT_REASONS = ("weak_fit", "weak_evidence", "brand_safety", "not_accessible", "duplicate", "wrong_timing", "already_connected", "other")
OUTCOME_EVENTS = ("contact", "reply", "meeting", "partnership", "deal", "no_response", "declined")
FUNNEL = ("delivered", "impression", "open", "save", "contact", "reply", "meeting", "partnership", "deal")


class ApprovalError(ValueError):
    pass


def required() -> bool:
    return (os.environ.get("INTEL_REQUIRE_APPROVAL") or "false").strip().lower() == "true"


def kind_of(o: Opportunity) -> str:
    return "sponsor" if o.type == "sponsor" else "partner"


def ensure_pending(s: Session, member: str, kind: str, opps: list[Opportunity]) -> int:
    """Create a 'pending' review row for every newly qualified target (existing verdicts are kept)."""
    have = {r.target_id for r in s.scalars(select(OpportunityReview).where(OpportunityReview.member_show_id == member,
                                                                         OpportunityReview.kind == kind))}
    n = 0
    for o in opps:
        if o.target_show_id not in have:
            s.add(OpportunityReview(member_show_id=member, kind=kind, target_id=o.target_show_id, status="pending",
                                    opportunity_id=o.id))
            have.add(o.target_show_id)
            n += 1
    return n


def reviews_by_target(s: Session, member: str, kind: str) -> dict[str, OpportunityReview]:
    return {r.target_id: r for r in s.scalars(select(OpportunityReview).where(OpportunityReview.member_show_id == member,
                                                                            OpportunityReview.kind == kind))}


def visible_to_creator(r: OpportunityReview | None, at: datetime) -> bool:
    if r is not None and r.status == "rejected":
        return False                                   # an admin rejection always wins
    if not required():
        return not (r is not None and r.status == "deferred" and r.deliver_at and r.deliver_at > at)
    return r is not None and r.status == "approved" and (r.deliver_at is None or r.deliver_at <= at)


def review_view(r: OpportunityReview | None) -> dict | None:
    if r is None:
        return None
    return {"status": r.status, "reason": r.reason, "note": r.note, "reviewer": r.reviewer,
            "decided_at": r.decided_at.isoformat() + "Z" if r.decided_at else None,
            "deliver_at": r.deliver_at.isoformat() + "Z" if r.deliver_at else None, "manual": bool(r.manual),
            "approved_by_team": r.status == "approved"}


def _latest_opp(s: Session, r: OpportunityReview) -> Opportunity | None:
    q = select(Opportunity).where(Opportunity.member_show_id == r.member_show_id, Opportunity.target_show_id == r.target_id)
    q = q.where(Opportunity.type == "sponsor") if r.kind == "sponsor" else q.where(Opportunity.type != "sponsor")
    return s.scalar(q.order_by((Opportunity.status == "active").desc(), Opportunity.created_at.desc()).limit(1))


def queue(s: Session, status: str = "pending", kind: str | None = None, member: str | None = None, limit: int = 50) -> dict:
    from .engine import view
    if status not in STATUSES and status != "all":
        raise ApprovalError(f"status must be one of {STATUSES} or all")
    q = select(OpportunityReview)
    if status != "all":
        q = q.where(OpportunityReview.status == status)
    if kind:
        q = q.where(OpportunityReview.kind == kind)
    if member:
        q = q.where(OpportunityReview.member_show_id == member)
    rows = list(s.scalars(q.order_by(OpportunityReview.created_at, OpportunityReview.id).limit(limit)))
    items = []
    for r in rows:
        o = _latest_opp(s, r)
        sh = s.get(Show, r.member_show_id)
        card = view(o) if o is not None else None
        if card is not None:          # the evidence an approver needs: sources of every factor, why-now, explanation
            card["sources"] = [{"factor": f["name"], "status": f["status"], "sources": f.get("sources") or [], "reason": f.get("reason")}
                               for f in card["breakdown"]["factors"]]
        items.append({"review_id": r.id, "member_show_id": r.member_show_id, "member_show": sh.title if sh else r.member_show_id,
                      "kind": r.kind, "target_id": r.target_id, "review": review_view(r), "card": card,
                      "manual_title": r.manual_title, "card_status": o.status if o else None})
    counts = dict(s.execute(select(OpportunityReview.status, func.count()).group_by(OpportunityReview.status)).all())
    return {"items": items, "counts": {k: counts.get(k, 0) for k in STATUSES}, "approval_required": required(),
            "reject_reasons": list(REJECT_REASONS)}


def decide(s: Session, review_id: int, action: str, reviewer: str, reason: str | None = None, note: str | None = None,
           deliver_at: datetime | None = None) -> dict:
    r = s.get(OpportunityReview, review_id)
    if r is None:
        raise ApprovalError("review item not found")
    if not (reviewer or "").strip() or reviewer.strip().lower() in ("claude", "claude-draft", "ai"):
        raise ApprovalError("a named human reviewer is required (machine approvals are not accepted)")
    if action not in ("approve", "reject", "defer"):
        raise ApprovalError("action must be approve, reject or defer")
    if action in ("reject", "defer") and reason not in REJECT_REASONS:
        raise ApprovalError(f"{action} needs a reason, one of {list(REJECT_REASONS)}")
    if action == "defer" and deliver_at is None:
        deliver_at = now() + timedelta(days=7)
    r.status = {"approve": "approved", "reject": "rejected", "defer": "deferred"}[action]
    r.reason, r.note, r.reviewer, r.decided_at = reason, (note or None), reviewer.strip()[:80], now()
    r.deliver_at = deliver_at if action != "reject" else None
    audit(s, f"admin:{reviewer.strip()[:80]}", f"opportunity_{action}", r.kind, r.target_id,
          {"member": r.member_show_id, "reason": reason, "note": (note or "")[:200],
           "deliver_at": deliver_at.isoformat() if deliver_at else None})
    s.flush()
    return {"review_id": r.id, "review": review_view(r)}


def schedule_drop(s: Session, member: str, deliver_at: datetime | None, reviewer: str) -> dict:
    """A Match Drop: every approved-but-undelivered item for this member is released at deliver_at (default now)."""
    at = deliver_at or now()
    n = 0
    for r in s.scalars(select(OpportunityReview).where(OpportunityReview.member_show_id == member, OpportunityReview.status == "approved")):
        if r.deliver_at is None or r.deliver_at > now():
            r.deliver_at = at
            n += 1
    audit(s, f"admin:{reviewer[:80]}", "match_drop_scheduled", "show", member, {"items": n, "deliver_at": at.isoformat()})
    s.flush()
    return {"member_show_id": member, "items": n, "deliver_at": at.isoformat() + "Z"}


def add_manual(s: Session, member: str, kind: str, target_id: str, title: str, note: str, reviewer: str) -> dict:
    """A manually sourced opportunity (found by the PodBae team). Approved on creation; delivered with the next drop."""
    if kind not in ("partner", "sponsor"):
        raise ApprovalError("kind must be partner or sponsor")
    if s.get(Show, member) is None:
        raise ApprovalError("member show not found")
    if not (title or "").strip() or not (note or "").strip():
        raise ApprovalError("a title and a note (why this is a good opportunity) are required")
    r = s.scalar(select(OpportunityReview).where(OpportunityReview.member_show_id == member, OpportunityReview.kind == kind,
                                                 OpportunityReview.target_id == target_id))
    if r is None:
        r = OpportunityReview(member_show_id=member, kind=kind, target_id=target_id)
        s.add(r)
    r.status, r.manual, r.manual_title, r.note = "approved", True, title.strip()[:200], note.strip()[:500]
    r.reviewer, r.decided_at, r.deliver_at = reviewer.strip()[:80], now(), None
    audit(s, f"admin:{reviewer[:80]}", "opportunity_manual_add", kind, target_id, {"member": member, "title": title[:120]})
    s.flush()
    return {"review_id": r.id, "review": review_view(r)}


def manual_items(s: Session, member: str, kind: str, at: datetime) -> list[dict]:
    """Curated opportunities with no engine card (target the engine did not score). Shown as simple 'from the team' cards."""
    out = []
    for r in s.scalars(select(OpportunityReview).where(OpportunityReview.member_show_id == member, OpportunityReview.kind == kind,
                                                       OpportunityReview.manual.is_(True), OpportunityReview.status == "approved")):
        if r.deliver_at and r.deliver_at > at:
            continue
        out.append({"review_id": r.id, "target_id": r.target_id, "title": r.manual_title, "note": r.note,
                    "delivered_at": (r.deliver_at or r.decided_at).isoformat() + "Z" if (r.deliver_at or r.decided_at) else None})
    return out


def stats(s: Session) -> dict:
    """Review decisions + the creator outcome funnel (from opportunity events), for the admin dashboard."""
    rv = list(s.scalars(select(OpportunityReview)))
    by_status = Counter(r.status for r in rv)
    reasons = Counter(r.reason for r in rv if r.status in ("rejected", "deferred") and r.reason)
    decided = [r for r in rv if r.status in ("approved", "rejected")]
    ev = Counter(t for (t,) in s.execute(select(OpportunityEvent.type)))
    delivered = sum(1 for r in rv if r.status == "approved" and (r.deliver_at is None or r.deliver_at <= now()))
    funnel = {"delivered": delivered, **{k: ev.get(k, 0) for k in FUNNEL if k != "delivered"}}
    return {"reviews": {k: by_status.get(k, 0) for k in STATUSES}, "manual": sum(1 for r in rv if r.manual),
            "approval_rate": round(sum(1 for r in decided if r.status == "approved") / len(decided), 3) if decided else None,
            "rejection_reasons": dict(reasons), "funnel": funnel,
            "outcomes": {k: ev.get(k, 0) for k in OUTCOME_EVENTS}, "approval_required": required(),
            "note": "Outcomes are reported by creators on their cards (reply, meeting, partnership, deal, no response, declined)."}
