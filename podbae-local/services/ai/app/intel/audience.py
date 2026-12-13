"""Creator-provided audience data: the main path to VERIFIED audience facts.

Two-step upload: (1) POST the CSV with no mapping -> we return columns, a suggested mapping and sample rows;
(2) POST again with the mapping -> we parse, validate (flagging implausible numbers; never silently rejecting or
silently accepting), store as data_tier=creator_provided with the file as evidence."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from .config import REPO_ROOT
from .models import AudienceUpload
from .trust.audit import audit
from .trust.provenance import add_evidence, get_source, record

KINDS = {"countries": "audience.top_countries", "cities": "audience.top_cities", "age_bands": "audience.age_bands",
         "totals": "audience.totals",
         # Phase 5 (hosting-platform exports): demographics, episode-level performance, downloads over time
         "gender": "audience.gender", "episodes": "audience.episode_performance", "timeseries": "audience.downloads_timeseries"}
PROVIDERS = {"apple_podcasts_connect": "Apple Podcasts Connect", "spotify_for_creators": "Spotify for Creators", "libsyn": "Libsyn",
             "buzzsprout": "Buzzsprout", "captivate": "Captivate", "acast": "Acast", "megaphone": "Megaphone", "simplecast": "Simplecast",
             "transistor": "Transistor", "podbean": "Podbean", "other": "Other / manual"}
# What each export usually looks like, so the importer can suggest a mapping and the UI can tell creators what to export.
TEMPLATES = {
    "timeseries": {"label": "Downloads over time (daily or weekly)", "columns": "date + downloads / plays / streams",
                   "gives": "downloads in the last 30 and 90 days, growth trend"},
    "episodes": {"label": "Episode performance", "columns": "episode title + downloads (+ completion / consumption %)",
                 "gives": "best-performing episodes and topics, average completion"},
    "countries": {"label": "Top countries", "columns": "country + downloads or %", "gives": "listener geography"},
    "cities": {"label": "Top cities", "columns": "city + downloads or %", "gives": "local venue / sponsor opportunities"},
    "age_bands": {"label": "Age", "columns": "age band (18-24, 65+) + %", "gives": "audience demographics"},
    "gender": {"label": "Gender", "columns": "gender + %", "gives": "audience demographics"},
    "totals": {"label": "Totals", "columns": "downloads, followers / subscribers, average consumption %", "gives": "audience size"},
}
PROVIDER_HINTS = {"apple_podcasts_connect": ("engaged listeners", "consumption", "apple"),
                  "spotify_for_creators": ("streams", "starts", "followers", "spotify"),
                  "libsyn": ("libsyn",), "buzzsprout": ("buzzsprout",), "captivate": ("captivate",), "acast": ("acast", "listens"),
                  "megaphone": ("megaphone", "impressions"), "simplecast": ("simplecast",)}
DATE_RX = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})|^\s*(\d{1,2})/(\d{1,2})/(\d{4})")
MAX_ROWS, MAX_BYTES = 5000, 2_000_000
AGE_BAND = re.compile(r"^\s*(?:under\s*\d{1,2}|<\s*\d{1,2}|\d{1,2}\s*[-–to]+\s*\d{1,2}|\d{1,2}\s*\+|\d{1,2}\s*(?:and|&)\s*(?:over|older|up))\s*$", re.I)


class UploadError(ValueError):
    pass


def read_csv(raw: bytes) -> tuple[list[str], list[dict[str, str]]]:
    if len(raw) > MAX_BYTES:
        raise UploadError(f"file too large (max {MAX_BYTES // 1_000_000} MB)")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rdr = csv.DictReader(io.StringIO(text), dialect=dialect)
    cols = [c.strip() for c in (rdr.fieldnames or []) if c and c.strip()]
    if len(cols) < 1:
        raise UploadError("could not find a header row; export the CSV with column names in the first row")
    rows = []
    for i, r in enumerate(rdr):
        if i >= MAX_ROWS:
            raise UploadError(f"too many rows (max {MAX_ROWS})")
        rows.append({(k or "").strip(): (v or "").strip() for k, v in r.items() if k})
    if not rows:
        raise UploadError("the file has a header but no data rows")
    return cols, rows


def suggest_mapping(cols: list[str]) -> dict[str, Any]:
    low = {c: c.lower() for c in cols}
    find = lambda *keys, skip=(): next((c for c, l in low.items() if c not in skip and any(k in l for k in keys)), None)  # noqa: E731

    def dim(kind: str, key: str) -> dict[str, Any]:
        label = find(key)
        return {"kind": kind, "label_col": label, "value_col": find("download", "listen", "plays", "streams", "count", skip=(label,)),
                "percent_col": find("percent", "%", "share", skip=(label,))}

    def with_provider(m: dict[str, Any]) -> dict[str, Any]:
        joined = " ".join(low.values())
        m["provider"] = next((p for p, keys in PROVIDER_HINTS.items() if any(k in joined for k in keys)), "other")
        return m

    if find("date", "day", "week", "month") and find("download", "listen", "plays", "streams", "starts"):
        d = find("date", "day", "week", "month")
        return with_provider({"kind": "timeseries", "label_col": d, "value_col": find("download", "listen", "plays", "streams", "starts", skip=(d,))})
    if find("episode", "title") and find("download", "listen", "plays", "streams", "starts"):
        e = find("episode", "title")
        return with_provider({"kind": "episodes", "label_col": e,
                              "value_col": find("download", "listen", "plays", "streams", "starts", skip=(e,)),
                              "completion_col": find("completion", "consumption", "avg listen", "average listen", skip=(e,))})
    if find("gender", "sex"):
        g = find("gender", "sex")
        return with_provider({"kind": "gender", "label_col": g, "value_col": find("download", "listen", "count", skip=(g,)),
                              "percent_col": find("percent", "%", "share", skip=(g,))})
    if find("country"):
        return dim("countries", "country")
    if find("city"):
        return dim("cities", "city")
    if find("age"):
        return dim("age_bands", "age")
    return {"kind": "totals", "columns": {c: c for c in cols if find("download", "listen", "follower", "subscriber", "plays") and any(k in low[c] for k in ("download", "listen", "follower", "subscriber", "plays"))}}


def _num(s: str) -> float | None:
    t = re.sub(r"[,%\s]", "", s or "")
    try:
        return float(t)
    except ValueError:
        return None


def parse_with_mapping(kind: str, mapping: dict, rows: list[dict[str, str]]) -> tuple[Any, list[dict]]:
    warns: list[dict] = []
    warn = lambda code, msg, **kw: warns.append({"code": code, "message": msg, **kw})  # noqa: E731
    if kind not in KINDS:
        raise UploadError(f"mapping.kind must be one of {sorted(KINDS)}")
    if kind == "totals":
        cols = mapping.get("columns") or {}
        if not cols:
            raise UploadError("totals mapping needs columns: {metric_name: csv_column}")
        out: dict[str, float] = {}
        for metric, col in cols.items():
            vals = [v for v in (_num(r.get(col, "")) for r in rows) if v is not None]
            if not vals:
                warn("no_numbers", f"column {col!r} has no numeric values", column=col)
                continue
            out[re.sub(r"\W+", "_", metric.lower()).strip("_")] = vals[-1] if len(vals) == 1 else sum(vals)
        for k, v in out.items():
            if v < 0:
                warn("negative", f"{k} is negative", metric=k)
            if v > 2_000_000_000:
                warn("implausible", f"{k}={v:,.0f} is implausibly large", metric=k)
            if v != int(v):
                warn("non_integer", f"{k} should be a whole number", metric=k)
        if not out:
            raise UploadError("no numeric totals could be read with that mapping")
        return out, warns
    if kind == "timeseries":
        return _parse_timeseries(mapping, rows, warn) + (warns,)
    lc, vc, pc = mapping.get("label_col"), mapping.get("value_col"), mapping.get("percent_col")
    if kind == "episodes":
        cc = mapping.get("completion_col")
        if not lc or not vc:
            raise UploadError("episodes mapping needs label_col (episode title) and value_col (downloads)")
        eps = []
        for i, r in enumerate(rows, start=2):
            t = r.get(lc, "").strip()
            v = _num(r.get(vc, ""))
            if not t or v is None:
                continue
            item: dict[str, Any] = {"label": t[:200], "count": v}
            if cc:
                c = _num(r.get(cc, ""))
                if c is not None and c <= 1.0 and "%" not in (r.get(cc) or ""):
                    c = c * 100                                  # 0.62 -> 62 %
                if c is not None and not 0 <= c <= 100:
                    warn("out_of_range", f"row {i}: completion {c} is outside 0-100", row=i)
                item["completion_pct"] = c
            eps.append(item)
        if not eps:
            raise UploadError("no usable episode rows with that mapping")
        eps.sort(key=lambda x: -x["count"])
        comp = [x["completion_pct"] for x in eps if x.get("completion_pct") is not None]
        avg = round(sum(x["count"] for x in eps) / len(eps), 1)
        return {"episodes": eps[:500], "n": len(eps), "avg_downloads": avg,
                "avg_completion_pct": round(sum(comp) / len(comp), 1) if comp else None,
                "top": [x["label"] for x in eps[:5]]}, warns
    if not lc or (not vc and not pc):
        raise UploadError("mapping needs label_col and at least one of value_col / percent_col")
    items = []
    for i, r in enumerate(rows, start=2):
        label = r.get(lc, "").strip()
        if not label:
            continue
        item: dict[str, Any] = {"label": label[:80]}
        if vc:
            v = _num(r.get(vc, ""))
            item["count"] = v
            if v is None:
                warn("not_numeric", f"row {i}: {r.get(vc)!r} is not a number", row=i)
            elif v < 0:
                warn("negative", f"row {i}: negative count for {label!r}", row=i)
        if pc:
            p = _num(r.get(pc, ""))
            item["percent"] = p
            if p is None:
                warn("not_numeric", f"row {i}: {r.get(pc)!r} is not a number", row=i)
            elif not 0 <= p <= 100:
                warn("out_of_range", f"row {i}: percent {p} for {label!r} is outside 0-100", row=i)
        if kind == "age_bands" and not AGE_BAND.match(label):
            warn("age_label", f"row {i}: {label!r} does not look like an age band (e.g. 18-24, 65+)", row=i)
        items.append(item)
    if not items:
        raise UploadError("no usable rows with that mapping")
    pcts = [x["percent"] for x in items if x.get("percent") is not None]
    if pcts and sum(pcts) > 105:
        warn("percent_sum", f"percentages add up to {sum(pcts):.1f} (> 100)")
    cnts = [x["count"] for x in items if x.get("count") is not None]
    if cnts and len(cnts) > 1 and max(cnts) > 0 and sum(cnts) > 0 and max(cnts) / sum(cnts) > 0.995 and len(cnts) > 3:
        warn("single_dominant", "one row accounts for >99.5% of the total; check the export")
    if pcts and max(pcts) == 100 and len(pcts) > 1:
        warn("single_dominant", "one row has 100% while others are listed")
    return items, warns


def _date(v: str):
    from datetime import date
    m = DATE_RX.match(v or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m.group(1) else date(int(m.group(6)), int(m.group(4)), int(m.group(5)))
    except ValueError:
        return None


def _parse_timeseries(mapping: dict, rows: list[dict[str, str]], warn) -> tuple:
    """Downloads over time -> last 30 / 90 days, the 90 days before, growth. Dates must be ISO (2026-11-30) or M/D/YYYY."""
    from datetime import timedelta
    lc, vc = mapping.get("label_col"), mapping.get("value_col")
    if not lc or not vc:
        raise UploadError("timeseries mapping needs label_col (date) and value_col (downloads)")
    pts = []
    for i, r in enumerate(rows, start=2):
        d, v = _date(r.get(lc, "")), _num(r.get(vc, ""))
        if d is None:
            warn("bad_date", f"row {i}: {r.get(lc)!r} is not a date (use 2026-11-30 or 11/30/2026)", row=i)
            continue
        if v is None:
            continue
        pts.append((d, v))
    if not pts:
        raise UploadError("no dated rows with numbers could be read")
    pts.sort()
    last = pts[-1][0]
    tot = lambda a, b: sum(v for d, v in pts if a < d <= b)  # noqa: E731
    d30, d90 = tot(last - timedelta(days=30), last), tot(last - timedelta(days=90), last)
    prev90 = tot(last - timedelta(days=180), last - timedelta(days=90))
    covered = (last - pts[0][0]).days
    summary = {"through": last.isoformat(), "from": pts[0][0].isoformat(), "days_covered": covered,
               "downloads_30d": d30, "downloads_90d": d90,
               "downloads_prev_90d": prev90 if covered >= 180 else None,
               "growth_90d_pct": round(100 * (d90 - prev90) / prev90, 1) if covered >= 180 and prev90 > 0 else None}
    if covered < 90:
        warn("short_period", f"only {covered} days covered: 90-day figures are partial")
    return {"points": [{"date": d.isoformat(), "count": v} for d, v in pts[-400:]], "summary": summary},


def store_upload(s: Session, show_id: str, user_id: str | None, filename: str, raw: bytes, mapping: dict) -> dict:
    cols, rows = read_csv(raw)
    kind = mapping.get("kind")
    parsed, warns = parse_with_mapping(kind, mapping, rows)
    sha = hashlib.sha256(raw).hexdigest()
    up_dir = REPO_ROOT / "data" / "intel_uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    path = up_dir / f"{sha}.csv"
    path.write_bytes(raw)
    up = AudienceUpload(show_id=show_id, user_id=user_id, filename=filename[:200], file_sha256=sha, mapping=mapping,
                        parsed={"kind": kind, "data": parsed, "rows": len(rows), "file": str(Path("data/intel_uploads") / path.name)},
                        warnings=warns)
    s.add(up)
    s.flush()
    src = get_source(s, "creator_upload", "creator", "Analytics exported by the show's creator; unverified by us but first-party")
    flagged = any(w["code"] in ("negative", "implausible", "out_of_range", "percent_sum", "not_numeric", "single_dominant") for w in warns)
    provider = mapping.get("provider") if mapping.get("provider") in PROVIDERS else "other"
    period = {k: mapping.get(k) for k in ("period_start", "period_end") if mapping.get(k)}
    prov = record(s, "show", show_id, KINDS[kind], {"data": parsed, "plausibility_flags": [w["code"] for w in warns],
                                                    "provider": PROVIDERS[provider], **({"reporting_period": period} if period else {})},
                  source=src,
                  tier="creator_provided", method="parsed", confidence=0.4 if flagged else 0.85,
                  source_ref=f"audience_upload:{up.id}:{filename}:{sha[:12]}")
    add_evidence(s, "show", show_id, KINDS[kind], f"Creator upload '{filename}' ({len(rows)} rows, sha256 {sha[:12]})",
                 {"url": f"audience_upload:{up.id}", "file_sha256": sha}, src)
    audit(s, f"user:{user_id or 'unknown'}", "audience_upload", "show", show_id, {"kind": kind, "rows": len(rows), "warnings": len(warns)})
    return {"upload_id": up.id, "kind": kind, "field": KINDS[kind], "rows_read": len(rows), "stored": True, "data_tier": "creator_provided",
            "flagged_implausible": flagged, "warnings": warns, "provenance_id": prov.id, "provider": PROVIDERS[provider],
            "preview": parsed if isinstance(parsed, dict) else parsed[:10]}


def save_creator_profile(s: Session, show_id: str, user_id: str | None, goals: list[str] | None, openness: str | None,
                         blocked: list[str] | None, blocked_flags: list[str] | None = None, extra: dict | None = None) -> list[str]:
    src = get_source(s, "creator_declared", "creator", "Self-declared by the creator in PodBae")
    written = []
    for f, v in (("creator.goals", goals), ("creator.collaboration_openness", openness), ("creator.blocked_categories", blocked),
                 ("creator.blocked_brand_safety_flags", blocked_flags), *((extra or {}).items())):
        if v is not None:
            record(s, "show", show_id, f, v, source=src, tier="creator_provided", method="manual", confidence=1.0,
                   source_ref=f"user:{user_id or 'unknown'}")
            written.append(f)
    audit(s, f"user:{user_id or 'unknown'}", "creator_profile", "show", show_id, {"fields": written})
    return written
