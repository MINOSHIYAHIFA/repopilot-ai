# Dashboard and HTTP API

`repopilot serve` starts a FastAPI application that serves both the JSON API
and a dependency-free single-page dashboard (vanilla HTML/CSS/JS from
`src/repopilot/web/static/`, no Node build step, no CDN assets).

```bash
repopilot serve --host 127.0.0.1 --port 8000
# Dashboard:        http://127.0.0.1:8000/
# OpenAPI schema:   http://127.0.0.1:8000/openapi.json
# Interactive docs: http://127.0.0.1:8000/docs
# Health check:     http://127.0.0.1:8000/health
```

For the default `offline` provider the UI shows an "Offline rules (not an LLM)"
pill and a warning banner so its output is never mistaken for a live LLM.

## Dashboard walkthrough

1. **Sign in / Create account.** Email + password (minimum 8 characters, valid
   email). On success the bearer token is stored in browser `localStorage`; any
   `401` on an API call clears the session and returns to the auth screen.
2. **Provider banner & overview.** Shows the active provider/model, local demo
   availability, review counts, findings, severity mix and mean latency for the
   most recent reviews.
3. **Bundled demo.** Choose one of the four modes and run the demo PR
   (`repopilot/demo-notes` #7). The result is saved to your history and opens in
   the review detail view. Disabled when `REPOPILOT_ALLOW_DEMO=false` (the API
   returns 403 and the UI hides the action).
4. **Repositories.**
   - Connect a GitHub repository by URL (`https://github.com/owner/repo`,
     `github.com/owner/repo` or `owner/repo`) and an optional per-request
     GitHub token (sent as `X-GitHub-Token`; otherwise the server's
     `REPOPILOT_GITHUB_TOKEN`/`GITHUB_TOKEN` is used). Connecting calls the
     GitHub API and stores owner/name/default branch/description.
   - Reconnecting the same URL updates the existing record instead of creating
     a duplicate.
   - **Pull requests** lists PRs for a repository with a state filter
     (`all`/`open`/`closed`), shows title, state, author, head ref and diff
     stats, and lets you pick a mode and click **Review**.
   - Reviewing a PR fetches the diff, the head snapshot tarball, runs the
     engine and persists the result. Requests are bounded to the configured
     limits; GitHub errors are mapped to 401/403/404/429/502.
   - **Remove** deletes the repository record; historical reviews are kept with
     their `repository_id` set to null.
5. **Reviews history.** Paginated list of your reviews with PR, mode, provider,
   severity mix, findings count and time. Clicking a row opens the detail view:
   - **Findings** — validated comments with severity/category/source/rule chips,
     location, confidence, suggestion and evidence.
   - **Agent trace** — every step (`final`, `request_context`, `no_action`,
     `invalid_response`), whether a final answer was required, query text,
     retrieved chunks, errors, raw-response excerpt, per-step duration and the
     stop reason. Static-only reviews show "No agent steps".
   - **Retrieved context** — every chunk supplied to the review with
     path/lines, qualified name, type, similarity score, rank and source.
   - **Validation & static** — generated/schema-valid/retained/dropped counts,
     static tool warnings (`static_errors`), the drop table (reason, location,
     title, detail) and all raw static findings.
   - **Diff** — the parsed diff with file status and additions/deletions.
   - **Export Markdown / Export JSON** downloads the saved review.
6. **Evaluation.** Loads `REPOPILOT_REPORTS_DIR/benchmark_results.json` and the
   generated SVG charts (fetched with your bearer token), showing the provider
   and model that produced the report, a note when it is the offline provider,
   the four configuration metrics table, charts, validation/agent stats, source
   slices and per-case results. If no report exists it explains how to run the
   benchmark.

## Authentication

- `POST /api/auth/register` creates a user and returns a token. Emails are
  trimmed/lower-cased; passwords must be at least 8 characters. Duplicate emails
  return 409.
- `POST /api/auth/login` verifies the PBKDF2-HMAC-SHA256 hash (constant-time
  comparison) and returns a token; unknown email and wrong password both return
  401 with the same message.
- Tokens are `base64url(payload).base64url(HMAC-SHA256)` where payload is
  `{"sub": user_id, "email": ..., "iat": ..., "exp": ...}` signed with
  `REPOPILOT_AUTH_SECRET`. There is no server-side token store; changing the
  secret invalidates all tokens, and tokens for deleted users are rejected.
- Send `Authorization: Bearer <token>` on every protected endpoint. Missing,
  malformed, expired or tampered tokens return 401 with
  `WWW-Authenticate: Bearer`.

## API reference

All bodies and responses are JSON unless noted. Errors use
`{"detail": "<message>"}`.

### Public

| Method & path | Description |
|---|---|
| `GET /health` | `{"status": "ok", "version", "provider", "embedding_backend", "vector_backend"}`. |
| `GET /api/config` | Public dashboard config: version, provider, model (null for offline), embedding/vector backends, `allow_local_demo`, `github_token_configured`, `max_steps` (clamped ≤ 3), and `modes` list (`id`, `label`). |
| `GET /` and `GET /static/*` | Dashboard HTML/CSS/JS assets. |
| `GET /openapi.json`, `/docs` | FastAPI schema and docs. |

### Auth (register/login public, me protected)

| Method & path | Body | Response |
|---|---|---|
| `POST /api/auth/register` | `{"email": "...", "password": "..."}` | `201 {"access_token", "token_type": "bearer", "user": {"id", "email", "created_at"}}`. 422 validation, 409 duplicate. |
| `POST /api/auth/login` | `{"email": "...", "password": "..."}` | `200` same shape. 401 invalid credentials. |
| `GET /api/auth/me` | – | `200` current `UserRecord`. 401. |

### Repositories (protected)

| Method & path | Body / query | Response |
|---|---|---|
| `GET /api/repositories` | – | List of your `RepoRecord`s. |
| `POST /api/repositories` | `{"url": "...", "token": null}`; optional `X-GitHub-Token` header | `201 RepoRecord` (existing repo updated in place). 422 bad URL (only GitHub URLs accepted), 401/403/404/429/502 mapped from GitHub. |
| `DELETE /api/repositories/{id}` | – | `204` on success, `404` if not yours/unknown. |
| `GET /api/repositories/{id}/pulls` | `state` = `all` (default) / `open` / `closed`; optional `X-GitHub-Token` | `200` list of `PullSummary` (`number`, `title`, `author`, `state`, `url`, `head_sha`, `head_ref`, `base_ref`, `additions`, `deletions`, `changed_files`, `created_at`, `updated_at`). 404 unknown repo, GitHub errors mapped. |
| `POST /api/repositories/{id}/reviews` | `{"pull_number": 9, "mode": "llm_rag_static", "max_steps": 3}` (`mode` default `llm_rag_static`; `max_steps` 1–3) | `201 ReviewResult` persisted with a `rev_…` ID. 422 unknown mode/bad PR number/no Python changes/file limit, GitHub errors mapped, 502 on `ProviderError`. |

### Demo, reviews, exports (protected)

| Method & path | Details |
|---|---|
| `POST /api/demo/reviews` | `{"mode": "llm_rag_static", "max_steps": 3}` → `201 ReviewResult` for the bundled demo PR, persisted. 403 when `allow_local_demo` is false, 422 invalid mode, 502 on `ProviderError`. |
| `GET /api/reviews` | Query `limit` (1–200, default 50), `offset` (≥ 0). Returns `{"total": <all your reviews>, "items": [ReviewRecord]}`. `ReviewRecord` carries `review_id`, `repo_full_name`, `pull_number`, `pull_title`, `mode`, `provider`, `created_at`, `comments_count`, `latency_ms` and severity counts (`critical`, `high`, `medium`, `low`, `info`) — not the full payload. |
| `GET /api/reviews/{review_id}` | Full saved `ReviewResult` including diff, comments, static findings, validation, agent trace, retrieved context, metrics and summary. 404 if missing or owned by another user. |
| `GET /api/reviews/{review_id}/export` | `format=md` (default) returns Markdown attachment `repopilot-review-<id>.md`; `format=json` returns the JSON payload as `repopilot-review-<id>.json`. 422 unsupported format, 404 missing/not yours. |

### Evaluation (protected)

| Method & path | Details |
|---|---|
| `GET /api/evaluation/latest` | Returns `{"results": <benchmark_results.json>, "charts": {"<file>.svg": "/api/evaluation/charts/<file>.svg", …}}` for whichever of `precision_recall.svg`, `false_positives_per_pr.svg`, `latency.svg` exist. 404 with a hint if no report exists; 500 if `benchmark_results.json` is corrupt. |
| `GET /api/evaluation/charts/{name}` | Serves an allow-listed chart as `image/svg+xml`. Anything outside the allow-list or missing → 404; requires authentication (401 without a token). |

## Example session with curl

```bash
BASE=http://127.0.0.1:8000

TOKEN=$(curl -s -X POST "$BASE/api/auth/register" \
  -H 'Content-Type: application/json' \
  -d '{"email":"dev@example.com","password":"password123"}' | python -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

# Review the bundled demo in static-only mode
curl -s -X POST "$BASE/api/demo/reviews" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"mode":"static_only"}' | python -m json.tool

# Review the demo with the configured provider and inspect validation/agent data
curl -s -X POST "$BASE/api/demo/reviews" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"mode":"llm_rag_static","max_steps":3}' \
  | python -c 'import sys,json; r=json.load(sys.stdin); print(r["review_id"], r["agent"]["stopped_reason"], len(r["comments"]), r["validation"]["retained"])'

curl -s "$BASE/api/reviews?limit=10" -H "Authorization: Bearer $TOKEN" | python -m json.tool
curl -s "$BASE/api/evaluation/latest" -H "Authorization: Bearer $TOKEN" | python -c 'import sys,json; d=json.load(sys.stdin); print(d["results"]["provider"], list(d["charts"]))'
```

In PowerShell use `Invoke-RestMethod` or the same `curl.exe` with quoted JSON.

## Error mapping for GitHub failures

| GitHub condition | HTTP status |
|---|---|
| `GitHubError.status_code == 401` | 401 |
| 403 with "rate limit" message, or 429 | 429 |
| 403 otherwise | 403 |
| 404 | 404 |
| Any other GitHub error, network error, timeout | 502 |
| Repository/review not found for the current user | 404 |
| Validation problems (bad URL, mode, state, limits, no Python files, bad PR number) | 422 |

## Operational notes

- The app uses a single SQLite file at `REPOPILOT_DATA_DIR/repopilot.db`; the
  store serialises access with a lock. It is suitable for a small team or demo
  deployment, not for horizontal scaling without replacing the storage layer.
- There is no login rate limiting, password reset or token revocation list in
  this MVP. Put the service behind TLS and an authenticating proxy for public
  exposure, use a strong `REPOPILOT_AUTH_SECRET`, and keep `REPOPILOT_ALLOW_DEMO`
  off in public deployments.
- Tokens are stored in `localStorage` for the dashboard; the API itself is
  stateless and works from `curl`, scripts or the CLI.
- The FastAPI lifespan closes SQLite connections on shutdown (important on
  Windows).
