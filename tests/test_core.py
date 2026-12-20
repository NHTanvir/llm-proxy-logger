import json
import os
import sqlite3
import time

from llm_proxy_logger import config
from llm_proxy_logger.cost import cost
from llm_proxy_logger.redact import Redactor
from llm_proxy_logger.store import Store, connect, prune
from llm_proxy_logger.usage import parse
from llm_proxy_logger.viewer import serve_viewer


def test_usage_parsed_for_openai_chat_responses_anthropic_gemini():
    chat = json.dumps(
        {
            "model": "m1",
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 3}},
        }
    )
    u = parse("/v1/chat/completions", "{}", chat)
    assert (u.model, u.in_tokens, u.out_tokens, u.cached_tokens) == ("m1", 10, 4, 3)
    resp = (
        "event: response.completed\ndata: "
        + json.dumps(
            {
                "type": "response.completed",
                "response": {"model": "m2", "usage": {"input_tokens": 7, "output_tokens": 2}},
            }
        )
        + "\n\n"
    )
    u = parse("/v1/responses", "{}", resp)
    assert (u.model, u.in_tokens, u.out_tokens) == ("m2", 7, 2)
    ant = (
        "data: "
        + json.dumps(
            {
                "type": "message_start",
                "message": {
                    "model": "c1",
                    "usage": {"input_tokens": 12, "output_tokens": 1, "cache_read_input_tokens": 5},
                },
            }
        )
        + "\n\ndata: "
        + json.dumps({"type": "message_delta", "usage": {"output_tokens": 30}})
        + "\n\n"
    )
    u = parse("/v1/messages", "{}", ant)
    assert (u.model, u.in_tokens, u.out_tokens, u.cached_tokens) == ("c1", 12, 30, 5)
    gem = json.dumps({"usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 6}})
    u = parse("/v1beta/models/gem-x:generateContent", "{}", gem)
    assert (u.model, u.in_tokens, u.out_tokens) == ("gem-x", 9, 6)


def test_unknown_shape_and_non_json_keep_tokens_null():
    u = parse("/x", "not json", "<html>nope</html>")
    assert u.in_tokens is None and u.out_tokens is None
    assert cost(u, {"m": {"in_per_m": 1, "out_per_m": 1}}) is None


def test_cost_uses_cached_price_and_unknown_model_is_null():
    u = parse(
        "/v1/chat/completions",
        "{}",
        json.dumps(
            {
                "model": "m",
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 1000,
                    "prompt_tokens_details": {"cached_tokens": 500},
                },
            }
        ),
    )
    assert cost(u, {"m": {"in_per_m": 2, "out_per_m": 4, "cached_in_per_m": 1}}) == (500 * 2 + 500 * 1 + 1000 * 4) / 1e6
    assert cost(u, {"other": {"in_per_m": 1, "out_per_m": 1}}) is None


def test_redaction_applied_before_storage_and_query_key_redacted():
    r = Redactor([r"ACME-\d+"])
    s = r.text("key sk-ant-abcdefghijklmnopqrstuv mail me@x.io bearer Bearer abcdefghijklmnopqrstuvwxyz1 ACME-1234")
    for gone in ("sk-ant-abc", "me@x.io", "abcdefghijklmnopqrstuvwxyz1", "ACME-1234"):
        assert gone not in s
    assert "AIza" not in r.path(
        "/v1beta/x?key=AIzaSyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA&alt=sse"
    ) and "alt=sse" in r.path("/x?key=abc&alt=sse")


def test_store_writes_row_file_is_private_and_failures_never_raise(tmp_path):
    db = tmp_path / "l.db"
    st = Store(db)
    st.add({"ts": time.time(), "upstream": "u", "method": "POST", "path": "/p", "status": 200})
    st.flush()
    assert st.written == 1 and oct(os.stat(db).st_mode & 0o777) == "0o600"
    st.add({"ts": time.time(), "bad": object(), "status": object()})
    st.flush()
    assert st.errors == 1
    st.add({"ts": time.time(), "status": 200})
    st.flush()
    assert st.written == 2
    st.close()


def test_full_queue_drops_and_counts_instead_of_blocking(tmp_path):
    st = Store(tmp_path / "q.db", maxsize=1)
    st.q.put_nowait(None)  # stop the writer so the queue stays full
    st.thread.join(timeout=2)
    st.add({"ts": 1.0})
    st.add({"ts": 2.0})
    assert st.dropped >= 1


def test_prune_removes_rows_older_than_retention(tmp_path):
    st = Store(tmp_path / "p.db")
    st.add({"ts": time.time() - 10 * 86400})
    st.add({"ts": time.time()})
    st.flush()
    conn = connect(tmp_path / "p.db")
    assert prune(conn, 5) == 1 and conn.execute("select count(*) from requests").fetchone()[0] == 1


def test_viewer_escapes_html_in_bodies(tmp_path):
    st = Store(tmp_path / "v.db")
    st.add(
        {
            "ts": time.time(),
            "upstream": "u",
            "model": "<script>alert(1)</script>",
            "status": 200,
            "req_body": "<img src=x onerror=alert(1)>",
            "res_body": "</pre><b>x",
        }
    )
    st.flush()
    _, _, page = serve_viewer(tmp_path / "v.db", "/_logs")
    assert b"<script>alert" not in page and b"&lt;script&gt;" in page
    _, _, detail = serve_viewer(tmp_path / "v.db", "/_logs/1")
    assert b"<img src=x" not in detail and b"&lt;img" in detail


def test_upstream_names_validated():
    assert config.upstreams(["mistral=https://api.mistral.ai/"])["mistral"] == "https://api.mistral.ai"
    for bad in ("x", "a b=http://x", "_x=http://x", "x=ftp://x"):
        try:
            config.upstreams([bad])
            raise AssertionError(bad)
        except ValueError:
            pass


def test_schema_has_expected_columns(tmp_path):
    Store(tmp_path / "s.db")
    cols = [r[1] for r in sqlite3.connect(tmp_path / "s.db").execute("pragma table_info(requests)")]
    assert {"ts", "upstream", "model", "in_tokens", "cost_usd", "req_body", "res_body", "truncated", "error"} <= set(
        cols
    )
