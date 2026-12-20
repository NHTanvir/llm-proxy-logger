"""A read-only, server-rendered page at /_logs: every value is HTML-escaped, and there is no JavaScript."""

from __future__ import annotations

import html
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .store import connect

STYLE = "body{font:14px system-ui,sans-serif;margin:1.5rem;color:#1d2024}table{border-collapse:collapse}td,th{padding:.25rem .6rem;border-bottom:1px solid #ddd;text-align:left}pre{white-space:pre-wrap;background:#f6f7fa;padding:.6rem;border-radius:.3rem}a{color:#2b6cb0}"


def page(title: str, body: str) -> bytes:
    return f'<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'"><title>{html.escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>'.encode()


def row_html(r: sqlite3.Row) -> str:
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))
    cost = "" if r["cost_usd"] is None else "${:.5f}".format(r["cost_usd"])
    first = '<a href="/_logs/{0}">{0}</a>'.format(int(r["id"]))
    cells = [first] + [
        html.escape(str(v))
        for v in (
            when,
            r["upstream"],
            r["model"],
            r["status"],
            r["ms"],
            r["in_tokens"],
            r["out_tokens"],
            cost,
            r["error"] or "",
        )
    ]
    return "<tr>" + "".join("<td>" + c + "</td>" for c in cells) + "</tr>"


def serve_viewer(db: Path, url: str) -> tuple[int, str, bytes]:
    u = urlsplit(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    try:
        conn = connect(db, read_only=True)
    except sqlite3.Error as error:
        return 500, "text/html; charset=utf-8", page("error", f"<p>{html.escape(str(error))}</p>")
    try:
        parts = u.path.rstrip("/").split("/")
        if len(parts) == 3 and parts[2].isdigit():
            r = conn.execute("SELECT * FROM requests WHERE id=?", (int(parts[2]),)).fetchone()
            if not r:
                return 404, "text/html; charset=utf-8", page("not found", "<p>no such request</p>")
            rows = "".join(
                f"<tr><th>{html.escape(k)}</th><td>{html.escape(str(r[k]))}</td></tr>"
                for k in r.keys()
                if k not in ("req_body", "res_body")
            )
            return (
                200,
                "text/html; charset=utf-8",
                page(
                    f"request {r['id']}",
                    f'<p><a href="/_logs">all requests</a></p><table>{rows}</table><h3>Request body</h3><pre>{html.escape(r["req_body"] or "(not stored)")}</pre><h3>Response body</h3><pre>{html.escape(r["res_body"] or "(not stored)")}</pre>',
                ),
            )
        where, args = [], []
        for col in ("model", "status", "upstream", "session"):
            if col in q:
                where.append(f"{col}=?")
                args.append(q[col])
        if "tag" in q:
            where.append("tags_json LIKE ?")
            args.append(f"%{q['tag']}%")
        sql = (
            "SELECT id, ts, upstream, model, status, ms, in_tokens, out_tokens, cost_usd, error FROM requests"
            + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY id DESC LIMIT 200"
        )
        rows = "".join(row_html(r) for r in conn.execute(sql, args))
        return (
            200,
            "text/html; charset=utf-8",
            page(
                "llm-proxy-logger",
                f"<h1>llm-proxy-logger</h1><p>Filter with ?model=, ?status=, ?upstream=, ?session=, ?tag=. Read-only.</p><table><tr><th>id</th><th>time</th><th>upstream</th><th>model</th><th>status</th><th>ms</th><th>in</th><th>out</th><th>cost</th><th>error</th></tr>{rows}</table>",
            ),
        )
    finally:
        conn.close()
