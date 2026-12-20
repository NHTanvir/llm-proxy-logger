"""Upstreams by name, user overrides, and where the database lives."""

from __future__ import annotations

import os
import sys
from pathlib import Path

BUILTIN = {
    "openai": "https://api.openai.com",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com",
    "xai": "https://api.x.ai",
    "ollama": "http://localhost:11434",
}


def default_db() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "llm-proxy-logger" / "logs.db"


def upstreams(extra: list[str]) -> dict[str, str]:
    """name=URL pairs added to the built-ins. A new API needs no code: `--upstream mistral=https://api.mistral.ai`."""
    out = dict(BUILTIN)
    for item in extra:
        name, sep, url = item.partition("=")
        if not sep or not name.isidentifier() or name.startswith("_") or not url.startswith(("http://", "https://")):
            raise ValueError(
                f"--upstream wants NAME=URL (a name of letters, digits or _, and an http(s) URL), got {item!r}"
            )
        out[name] = url.rstrip("/")
    return out
