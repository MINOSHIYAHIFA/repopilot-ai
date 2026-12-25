# Architecture

RepoPilot AI is a single Python package (`repopilot`) with three entry points
that share the same service layer:

- **HTTP API + dashboard** — `repopilot.web.app:create_app` (served by `repopilot serve`).
- **CLI** — `repopilot.cli:main` (`demo`, `benchmark`, `review`, `github-review`, `serve`).
- **GitHub Action** — a composite action that runs `repopilot github-review`.

```
        ┌───────────────────────────┐      ┌───────────────────────────┐
        │  Dashboard (static JS)    │      │  CLI / GitHub Action      │
        │  web/static/*             │      │  cli.py                   │
        └─────────────┬─────────────┘      └─────────────┬─────────────┘
                      │ fetch /api/*                     │
        ┌─────────────▼─────────────┐                    │
        │  FastAPI app (web/app.py) │                    │
        │  auth dependency, routes  │                    │
        └─────────────┬─────────────┘                    │
                      │                                  │
                      ▼                                  ▼
        ┌───────────────────────────────────────────────────────────┐
        │  service.py — ReviewService / review_github_pull          │
        │  GitHub fetch → diff parse → ReviewEngine.review → store  │
        └─────────────┬───────────────────────────┬─────────────────┘
                      │                           │
                      ▼                           ▼
        ┌───────────────────────────┐   ┌───────────────────────────┐
        │  reviewer.ReviewEngine    │   │  storage.AppStore (SQLite) │
        │  static + RAG + loop +    │   │  users/repositories/reviews│
        │  validation               │   └───────────────────────────┘
        └──────┬─────────┬──────────┘
               │         │
     ┌─────────▼──┐  ┌───▼─────────────┐   ┌──────────────────────────┐
     │ Ruff+Bandit│  │ RAG: indexing → │   │  LLM provider             │
     │ (subprocess│  │ embeddings →    │   │  offline | ollama | openai│
     │  python -m)│  │ SQLite vectors  │   └──────────────────────────┘
     └────────────┘  └─────────────────┘
```

## Modules

| File | Responsibility |
|---|---|
| `config.py` | `Settings` dataclass loaded from `REPOPILOT_*` env vars; directory helpers; `default_reports_dir()` / `default_dataset_path()` for source checkouts vs installed packages. |
| `models.py` | Pydantic v2 models for diffs, comments, validation, agent traces, results, repository/user records, and normalisation of LLM severity/category labels. |
| `auth.py` | PBKDF2-HMAC-SHA256 password hashing (per-user random salt, 210,000 iterations), password/email validation and normalisation, HMAC-SHA256 signed bearer tokens (`payload.signature`, base64url, `sub`/`email`/`iat`/`exp`). |
| `storage.py` | `AppStore`: SQLite schema and queries for `users`, `repositories`, `reviews`; all reads are scoped by `user_id`; thread-safe via a lock; reconnecting the same repo URL updates in place. |
| `diff_parser.py` | Parses unified diffs (added/context/deleted lines, hunk headers, renames, binary/no-patch files, `/dev/null` paths), builds diffs from snapshots, parses a file's `patch` from the GitHub files API (`diff_from_patch`), and exposes new-side line sets for anchoring. |
| `indexing.py` | `iter_python_files` (path filters, skip dirs, size cap) and AST chunking into `CodeChunk`s: one chunk per function/async function/method/class plus a `<module>` chunk for top-level statements; stable IDs; line ranges and docstrings. |
| `embeddings.py` | `Embedder` protocol; `HashingEmbedder` (deterministic feature hashing + L2 normalisation, 384-dim default, no downloads); optional `SentenceTransformerEmbedder`. |
| `vector_store.py` | `VectorStore` protocol; `SQLiteVectorStore` (one collection per snapshot/embedder namespace; cosine similarity in Python; persistent file or `:memory:`); optional `ChromaVectorStore`. |
| `rag.py` | `Retriever`: indexes a snapshot once per namespace, detects existing snapshots, searches with changed-file chunks excluded, builds the retrieval query from the PR text and added lines. |
| `static_analysis.py` | `StaticAnalyzer`: materialises changed files in a temp directory, runs `python -m ruff check --output-format json --select E4,E7,E9,F,B` and `python -m bandit -f json`, maps severities/categories, redacts secrets from Bandit messages, keeps only findings on added lines, dedupes and sorts. |
| `llm/base.py` | `LLMProvider` ABC (`complete(messages, task, *, step, must_final)`), `ChatMessage`, `ReviewTask`, `ProviderError`, JSON extraction/decision parsing (`extract_json_object`, `parse_decision`). |
| `llm/prompts.py` | System prompt, comment JSON schema example, prompt builders for the initial review and follow-up context responses. |
| `llm/offline.py` | `OfflineProvider` (`rules-v1`): line-pattern rules + call-signature checking against retrieved definitions. **Not an LLM.** |
| `llm/ollama.py` | `OllamaProvider`: `POST {base}/api/chat` with `format: json`, `stream: false`, low temperature, `num_ctx: 8192`. |
| `llm/openai_compat.py` | `OpenAICompatibleProvider`: `POST {base}/chat/completions` with `response_format: {"type":"json_object"}`, retrying once without it if the endpoint rejects `response_format`. |
| `llm/__init__.py` | `create_provider(name, settings)` factory. |
| `reviewer.py` | `ReviewEngine.review`: orchestrates static analysis, indexing, initial retrieval, the bounded agent loop, validation and result assembly; `snapshot_id_for`. |
| `validation.py` | `validate_comments`: schema validation per comment, diff scope checks, evidence requirement, deduplication/merge, `comments_to_markdown`. |
| `evaluation.py` | Dataset schema/loader, case matching, metric aggregation, `run_benchmark`, dependency-free SVG charts, CSV/JSON/Markdown report writing. |
| `github.py` | `GitHubClient` (REST: repo, pulls, pull files with pagination, plot review, issue comment, tarball download), `parse_repo_url`/`canonical_repo_url`, safe tarball extraction, `pull_summary_from_api`, `GitHubError`. |
| `service.py` | `review_github_pull` (fetch → filter `.py` files → tarball snapshot with `refs/pull/N/head` fallback → engine) and `ReviewService` (repositories, pulls, persisted reviews, demo review). |
| `factory.py` | `build_engine(settings, in_memory=False)`: shared embedder/vector store/provider/static analyzer wiring. |
| `demo.py` | Bundled demo PR (`repopilot/demo-notes` #7) with intentionally buggy Python changes. |
| `web/app.py`, `web/static/*` | FastAPI app, auth dependency, all `/api/*` routes and the single-page dashboard (vanilla HTML/CSS/JS, no build step, no CDN). |

## Review lifecycle

1. **Fetch (GitHub path).** `review_github_pull` fetches the pull request, lists
   changed files (paginated 100 per page, bounded), keeps files whose new or
   previous path ends in `.py`, and parses each `patch` into `FileDiff`s. PRs
   with no Python changes raise `ValueError`. More than
   `REPOPILOT_MAX_CHANGED_FILES` Python files raises `ValueError`.
2. **Snapshot.** The head tarball is streamed from
   `/repos/{owner}/{repo}/tarball/{head_sha}`, with extracted Python files limited
   by total archive size (50 MB), file count and per-file bytes; zip-slip style
   paths are skipped. A 404 falls back to `refs/pull/{n}/head`. The snapshot ID
   for PR reviews is `f"{full_name}@{head_sha}"`, so the indexed repository is
   reused across reviews of the same commit.
3. **Static analysis** (when the mode enables it). Only added lines of changed
   files are reported. Missing tools or failures appear in
   `result.static_errors` and do not abort the review.
4. **RAG** (when the mode enables it). `Retriever.index_repository` chunks the
   snapshot, embeds chunks and stores them in a namespace scoped to
   `snapshot_id | embedder name | dimension`. Chunks overlapping the changed
   lines are excluded so retrieved context is additional information. The
   initial query combines PR title/description and added line content.
5. **Agent loop** (when the mode includes an LLM). Up to 3 provider calls:
   - `request_context` is honoured only before the final step and only when RAG
     is enabled: the query is embedded, up to `rag_followup_top_k` new chunks
     (excluding changed and already-seen chunks) are appended to the context,
     and both the assistant reply and a follow-up user message are added to the
     conversation.
   - `final` ends the review; `comments` is passed to validation.
6. **Validation.** See below.
7. **Result & persistence.** `ReviewResult` contains the annotated diff,
   comments, static findings, validation report, agent trace, retrieved
   context, timing metrics and summary counts. The web service stores it in
   SQLite under the user; the CLI returns it without touching the database.

### Agent stop reasons

| `agent.stopped_reason` | Meaning |
|---|---|
| `static_only` | Mode has no LLM step. |
| `final` | Provider returned a `final` decision. |
| `max_steps_exhausted` | Loop ended after the last allowed step without a `final` decision (also the internal default while iterating). |
| `provider_error` | Provider raised `ProviderError` (timeout, connection error, HTTP error, malformed body). Recorded as an `invalid_response` step with the error. |
| `invalid_response` | Model output was not a valid JSON decision. Recorded as an `invalid_response` step. |
| `step_budget_exhausted` | Provider asked for context on the final step (or a non-final step when RAG is disabled by budget); recorded as a `no_action` step. |
| `context_unavailable` | Provider asked for context in a mode where RAG is disabled (e.g. `llm_only`); recorded as a `no_action` step. |

Every provider failure that produces comments is still returned as a normal
`ReviewResult`; static findings (and, for `llm_rag_static`, nothing else from the
LLM) appear in the result. The benchmark treats a `provider_error` in an
LLM-enabled configuration as a hard `BenchmarkError`, so misconfigured
providers cannot silently produce misleading scores.

### Validation rules

`validate_comments(raw_comments, diff, static_findings=...)` runs in this order:

1. **Schema** — each raw LLM comment is validated independently against
   `RawComment`: `file_path`, `line ≥ 1`, `end_line`, `severity`
   (`critical|high|medium|low|info`), `category`
   (`bug|security|performance|style|maintainability|testing|other`), `title`
   (3–180 chars), `body` (5–6000 chars), `suggestion`, `evidence` (≤ 20),
   `confidence` (0–1). Severity/category aliases are normalised (e.g.
   `error→high`, `moderate→medium`, `vulnerability→security`, `docs→maintainability`).
   Invalid entries become `invalid_schema` drops; other comments survive.
2. **Scope** — the file must be an active changed file in the PR (`out_of_scope`
   otherwise). Static findings must be on an *added* line; LLM comments must be
   on a new-side line visible in that file's diff (context or added). Invalid
   `end_line` values are cleared.
3. **Evidence** — at least one non-empty evidence string is required
   (`no_evidence` otherwise).
4. **Deduplication** — static findings are inserted before LLM comments:
   - static vs static: same `rule_id`, file and line only;
   - static vs LLM on the same file/line/category: always merged; the static
     finding owns the location, the LLM evidence/explanation is folded in, and
     the higher severity/confidence is kept;
   - LLM vs LLM on the same file/line/category: merged when titles are similar
     (normalised exact match or ≥ 0.75 token Jaccard overlap);
   - adjacent lines (distance 1): merged only when titles are similar;
   - merged duplicates increment `validation.dropped_duplicate` and
     `merged_evidence` when new evidence was added.
5. **Report** — `ValidationReport` records totals (`total_generated`,
   `schema_valid`, `retained`), drop counts by reason, and up to 100 detailed
   drops.

## Data model

Key models (`models.py`):

- `PullRequestDiff` → `FileDiff` → `DiffHunk` → `DiffLine` (`kind`:
  added/context/removed, `old_line`, `new_line`). Helpers: `new_side_lines()`,
  `added_line_numbers()`, `added_lines()`, `find_file()`, `active_files()`.
- `ReviewComment`: `id`, `file_path`, `line`, `end_line`, `severity`, `category`,
  `title`, `body`, `suggestion`, `evidence[]`, `confidence`, `source`
  (`static` | `llm`), `rule_id`.
- `StaticFinding`: `tool`, `rule_id`, `message`, `file_path`, `line`, `end_line`,
  `severity`, `category`, `confidence`, `evidence`, `more_info`, `column`.
- `ReviewResult`: identity (`review_id`, `repo_full_name`, `pull_number`,
  `pull_title`, `pull_url`, `repository_url`), `mode`, `provider`, `model`,
  `diff`, `comments`, `static_findings`, `static_errors`, `validation`, `agent`,
  `retrieved_context`, `metrics`, `summary`, `created_at`.
- `AgentTrace`: `provider`, `model`, `max_steps`, `steps[]` (`step`, `action`,
  `must_final`, `query`, `rationale`, `retrieved[]`, `raw_excerpt`, `error`,
  `duration_ms`), `stopped_reason`.
- `ReviewMetrics`: `latency_ms`, `llm_ms`, `retrieval_ms`, `indexing_ms`,
  `static_ms`, `validation_ms`, `retrieved_chunks`, `llm_calls`.
- `ReviewSummary`: `total_comments`, `by_severity`, `by_category`, `by_source`,
  `static_warnings`, `files_changed`, `added_lines`, `agent_steps`.

## Storage schema

`data/repopilot.db` (SQLite, WAL not required; a lock serialises access):

- `users(id, email UNIQUE, password_hash, created_at)`
- `repositories(id, user_id FK → users ON DELETE CASCADE, url, owner, name,
  full_name, default_branch, private, description, html_url, source,
  created_at, updated_at; UNIQUE(user_id, url))`
- `reviews(id TEXT PK (rev_…), user_id, repository_id NULLABLE FK → repositories
  ON DELETE SET NULL, repo_full_name, pull_number, mode, provider, comments_count,
  payload_json, created_at)` plus an index on `(user_id, created_at)`.

`ReviewService` stores full serialized `ReviewResult` payloads; listing builds
lightweight `ReviewRecord`s including severity counts from the saved summary.
Deleting a repository nulls `repository_id` on historical reviews but keeps the
review itself.

## GitHub ingestion details

- `parse_repo_url` accepts `owner/repo`, `github.com/owner/repo`,
  `https://github.com/owner/repo(.git)` with optional trailing path/query; it
  rejects other hosts, embedded credentials and malformed specs.
- `GitHubClient` never logs tokens; headers are `Authorization: Bearer …`,
  `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, and
  a RepoPilot user agent. Status errors map to `GitHubError(message, status_code)`
  with friendly 401/403/404/422/429 messages; network failures and timeouts map
  to status `None`.
- Tarball extraction strips the archive's top-level directory, ignores
  non-`.py` files and members with `..`, skips common virtualenv/build/cache
  directories and binary files, and enforces count/byte limits.

## Security notes

- Tokens are stateless: revocation is achieved by rotating
  `REPOPILOT_AUTH_SECRET` or deleting the user (tokens for deleted users are
  rejected because the user lookup fails).
- The default auth secret and default demo setting are for local evaluation;
  set `REPOPILOT_AUTH_SECRET` and consider `REPOPILOT_ALLOW_DEMO=false` in shared
  deployments. There is no rate limiting on the login endpoint in this MVP.
- API responses for repositories/reviews are scoped to the authenticated user;
  cross-user access returns 404 to avoid leaking IDs.
- Bandit messages for hardcoded secret rules (`B105`–`B107`) redact the literal
  value before it reaches review comments or the LLM prompt; rule `B608` etc.
  remain unchanged.
- The dashboard renders untrusted text (PR titles, review bodies, code) through
  DOM `textContent` or the `esc()` HTML-escaping helper before any `innerHTML`
  template; no raw HTML from API data is injected. See `web/static/app.js`.
- SVG chart labels escape HTML special characters (`html.escape`) and CSV
  fields are written with Python's `csv` writer (standard quoting).
