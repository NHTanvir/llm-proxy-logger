# llm-proxy-logger: log every OpenAI, Anthropic and Gemini call to a local SQLite file

```
uvx llm-proxy-logger serve                     # http://127.0.0.1:8790, database in ~/.local/state/llm-proxy-logger/logs.db
# point your client at it:  OpenAI  http://127.0.0.1:8790/openai/v1   Anthropic  http://127.0.0.1:8790/anthropic
#                           Gemini  http://127.0.0.1:8790/gemini      xAI  http://127.0.0.1:8790/xai/v1
llm-proxy-logger stats --by model --since 7d   # requests, errors, tokens, cost, p50/p95
llm-proxy-logger query "select model, count(*) from requests group by 1"
llm-proxy-logger export --format jsonl > dataset.jsonl
llm-proxy-logger tail -f                       # one line per finished request
```

- **One process, one file.** Standard library only: `http.server`, `http.client`, `sqlite3`. Add any API with `--upstream mistral=https://api.mistral.ai` (routing is by path prefix, no code needed).
- **Local and private.** No signup, no keys held: your client's own key is passed through and never stored; `Authorization`, `x-api-key` and `x-goog-api-key` are not read into the log; `key=` in URLs is redacted; key-looking strings, emails and your own `--redact REGEX` patterns are removed before anything touches the disk; `--metadata-only` stores no bodies. The database is created `0600`.
- **Logging never breaks a request.** Bytes go to the client first and the log comes from a copy; a background writer does the SQLite work; a locked database, a full queue or an unparsable body is counted, not turned into an error. Non-JSON and truncated bodies are stored raw. The client always gets the full stream; storage is capped at 2 MB per side.
- **Usage parsed for** OpenAI Chat and Responses, Anthropic and Gemini (JSON and SSE); unknown shapes keep tokens `null`. Cost comes only from a `prices.json` you supply.
- **Tags:** `x-llm-log-tag: feature=search` and `x-llm-log-session: <id>` are stored and stripped before forwarding.
- **Viewer:** a read-only page at `/_logs` (filters `?model=`, `?status=`, `?tag=`; bodies HTML-escaped, no JavaScript).
- Not a gateway: no routing, fallback, caching or rate limits; no HTTPS interception; SQLite only.

Exit codes: 0 ok, 2 usage, 3 database not found or locked, 4 port in use. Schema: `docs/schema.md`.

## Limits

- Not run against a real provider yet; checked only with local fake upstreams.
- Requests are sent upstream with `Accept-Encoding: identity` so bodies can be logged as text.
- The retention prune runs from the writer thread at most hourly; `VACUUM` only with `prune --vacuum`.

MIT licensed.
