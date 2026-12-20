"""Forward each request and tee the answer: bytes go to the client first, the log is written afterwards from a copy."""

from __future__ import annotations

import http.client
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from . import usage as usage_mod
from .cost import cost
from .redact import Redactor
from .store import Store
from .viewer import serve_viewer

HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "accept-encoding",
}
CAP = 2 * 1024 * 1024
MAX_REQUEST = 64 * 1024 * 1024


def make_server(
    store: Store,
    ups: dict[str, str],
    port: int = 8790,
    redactor: Redactor | None = None,
    prices: dict[str, Any] | None = None,
    metadata_only: bool = False,
    viewer: bool = True,
) -> ThreadingHTTPServer:
    red = redactor or Redactor()
    prices = prices or {}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _plain(self, status: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def _read_body(self) -> bytes:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                out = bytearray()
                while True:
                    size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                    if size == 0:
                        while self.rfile.readline().strip():
                            pass
                        return bytes(out)
                    out += self.rfile.read(size)
                    self.rfile.readline()
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(min(n, MAX_REQUEST)) if n else b""

        def _handle(self) -> None:
            path = self.path
            if viewer and path.split("?")[0].startswith("/_logs") and self.command == "GET":
                status, ctype, body = serve_viewer(store.path, path)
                return self._plain(status, body, ctype)
            parts = path.lstrip("/").split("/", 1)
            name = parts[0]
            if name not in ups:
                return self._plain(
                    404,
                    json.dumps(
                        {"error": f"unknown upstream '{name}'; use /<name>/..., one of: {', '.join(sorted(ups))}"}
                    ).encode(),
                )
            rest = "/" + (parts[1] if len(parts) > 1 else "")
            body = self._read_body()
            tags: dict[str, str] = {}
            for t in self.headers.get_all("x-llm-log-tag") or []:
                k, _, v = t.partition("=")
                tags[k.strip()] = v.strip()
            session = self.headers.get("x-llm-log-session")
            fwd = {
                k: v for k, v in self.headers.items() if k.lower() not in HOP and not k.lower().startswith("x-llm-log-")
            }
            fwd["Accept-Encoding"] = "identity"
            u = urlsplit(ups[name])
            conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
            started = time.perf_counter()
            row: dict[str, Any] = {
                "ts": time.time(),
                "upstream": name,
                "method": self.command,
                "path": red.path(rest),
                "session": session,
                "tags_json": json.dumps(tags) if tags else None,
                "truncated": 0,
                "stream": 0,
            }
            captured = bytearray()
            try:
                conn = conn_cls(u.hostname or "", u.port or (443 if u.scheme == "https" else 80), timeout=600)
                conn.request(self.command, (u.path.rstrip("/") + rest), body=body or None, headers=fwd)
                resp = conn.getresponse()
            except OSError as error:
                row.update(
                    status=502,
                    error=str(error)[:300],
                    ms=int((time.perf_counter() - started) * 1000),
                    req_body=None if metadata_only else red.text(body.decode("utf-8", "replace")[:CAP]),
                )
                store.add(row)
                return self._plain(
                    502, json.dumps({"error": f"llm-proxy-logger could not reach {name}: {error}"}).encode()
                )
            ctype = resp.getheader("Content-Type") or ""
            row["stream"] = int("event-stream" in ctype)
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            clen = resp.getheader("Content-Length")
            if clen is not None and not row["stream"]:
                self.send_header("Content-Length", clen)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            ttfb = None
            err = None
            try:
                while True:
                    chunk = resp.read1(8192)
                    if not chunk:
                        break
                    if ttfb is None:
                        ttfb = int((time.perf_counter() - started) * 1000)
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    if len(captured) < CAP:
                        captured += chunk[: CAP - len(captured)]
                    else:
                        row["truncated"] = 1
            except (BrokenPipeError, ConnectionResetError):
                err = "client disconnected"
            except (OSError, http.client.HTTPException) as error:
                err = f"upstream error while streaming: {error}"[:300]
            finally:
                conn.close()
            self._log(row, body, bytes(captured), resp.status, started, ttfb, err)

        def _log(
            self,
            row: dict[str, Any],
            body: bytes,
            captured: bytes,
            status: int,
            started: float,
            ttfb: int | None,
            err: str | None,
        ) -> None:
            try:
                req_text, res_text = body.decode("utf-8", "replace"), captured.decode("utf-8", "replace")
                u = usage_mod.parse(row["path"], req_text, res_text)
                row.update(
                    status=status,
                    ms=int((time.perf_counter() - started) * 1000),
                    ttfb_ms=ttfb,
                    model=u.model,
                    in_tokens=u.in_tokens,
                    out_tokens=u.out_tokens,
                    cached_tokens=u.cached_tokens,
                    cost_usd=cost(u, prices or {}),
                    error=err,
                )
                if len(body) > CAP:
                    row["truncated"] = 1
                row["req_body"] = None if metadata_only else red.text(req_text[:CAP])
                row["res_body"] = None if metadata_only else red.text(res_text)
            except Exception as error:  # a parsing problem is logged, never a failed request
                row.update(status=status, error=f"log parse error: {error}"[:300])
                store.errors += 1
            store.add(row)

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _handle

    server = ThreadingHTTPServer(("127.0.0.1", port), H)
    server.daemon_threads = True
    return server
