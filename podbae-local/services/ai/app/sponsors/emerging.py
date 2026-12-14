"""Phase 5: EMERGING advertisers (Fay's 3 advertiser types: historical / emerging / PodBae-registered).

An emerging advertiser is a real business that shows like yours (or you) talk about in show notes, through organic mentions
or affiliate links, but that we have NOT seen paying for a podcast ad. They are introductions to podcast advertising, so
they are always a "Discovery lead": no Fit score is claimed, only the evidence of where and how often they come up.

Deterministic. A business is identified by its registrable website domain (never by a name alone); platforms, hosting
services, link shorteners and marketplaces are excluded; a domain that already has sponsorship history is "historical"."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..intel.models import Episode, Show, now
from ..opportunities.features import Corpus, redact
from .domains import AFFILIATE_DOMAINS, TENANT_PLATFORMS, denylist, label
from .models import BrandDomain, SponsorshipEvent

CLASSES = ("organic_mention", "affiliate")
MIN_SHOWS = 2
# never advertisers: webmail (these come from e-mail addresses: privacy), podcast hosting / directories / industry tools and
# PodBae's own competitors (a creator would not pitch them as a sponsor)
EXCLUDE = {"gmail.com", "googlemail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "icloud.com", "me.com", "aol.com",
           "proton.me", "protonmail.com", "zoho.com", "gmx.com", "mail.com", "hotmail.co.uk", "yahoo.co.uk",
           "podmatch.com", "matchmaker.fm", "podcastguests.com", "rephonic.com", "podchaser.com", "listennotes.com", "podbean.com",
           "buzzsprout.com", "libsyn.com", "anchor.fm", "transistor.fm", "captivate.fm", "simplecast.com", "megaphone.fm",
           "acast.com", "spreaker.com", "riverside.fm", "zencastr.com", "squadcast.fm", "podpage.com", "linktr.ee"}
NON_COMMERCIAL_SUFFIXES = (".gov", ".edu", ".mil", ".gov.uk", ".ac.uk", ".gov.au", ".edu.au", ".int")


def looks_like_person(domain: str) -> bool:
    """'jaycampbell.com', 'dr-moshe.com', 'patrick-engasser.com': a known first name + a surname, or a doctor prefix."""
    from ..intel.understanding.signals import first_names
    lab = label(domain).lower()
    if lab.startswith(("dr-", "dr.", "drs-")) or lab.startswith("dr") and lab[2:3] in "-_":
        return True
    core = lab.replace("-", "").replace("_", "")
    names = first_names()
    for n in range(3, min(len(core) - 2, 10) + 1):
        if core[:n] in names and len(core) - n >= 3 and core[n:].isalpha():
            return True
    return False


def similar_shows(s: Session, member: str, cfg: dict, at: datetime) -> dict[str, float]:
    """'Shows like yours': the member's current qualified PARTNER matches (Fit / 100), a cheap indexed query. Only when
    no partner run exists yet do we fall back to the full corpus neighbour computation (slow: loads every show)."""
    from ..opportunities.models import Opportunity
    rows = s.execute(select(Opportunity.target_show_id, Opportunity.fit).where(
        Opportunity.member_show_id == member, Opportunity.status == "active", Opportunity.qualified.is_(True),
        Opportunity.type != "sponsor")).all()
    if rows:
        return {sid: round(min(1.0, fit / 100.0), 3) for sid, fit in rows}
    from .opportunities import neighbours
    corpus = Corpus.load(s, at)
    return dict(neighbours(corpus, member, cfg)) if member in corpus.shows else {}


def emerging_for_member(s: Session, member: str, cfg: dict, as_of: datetime | None = None, limit: int = 15) -> dict:
    at = as_of or now()
    if s.get(Show, member) is None:
        raise ValueError("show not found")
    nb = similar_shows(s, member, cfg, at)
    nb[member] = 1.0                                              # brands the creator already talks about count most
    shows = list(nb)
    deny = set(denylist()) | set(TENANT_PLATFORMS) | set(AFFILIATE_DOMAINS)
    historical = {d for (d,) in s.execute(select(BrandDomain.domain))}
    agg: dict[str, dict] = defaultdict(lambda: {"shows": {}, "mentions": 0, "names": defaultdict(int), "events": [], "last": None})
    q = (select(SponsorshipEvent).where(SponsorshipEvent.show_id.in_(shows), SponsorshipEvent.cls.in_(CLASSES),
                                        SponsorshipEvent.domain.is_not(None), SponsorshipEvent.verification_status != "reviewed_rejected")
         .order_by(SponsorshipEvent.episode_date.desc(), SponsorshipEvent.id.desc()))
    for e in s.scalars(q):
        d = (e.domain or "").lower()
        if not d or d in deny or d in EXCLUDE or d in historical or any(d.endswith("." + x) for x in deny):
            continue
        if d.endswith(NON_COMMERCIAL_SUFFIXES) or len(label(d)) <= 2:   # government / education links, junk short labels
            continue
        a = agg[d]
        a["shows"][e.show_id] = max(a["shows"].get(e.show_id, 0.0), nb.get(e.show_id, 0.0))
        a["mentions"] += 1
        if e.brand_name:
            a["names"][e.brand_name] += 1
        if e.episode_date and (a["last"] is None or e.episode_date > a["last"]):
            a["last"] = e.episode_date
        if len(a["events"]) < 3:
            a["events"].append(e)
    out = []
    for d, a in agg.items():
        own = member in a["shows"]
        if len(a["shows"]) < MIN_SHOWS:          # a business recurs across shows; a one-show link is often a guest's own site
            continue
        if looks_like_person(d):                 # privacy: never surface a person (e.g. a guest's personal site) as a "business"
            continue
        name = max(a["names"].items(), key=lambda kv: kv[1])[0] if a["names"] else label(d).title()
        titles = {sid: (s.get(Show, sid).title if s.get(Show, sid) else sid) for sid in a["shows"]}
        evidence = []
        for e in a["events"]:
            ep = s.get(Episode, e.episode_id)
            evidence.append({"show": titles.get(e.show_id, ""), "episode_title": redact(ep.title)[:160] if ep else "",
                             "date": e.episode_date.date().isoformat() if e.episode_date else None, "class": e.cls,
                             "snippet": redact(e.snippet)[:200]})
        out.append({"advertiser_type": "emerging", "name": name, "domain": d, "website": f"https://{d}",
                    "organisation": "nonprofit" if d.endswith(".org") or ".org." in d else "business",
                    "mentioned_on_your_show": own, "n_similar_shows": len([x for x in a["shows"] if x != member]),
                    "n_mentions": a["mentions"], "last_seen": a["last"].date().isoformat() if a["last"] else None,
                    "relevance": round(sum(a["shows"].values()), 3),
                    "readiness": {"level": "discovery_lead", "label": "Discovery lead",
                                  "reason": "Talked about on shows like yours; no podcast ad seen for it yet."},
                    "evidence": evidence})
    out.sort(key=lambda x: (-int(x["mentioned_on_your_show"]), -x["relevance"], -x["n_mentions"], x["domain"]))
    return {"member_show_id": member, "items": out[:limit], "total": len(out),
            "definition": "Businesses mentioned organically or through affiliate links on your show or similar shows, "
                          "with no podcast sponsorship seen. A first introduction to podcast advertising, not a proven sponsor."}
