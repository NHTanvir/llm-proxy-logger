"""llm-proxy-logger serve | stats | query | export | prune | tail"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__, config, cost
from .proxy import make_server
from .redact import Redactor
from .store import Store, connect, prune

EXIT_OK, EXIT_USAGE, EXIT_DB, EXIT_PORT = 0, 2, 3, 4


def since_ts(v: str | None) -> float:
    if not v:
        return 0.0
    if m := re.fullmatch(r"(\d+)([dhm])", v):
        return time.time() - int(m[1]) * {"d": 86400, "h": 3600, "m": 60}[m[2]]
    return time.mktime(time.strptime(v, "%Y-%m-%d"))


def open_db(a: argparse.Namespace) -> sqlite3.Connection | None:
    path = Path(a.db) if a.db else config.default_db()
    if not path.exists():
        print(f"error: no database at {path}; run `llm-proxy-logger serve` first", file=sys.stderr)
        return None
    try:
        return connect(path, read_only=True)
    except sqlite3.Error as error:
        print(f"error: cannot open {path}: {error}", file=sys.stderr)
        return None


def cmd_serve(a: argparse.Namespace) -> int:
    try:
        ups = config.upstreams(a.upstream)
        prices = cost.load(Path(a.prices)) if a.prices else {}
    except (ValueError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    db = Path(a.db) if a.db else config.default_db()
    store = Store(db, a.retain_days)
    try:
        server = make_server(store, ups, a.port, Redactor(a.redact), prices, a.metadata_only, not a.no_viewer)
    except OSError:
        print(f"error: port {a.port} is in use; try --port {a.port + 1}", file=sys.stderr)
        return EXIT_PORT
    port = server.server_address[1]
    print(
        f"llm-proxy-logger on http://127.0.0.1:{port}  ->  {db}\nSet your client's base URL to http://127.0.0.1:{port}/openai/v1, /anthropic, /gemini, /xai/v1 or /<name>/...  Viewer: http://127.0.0.1:{port}/_logs",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    store.close()
    return EXIT_OK


def cmd_stats(a: argparse.Namespace) -> int:
    conn = open_db(a)
    if conn is None:
        return EXIT_DB
    key = a.by
    rows = conn.execute("SELECT * FROM requests WHERE ts >= ?", (since_ts(a.since),)).fetchall()
    groups: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        if key.startswith("tag:"):
            g = (json.loads(r["tags_json"] or "{}")).get(key[4:], "(none)")
        elif key == "day":
            g = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
        else:
            g = str(r[key] if key in ("model", "upstream", "session") else "?") or "(none)"
        groups.setdefault(g, []).append(r)
    print(
        f"{'group':<32} {'requests':>8} {'errors':>6} {'in_tokens':>10} {'out_tokens':>10} {'cost_usd':>10} {'p50_ms':>7} {'p95_ms':>7}"
    )
    for g, rs in sorted(groups.items()):
        ms = sorted(r["ms"] for r in rs if r["ms"] is not None)
        c = [r["cost_usd"] for r in rs if r["cost_usd"] is not None]
        p95 = ms[min(len(ms) - 1, int(len(ms) * 0.95))] if ms else 0
        print(
            f"{g[:32]:<32} {len(rs):>8} {sum(1 for r in rs if (r['status'] or 0) >= 400):>6} {sum(r['in_tokens'] or 0 for r in rs):>10} {sum(r['out_tokens'] or 0 for r in rs):>10} {(f'{sum(c):.6f}' if c else '-'):>10} {int(statistics.median(ms)) if ms else 0:>7} {p95:>7}"
        )
    return EXIT_OK


def cmd_query(a: argparse.Namespace) -> int:
    conn = open_db(a)
    if conn is None:
        return EXIT_DB
    try:
        cur = conn.execute(a.sql)
    except sqlite3.Error as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    cols = [d[0] for d in cur.description or []]
    print("\t".join(cols))
    for r in cur:
        print("\t".join("" if v is None else str(v) for v in r))
    return EXIT_OK


def cmd_export(a: argparse.Namespace) -> int:
    conn = open_db(a)
    if conn is None:
        return EXIT_DB
    rows = [dict(r) for r in conn.execute("SELECT * FROM requests WHERE ts >= ? ORDER BY id", (since_ts(a.since),))]
    if a.format == "jsonl":
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
    else:
        w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]) if rows else ["id"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    return EXIT_OK


def cmd_prune(a: argparse.Namespace) -> int:
    path = Path(a.db) if a.db else config.default_db()
    if not path.exists():
        print(f"error: no database at {path}", file=sys.stderr)
        return EXIT_DB
    try:
        conn = connect(path)
        n = prune(conn, a.retain_days, a.vacuum)
        conn.close()
    except sqlite3.Error as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_DB
    print(f"removed {n} row(s) older than {a.retain_days} days" + (" and vacuumed" if a.vacuum else ""))
    return EXIT_OK


def cmd_tail(a: argparse.Namespace) -> int:
    conn = open_db(a)
    if conn is None:
        return EXIT_DB
    last = max(0, (conn.execute("SELECT MAX(id) FROM requests").fetchone()[0] or 0) - a.n)
    conn.close()
    try:
        while True:
            c = open_db(a)
            assert c is not None
            for r in c.execute("SELECT * FROM requests WHERE id > ? ORDER BY id", (last,)):
                last = r["id"]
                print(
                    f"{time.strftime('%H:%M:%S', time.localtime(r['ts']))} {r['model'] or '-':<28} {r['status']} {r['ms']}ms {r['in_tokens']}/{r['out_tokens']} {'' if r['cost_usd'] is None else '${:.5f}'.format(r['cost_usd'])}",
                    flush=True,
                )
            c.close()
            if not a.follow:
                return EXIT_OK
            time.sleep(1)
    except KeyboardInterrupt:
        return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="llm-proxy-logger", description="Log every LLM API call to a local SQLite file.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def db(s: argparse.ArgumentParser) -> None:
        s.add_argument("--db", help=f"database file (default {config.default_db()})")

    s = sub.add_parser("serve")
    db(s)
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--upstream", action="append", default=[], metavar="NAME=URL")
    s.add_argument("--prices", help="prices.json you supply: {models: {name: {in_per_m, out_per_m}}}")
    s.add_argument("--redact", action="append", default=[], metavar="REGEX")
    s.add_argument("--metadata-only", action="store_true", help="store no request or response bodies")
    s.add_argument("--retain-days", type=int)
    s.add_argument("--no-viewer", action="store_true")
    s.set_defaults(fn=cmd_serve)
    st = sub.add_parser("stats")
    db(st)
    st.add_argument("--by", default="model", help="model | upstream | session | day | tag:<key>")
    st.add_argument("--since", help="7d, 12h or 2026-12-01")
    st.set_defaults(fn=cmd_stats)
    q = sub.add_parser("query")
    db(q)
    q.add_argument("sql")
    q.set_defaults(fn=cmd_query)
    e = sub.add_parser("export")
    db(e)
    e.add_argument("--format", choices=["jsonl", "csv"], default="jsonl")
    e.add_argument("--since")
    e.set_defaults(fn=cmd_export)
    pr = sub.add_parser("prune")
    db(pr)
    pr.add_argument("--retain-days", type=int, required=True)
    pr.add_argument("--vacuum", action="store_true")
    pr.set_defaults(fn=cmd_prune)
    t = sub.add_parser("tail")
    db(t)
    t.add_argument("-n", type=int, default=10)
    t.add_argument("-f", "--follow", action="store_true")
    t.set_defaults(fn=cmd_tail)
    a = p.parse_args(argv)
    result: Any = a.fn(a)
    return int(result)


if __name__ == "__main__":
    raise SystemExit(main())
