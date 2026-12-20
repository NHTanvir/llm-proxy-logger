"""What never reaches the disk: auth headers (never read at all), key-looking strings, emails, your own patterns, `key=` in URLs."""

from __future__ import annotations

import re

BUILTIN_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bxai-[A-Za-z0-9]{20,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
]
QUERY_KEY = re.compile(r"([?&](?:key|api_key|apikey|access_token)=)[^&\s]+", re.I)


class Redactor:
    def __init__(self, custom: list[str] | None = None) -> None:
        self.patterns = [*BUILTIN_PATTERNS, *[re.compile(p) for p in custom or []]]

    def text(self, s: str) -> str:
        for p in self.patterns:
            s = p.sub("[redacted]", s)
        return s

    def path(self, p: str) -> str:
        return QUERY_KEY.sub(r"\1[redacted]", p)
