"""Versioned Vibe Logic weight profiles (weights.yaml). The active profile's name becomes the scoring_version, so every
stored score says which weights produced it. Partner and sponsor profiles are chosen independently by env var."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("weights.yaml")
ENV = {"partner": "OPP_WEIGHTS_PROFILE", "sponsor": "SPONSOR_WEIGHTS_PROFILE"}


@lru_cache(maxsize=1)
def _load() -> dict:
    d = yaml.safe_load(PATH.read_text(encoding="utf-8"))
    for kind in ("partner", "sponsor"):
        sec = d[kind]
        if sec["default"] not in sec["profiles"]:
            raise ValueError(f"weights.yaml: default {kind} profile {sec['default']!r} is not defined")
        for name, p in sec["profiles"].items():
            for f, w in p["weights"].items():
                if not 0 <= float(w) <= 1:
                    raise ValueError(f"weights.yaml {kind}/{name}: {f} weight must be in [0,1]")
    return d


def active_name(kind: str) -> str:
    sec = _load()[kind]
    want = (os.environ.get(ENV[kind]) or "").strip()
    return want if want in sec["profiles"] else sec["default"]


def active(kind: str) -> dict:
    name = active_name(kind)
    return {"name": name, **_load()[kind]["profiles"][name]}


def listing() -> dict:
    d = _load()
    return {kind: {"active": active_name(kind), "env": ENV[kind], "default": d[kind]["default"],
                   "profiles": {n: {"status": p.get("status"), "note": p.get("note"), "mapping": p.get("mapping"),
                                    "weights": p["weights"]} for n, p in d[kind]["profiles"].items()}}
            for kind in ("partner", "sponsor")}


def apply(cfg: dict, kind: str) -> dict:
    """Overlay the active profile's weights on an engine config; its name becomes the scoring_version."""
    p = active(kind)
    for f, w in p["weights"].items():
        cfg.setdefault("factors", {}).setdefault(f, {})["weight"] = float(w)
    cfg["scoring_version"] = p["name"]
    cfg["status"] = p.get("status", cfg.get("status"))
    cfg["weights_profile"] = p["name"]
    return cfg


def reload() -> None:
    _load.cache_clear()
