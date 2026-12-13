"""Phase 5 (founder feedback): human approval + Match Drops + outcomes, versioned Vibe Logic weight profiles,
new why-now triggers, advertiser types, creator corrections, hosting-analytics import."""
from __future__ import annotations

import os
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.intel.db import session_scope
from app.opportunities import approvals, engine
from app.opportunities.config import get_config, reload as reload_config
from app.opportunities.models import OpportunityReview
from tests.opp_helpers import AS_OF
from tests.test_opportunities import client, run, world  # noqa: F401  (fixtures + helper)

T = AS_OF + timedelta(hours=1)


def _persist(s, cfg=None):
    cfg = cfg or get_config()
    return engine.persist(s, run(s, cfg=cfg), cfg, engine.fingerprint(s, "shw_m", cfg), 1)


@pytest.fixture()
def clock(monkeypatch):
    monkeypatch.setattr(engine, "now", lambda: T)
    monkeypatch.setattr(approvals, "now", lambda: T)


@pytest.fixture()
def require_approval(monkeypatch):
    monkeypatch.setenv("INTEL_REQUIRE_APPROVAL", "true")


# ───────────────────────── human approval + Match Drops ─────────────────────────
def test_every_qualified_card_gets_a_pending_review_that_survives_rescoring(world, clock):
    with session_scope() as s:
        _persist(s)
        rv = list(s.scalars(select(OpportunityReview).where(OpportunityReview.member_show_id == "shw_m")))
        assert {r.target_id for r in rv} == {"shw_a", "shw_b", "shw_c"} and all(r.status == "pending" for r in rv)
        approvals.decide(s, rv[0].id, "approve", "Fay")
    with session_scope() as s:
        _persist(s)                                                           # re-score: the human verdict stays
        r0 = s.scalars(select(OpportunityReview).where(OpportunityReview.member_show_id == "shw_m")).all()
        assert sorted(r.status for r in r0) == ["approved", "pending", "pending"] and len(r0) == 3


def test_approval_mode_creator_sees_only_approved_and_delivered_cards(world, clock, require_approval):
    with session_scope() as s:
        _persist(s)
        assert engine.list_for_member(s, "shw_m", auto_generate=False)["items"] == []          # nothing approved yet
        q = approvals.queue(s, "pending")
        assert q["approval_required"] and len(q["items"]) == 3
        card = q["items"][0]["card"]
        assert card["explanation"]["text"] and card["sources"] and card["confidence"]["level"]   # evidence for the reviewer
        ids = {i["target_id"]: i["review_id"] for i in q["items"]}
        approvals.decide(s, ids["shw_a"], "approve", "Fay", note="great vibe match")
        approvals.decide(s, ids["shw_b"], "reject", "Fay", reason="weak_fit", note="different audience")
        approvals.decide(s, ids["shw_c"], "approve", "Fay", deliver_at=T + timedelta(days=2))     # scheduled for a later drop
        lst = engine.list_for_member(s, "shw_m", auto_generate=False)
        assert [i["target"]["show_id"] for i in lst["items"]] == ["shw_a"]
        assert lst["items"][0]["review"]["approved_by_team"] and lst["approval"]["awaiting_review"] == 2
        approvals.schedule_drop(s, "shw_m", None, "Fay")                                       # release the drop now
        assert {i["target"]["show_id"] for i in engine.list_for_member(s, "shw_m", auto_generate=False)["items"]} == {"shw_a", "shw_c"}


def test_rejection_hides_a_card_even_without_approval_mode_and_needs_a_named_human(world, clock):
    with session_scope() as s:
        _persist(s)
        rid = approvals.queue(s)["items"][0]["review_id"]
        with pytest.raises(approvals.ApprovalError):
            approvals.decide(s, rid, "reject", "Fay")                                         # a reason is required
        with pytest.raises(approvals.ApprovalError):
            approvals.decide(s, rid, "approve", "claude")                                      # machines cannot approve
        tgt = approvals.decide(s, rid, "reject", "Fay", reason="brand_safety")["review_id"]
        assert tgt == rid
        shown = engine.list_for_member(s, "shw_m", auto_generate=False)["items"]
        assert len(shown) == 2


def test_manual_opportunity_and_outcome_funnel(world, clock, client):
    with session_scope() as s:
        _persist(s)
        approvals.add_manual(s, "shw_m", "partner", "manual:podcast-x", "Podcast X (found at a live event)",
                             "Host asked for a guest swap; same audience in Atlanta", "Fay")
        cur = engine.list_for_member(s, "shw_m", auto_generate=False)["curated"]
        assert cur and cur[0]["title"].startswith("Podcast X")
        oid = engine.list_for_member(s, "shw_m", auto_generate=False)["items"][0]["id"]
    for t in ("impression", "contact", "reply", "meeting", "partnership", "deal", "helpful"):
        body = {"opportunity_id": oid, "type": t, "user_id": "u1", **({"position": 1} if t == "impression" else {})}
        assert client.post("/v1/events", json={"events": [body]}).status_code == 200, t
    st = client.get("/v1/admin/review/stats").json()
    assert st["funnel"]["reply"] == 1 and st["outcomes"]["deal"] == 1 and st["manual"] == 1
    assert client.post("/v1/admin/review/drop", json={"member_show_id": "shw_m", "reviewer": "Fay"}).status_code == 200
    rid = client.get("/v1/admin/review/queue").json()["items"][0]["review_id"]
    r = client.post(f"/v1/admin/review/{rid}", json={"action": "defer", "reviewer": "Fay", "reason": "wrong_timing"})
    assert r.status_code == 200 and r.json()["review"]["status"] == "deferred" and r.json()["review"]["deliver_at"]


# ───────────────────────── versioned Vibe Logic weight profiles ─────────────────────────
def test_founder_v1_profile_is_versioned_and_uses_her_factors(world, monkeypatch):
    with session_scope() as s:
        a = run(s)
    assert get_config()["scoring_version"] == "fit-draft-v2"
    assert "genre_relevance" not in {f["name"] for f in a["qualified"][0]["factors"]}      # draft output unchanged
    monkeypatch.setenv("OPP_WEIGHTS_PROFILE", "founder-v1")
    reload_config()
    cfg = get_config()
    assert cfg["scoring_version"] == "founder-v1" and cfg["factors"]["vibe_compatibility"]["weight"] == 0.30
    with session_scope() as s:
        b = run(s, cfg=cfg)
    names = {f["name"]: f for f in b["scored"][0]["factors"]}
    assert {"genre_relevance", "tone_compatibility", "vibe_compatibility", "topic_alignment", "audience_size_parity"} <= set(names)
    assert "content_similarity" not in names                                                # weight 0 in her model
    assert names["audience_size_parity"]["status"] == "disabled"                            # no audience data -> not guessed
    used = [f for f in b["scored"][0]["factors"] if f["status"] == "used"]
    assert abs(sum(f["effective_weight"] for f in used) - 1.0) < 1e-6                       # renormalised over used factors
    assert all(r["explanation"]["faithfulness_problems"] == [] for r in b["qualified"])
    monkeypatch.delenv("OPP_WEIGHTS_PROFILE")
    reload_config()


def test_weight_profiles_listing(client):
    d = client.get("/v1/admin/engine/weights").json()
    assert d["partner"]["active"] == "fit-draft-v2" and "founder-v1" in d["partner"]["profiles"]
    assert abs(sum(d["partner"]["profiles"]["founder-v1"]["weights"].values()) - 1.0) < 1e-9
    assert abs(sum(d["sponsor"]["profiles"]["sponsor-founder-v1"]["weights"].values()) - 1.0) < 1e-9


def test_env_profile_unknown_falls_back_to_default(monkeypatch):
    from app.opportunities import profiles
    monkeypatch.setenv("OPP_WEIGHTS_PROFILE", "does-not-exist")
    assert profiles.active_name("partner") == "fit-draft-v2"
    assert os.environ["OPP_WEIGHTS_PROFILE"] == "does-not-exist"


# ───────────────────────── new why-now triggers ─────────────────────────
def test_new_season_trigger_with_episode_evidence_and_faithful_text(world):
    from tests.opp_helpers import add_episode
    with session_scope() as s:
        add_episode(s, "shw_a", "Season 3 Premiere: we are back!", 4)
        res = run(s)
    a = next(r for r in res["qualified"] if r["target_show_id"] == "shw_a")
    ns = next(t for t in a["why_now"] if t["code"] == "new_season")
    assert ns["evidence"][0]["title"].startswith("Season 3") and ns["detail"]["cue"]
    assert a["explanation"]["faithfulness_problems"] == []


def test_sponsor_back_after_break_and_previously_interested(db):
    from datetime import datetime as _dt
    from app.opportunities.models import OpportunityEvent
    from app.sponsors import opportunities as sp
    from tests.test_sponsors import _sponsor_world, ep, scan, _brand
    from tests.opp_helpers import AS_OF as A
    with session_scope() as s:
        _sponsor_world(s, acme_days=400)                        # old Acme ads ...
        ep(s, "shw_a", "comeback", 3, "This episode is brought to you by Acme. Go to acme.com/show and use code SHOW for 20% off.")
    scan()
    with session_scope() as s:
        bid = _brand(s).id
        s.add(OpportunityEvent(opportunity_id="x", member_show_id="shw_m", target_show_id=bid, type="save", ts=A - timedelta(days=200),
                               scoring_version="t"))
    with session_scope() as s:
        from app.opportunities.features import Corpus
        r = sp.compute(s, Corpus.load(s, A), sp.BrandIndex.load(s), "shw_m", sp.get_config(), {}, {})
        acme = next(x for x in r["scored"] if x["target_show_id"] == bid)
        codes = {t["code"] for t in acme["why_now"]}
        assert {"sponsor_back", "sponsor_reinterest"} <= codes
        assert next(t for t in acme["why_now"] if t["code"] == "sponsor_back")["detail"]["gap_days"] >= 120


# ───────────────────────── creator-level timely ideas ─────────────────────────
def test_cultural_calendar_matches_topics_and_member_signals_are_honest(world):
    from datetime import date
    from app.opportunities.signals import member_signals, upcoming_events
    ev = upcoming_events({"food_cooking"}, date(2026, 11, 12))
    assert ev and ev[0]["event_id"] == "thanksgiving" and ev[0]["matched_topics"] == ["Food & cooking"]
    assert upcoming_events({"space_astronomy"}, date(2026, 11, 12)) == []          # no matching topic -> no idea (never generic)
    with session_scope() as s:
        out = member_signals(s, "shw_m", AS_OF)
    assert "needs_data" in out and out["calendar_version"]
    assert all(i["code"] in ("anniversary", "episode_milestone", "cultural_event") for i in out["ideas"])


# ───────────────────────── emerging advertisers ─────────────────────────
def test_emerging_advertisers_exclude_people_webmail_and_historical(world):
    from app.sponsors.emerging import emerging_for_member, looks_like_person
    from app.sponsors.models import SponsorshipEvent
    from app.sponsors.opportunities import get_config as sp_cfg
    assert looks_like_person("jaycampbell.com") and looks_like_person("dr-moshe.com") and not looks_like_person("insighttimer.com")
    with session_scope() as s:
        k = 0
        for dom in ("insighttimer.com", "jaycampbell.com", "hotmail.com"):
            for sid in ("shw_a", "shw_b"):
                k += 1
                s.add(SponsorshipEvent(key=f"e{k}", show_id=sid, episode_id="ep_x", cls="organic_mention", rule="organic",
                                       snippet=f"we love {dom}", method="rules", detector_version="t", domain=dom))
        s.add(SponsorshipEvent(key="solo", show_id="shw_a", episode_id="ep_x", cls="organic_mention", rule="organic",
                               snippet="one link", method="rules", detector_version="t", domain="onlyonce.com"))
    with session_scope() as s:
        out = emerging_for_member(s, "shw_m", sp_cfg(), as_of=AS_OF)
    doms = [i["domain"] for i in out["items"]]
    assert doms == ["insighttimer.com"]
    it = out["items"][0]
    assert it["advertiser_type"] == "emerging" and it["readiness"]["label"] == "Discovery lead" and it["n_similar_shows"] == 2


# ───────────────────────── creator / admin corrections ─────────────────────────
def test_corrections_creator_beats_admin_beats_inferred_and_are_audited(world):
    from app.intel import corrections as corr
    from app.intel.models import AuditLog
    with session_scope() as s:
        corr.apply(s, "shw_m", "conversational_style", "panel", "admin", "Fay", "mislabelled: 4 hosts")
        assert corr._current(s, "shw_m", "conversational_style") == "panel"
        corr.apply(s, "shw_m", "conversational_style", "co_hosted_banter", "creator", "u1")
        assert corr._current(s, "shw_m", "conversational_style") == "co_hosted_banter"     # creator > admin > rules
        r = corr.apply(s, "shw_m", "topics", ["comedy", "film_tv"], "creator", "u1")
        assert r["data_tier"] == "creator_provided" and [t["id"] for t in r["value"]] == ["comedy", "film_tv"]
        assert corr.apply(s, "shw_m", "guest_friendly", True, "creator")["field"] == "guests_present"
        with pytest.raises(corr.CorrectionError):
            corr.apply(s, "shw_m", "topics", ["not_a_topic"], "creator")
        with pytest.raises(corr.CorrectionError):
            corr.apply(s, "shw_m", "conversational_style", "talk_radio", "creator")
        assert s.scalar(select(__import__("sqlalchemy").func.count()).select_from(AuditLog).where(
            AuditLog.action == "classification_corrected")) == 4
        assert len(corr.corrections_log(s)) == 4


# ───────────────────────── hosting-platform analytics import ─────────────────────────
def test_analytics_timeseries_episodes_gender_and_provider_suggestion():
    from app.intel import audience as aud
    rows = [{"Date": f"2026-{m:02d}-15", "Downloads": str(v)} for m, v in ((5, 100), (6, 110), (7, 120), (8, 200), (9, 220), (10, 260), (11, 300))]
    m = aud.suggest_mapping(["Date", "Downloads"])
    assert m["kind"] == "timeseries" and m["label_col"] == "Date"
    data, warns = aud.parse_with_mapping("timeseries", m, rows)
    sm = data["summary"]
    assert sm["through"] == "2026-11-15" and sm["downloads_30d"] == 300 and sm["downloads_90d"] == 780
    assert sm["downloads_prev_90d"] == 430 and sm["growth_90d_pct"] == round(100 * (780 - 430) / 430, 1)
    ep_rows = [{"Episode Title": "Ep 1", "Plays": "500", "Avg Consumption": "0.62"}, {"Episode Title": "Ep 2", "Plays": "900", "Avg Consumption": "71%"}]
    m2 = aud.suggest_mapping(["Episode Title", "Plays", "Avg Consumption"])
    assert m2["kind"] == "episodes" and m2["completion_col"] == "Avg Consumption"
    d2, _ = aud.parse_with_mapping("episodes", m2, ep_rows)
    assert d2["top"][0] == "Ep 2" and d2["avg_completion_pct"] == 66.5
    m3 = aud.suggest_mapping(["Gender", "Percent"])
    assert m3["kind"] == "gender"
    d3, _ = aud.parse_with_mapping("gender", m3, [{"Gender": "Female", "Percent": "58"}, {"Gender": "Male", "Percent": "40"}])
    assert [x["label"] for x in d3] == ["Female", "Male"]
    assert aud.suggest_mapping(["Date", "Streams", "Spotify Followers"])["provider"] == "spotify_for_creators"
