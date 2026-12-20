"""Optional prices you supply. Nothing is fetched, and an unknown model has no cost (null), never a made-up one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .usage import Usage


def load(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict(data.get("models", {}))


def cost(u: Usage, prices: dict[str, Any]) -> float | None:
    p = prices.get(u.model or "")
    if not p or u.in_tokens is None or u.out_tokens is None:
        return None
    cached = u.cached_tokens or 0
    cached_price = p.get("cached_in_per_m", p["in_per_m"])
    fresh = max(0, u.in_tokens - cached) if u.cached_included else u.in_tokens
    return float(round((fresh * p["in_per_m"] + cached * cached_price + u.out_tokens * p["out_per_m"]) / 1e6, 8))
