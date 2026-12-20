"""Model and token counts from a JSON body or an SSE stream: OpenAI chat and responses, Anthropic, Gemini. Unknown shapes give None."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass
class Usage:
    model: str | None = None
    in_tokens: int | None = None
    out_tokens: int | None = None
    cached_tokens: int | None = None
    cached_included: bool = True


def _num(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _from_obj(o: dict[str, Any], u: Usage) -> None:
    u.model = u.model or o.get("model") or o.get("modelVersion")
    msg = o.get("message") if isinstance(o.get("message"), dict) else None
    resp = o.get("response") if isinstance(o.get("response"), dict) else None
    if msg:
        u.model = u.model or msg.get("model")
    if resp:
        u.model = u.model or resp.get("model")
    usage = o.get("usage") or (msg or {}).get("usage") or (resp or {}).get("usage")
    if isinstance(usage, dict):
        if "prompt_tokens" in usage:
            u.in_tokens, u.out_tokens = _num(usage.get("prompt_tokens")), _num(usage.get("completion_tokens"))
            u.cached_tokens = _num((usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
        elif "input_tokens" in usage or "output_tokens" in usage:
            if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
                u.cached_included = False
                u.cached_tokens = _num(usage.get("cache_read_input_tokens"))
            elif isinstance(usage.get("input_tokens_details"), dict):
                u.cached_tokens = _num(usage["input_tokens_details"].get("cached_tokens"))
            if _num(usage.get("input_tokens")) is not None:
                u.in_tokens = _num(usage.get("input_tokens"))
            if _num(usage.get("output_tokens")) is not None:
                u.out_tokens = _num(usage.get("output_tokens"))
    meta = o.get("usageMetadata")
    if isinstance(meta, dict):
        u.in_tokens, u.out_tokens, u.cached_tokens = (
            _num(meta.get("promptTokenCount")),
            _num(meta.get("candidatesTokenCount")),
            _num(meta.get("cachedContentTokenCount")),
        )


def parse(path: str, req_body: str, res_text: str) -> Usage:
    u = Usage()
    try:
        req = json.loads(req_body)
        if isinstance(req, dict) and isinstance(req.get("model"), str):
            u.model = req["model"]
    except (json.JSONDecodeError, TypeError):
        pass
    if (m := re.search(r"/models/([^/:?]+)", path)) and not u.model:
        u.model = m.group(1)
    try:
        body = json.loads(res_text)
        if isinstance(body, dict):
            _from_obj(body, u)
            return u
    except (json.JSONDecodeError, TypeError):
        pass
    for line in res_text.splitlines():
        if line.startswith("data:") and "[DONE]" not in line:
            try:
                ev = json.loads(line[5:])
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                _from_obj(ev, u)
    return u
