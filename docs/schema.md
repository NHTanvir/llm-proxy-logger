# Schema

`requests(id, ts, upstream, method, path, model, status, stream, ms, ttfb_ms, in_tokens, out_tokens, cached_tokens, cost_usd, session, tags_json, req_body, res_body, truncated, error)`

WAL mode; indexes on `ts`, `model`, `session`. `ts` is Unix seconds. `tags_json` holds the `x-llm-log-tag: key=value` headers. Tokens are null when the response shape is unknown or the call failed. `cost_usd` is null unless you pass a `prices.json` that lists the model. Bodies are capped at 2 MB (`truncated = 1`) and redacted before they are stored.
