# RepoPilot AI

**Agentic, retrieval-augmented Python pull-request review — with static-analysis
grounding, a bounded three-step review agent, strict comment validation, and an
automated four-configuration benchmark.**

RepoPilot AI reviews Python changes in GitHub pull requests. It combines Ruff and
Bandit signals with repository-aware retrieval (AST-aware chunking, embeddings
and a vector store), lets an LLM inspect the diff and ask for extra repository
context for at most three steps, validates every comment against the diff and a
strict JSON schema, and reports results in a FastAPI dashboard or back on the PR
as inline comments.

> **Honest defaults.** Out of the box RepoPilot runs **fully offline** with a
> deterministic, rule-based `offline` provider. That provider is **not a language
> model**; it exists so demos, tests and the evaluation harness work with zero
> downloads or API keys. The checked-in benchmark report in [`reports/`](reports/)
> was generated with that provider and must not be read as LLM performance. Point
> `REPOPILOT_LLM_PROVIDER` at Ollama or an OpenAI-compatible endpoint to run a
> real LLM.

## Highlights

| Module | What is implemented |
|---|---|
| **1 · Auth & repositories** | Email/password accounts (PBKDF2-HMAC-SHA256), HMAC-SHA256 signed bearer tokens, per-user repository and review isolation, repository connect/list/delete, PR listing via GitHub REST. |
| **2 · AST indexing** | Python files filtered by size/path limits, chunked with `ast` into module/class/function/method `CodeChunk`s with stable IDs, line ranges and docstrings. |
| **3 · RAG retrieval** | Embeddings (`hashing` by default; optional `sentence-transformers`) stored in a vector store (`sqlite` by default; optional Chroma). Changed chunks are excluded so retrieved context is genuinely new information. |
| **4 · Static analysis** | Ruff (`E4,E7,E9,F,B`) and Bandit security findings anchored to changed lines, with severity/category normalisation and secret redaction. |
| **5 · Agentic LLM review** | Provider-agnostic `LLMProvider` (Ollama, OpenAI-compatible, offline). PR review emits strict JSON: either `request_context` with a search query or `final` with schema-validated comments. Hard cap: **3 LLM steps**; only earlier steps may request context; invalid JSON or provider failures are recorded in the agent trace. |
| **6 · Validation & benchmark** | Comment schema validation, diff-scope anchoring, required evidence, category/severity normalisation, duplicate detection/merging, deterministic benchmark comparisons of four configurations with precision/recall/F1, FP/PR, latency percentiles, SVG charts, CSV/JSON/Markdown reports. |
| **7 · Dashboard & GitHub** | FastAPI + vanilla-JS dashboard (auth, repositories, PR review, demo PR, history, exports, evaluation charts), GitHub Action (composite), CLI (`serve`, `demo`, `review`, `github-review`, `benchmark`), Dockerfile and docker-compose. |

## How a review works

```
PR diff + head snapshot
        │
        ├──► Ruff + Bandit on changed Python files ──► static findings (added lines only)
        │
        ├──► AST chunking ──► embeddings ──► vector store
        │           │
        │           └──► initial retrieval (changed chunks excluded) ──► context [C1..Ck]
        │
        └──► bounded agent loop (≤ 3 LLM steps)
                 │  step 1..n-1: {"action":"request_context","query":...} ──► follow-up retrieval
                 │  any step:    {"action":"final","comments":[...]}
                 └─► validation: schema → file/line scope → evidence → dedupe/merge
                              │
                              └─► ReviewResult (comments, static findings, validation report,
                                                agent trace, retrieved context, metrics)
```

- Static findings are included in `static_only` and `llm_rag_static`.
- Comments outside the diff, without evidence, malformed, or duplicating an
  existing finding are dropped/merged and counted in `validation`.
- Static-vs-LLM duplicates on the same line/category are merged with the
  tool-grounded finding as the owner (evidence is combined, higher severity kept).
- Of the four configurations, only `static_only` runs no LLM; `llm_only` runs
  the LLM without retrieval; `llm_rag` adds retrieval; `llm_rag_static` adds
  retrieval and static signals.

| Mode | Retrieval (RAG) | Static analysis | LLM agent |
|---|---|---|---|
| `static_only` | — | ✅ | — |
| `llm_only` | — | — | ✅ |
| `llm_rag` | ✅ | — | ✅ |
| `llm_rag_static` | ✅ | ✅ | ✅ |

## Quickstart

Requirements: **Python 3.11+**. The only runtime dependencies are FastAPI,
Uvicorn, HTTPX, Pydantic and PyYAML. Ruff and Bandit are invoked as
subprocesses when static analysis runs; Bandit is a dev dependency here and
Ruff is used for linting.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

# 1. Review the bundled demo PR in any configuration (offline, no keys needed)
repopilot demo --mode llm_rag_static

# 2. Run the four-configuration benchmark and write reports/
repopilot benchmark --dataset benchmarks/dataset.json --output reports --provider offline

# 3. Start the dashboard + API at http://127.0.0.1:8000 (API docs at /docs)
repopilot serve --host 127.0.0.1 --port 8000
```

Without installing the console script, use `python -m repopilot ...` (or
`python -m repopilot.cli ...`) with `PYTHONPATH=src` from a source checkout.

### Windows one-command launcher

To present or demo the project without setting up Python manually, run this
from the repository root (PowerShell):

```powershell
.\start.ps1
# or, if script execution is blocked by policy:
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

The script creates `.venv`, installs the project with its dev/static tools on
the first run, and starts the dashboard at <http://127.0.0.1:8000>. Pass
`-Port 8080`, `-Provider ollama -Model qwen2.5-coder:7b`, or
`-Provider openai` as needed.

### CLI overview

| Command | Purpose |
|---|---|
| `repopilot serve [--host] [--port] [--data-dir] [--provider] [--model]` | Run the FastAPI dashboard and API. |
| `repopilot demo [--mode …] [--max-steps N] [--json] [--provider …] [--model …]` | Review a bundled intentionally-buggy demo PR with an in-memory engine. |
| `repopilot benchmark [--dataset PATH] [--output DIR] [--modes a,b] [--quiet] [--provider …] [--model …]` | Evaluate selected configurations on the benchmark dataset and write JSON, CSV, Markdown and SVG charts. Default output: `reports/`. |
| `repopilot review --repo OWNER/REPO --pr N [--mode …] [--json] [--post] [--event COMMENT\|REQUEST_CHANGES] [--token …] [--provider …]` | Review a GitHub PR; optionally post inline comments back. |
| `repopilot github-review [--repo OWNER/REPO] [--pr N] [--mode …] [--no-post] [--output PATH] [--event …]` | GitHub Action entry point. Infers repo/PR from `GITHUB_REPOSITORY`, `PR_NUMBER` or `GITHUB_EVENT_PATH`; appends Markdown to `GITHUB_STEP_SUMMARY` when set. |

Exit codes: `0` success, `1` runtime/provider/GitHub failure, `2` usage or
dataset errors.

## Using a real LLM

```bash
# Option A — Ollama running on your machine (default model qwen2.5-coder:7b)
ollama pull qwen2.5-coder:7b
export REPOPILOT_LLM_PROVIDER=ollama
export REPOPILOT_LLM_MODEL=qwen2.5-coder:7b
repopilot demo --mode llm_rag_static

# Option B — OpenAI-compatible endpoint (OpenAI, Azure-compatible gateways, vLLM, …)
export REPOPILOT_LLM_PROVIDER=openai
export REPOPILOT_OPENAI_API_KEY=sk-...
export REPOPILOT_OPENAI_BASE_URL=https://api.openai.com/v1
export REPOPILOT_LLM_MODEL=gpt-4o-mini
repopilot benchmark --dataset benchmarks/dataset.json --output reports-openai --provider openai --model gpt-4o-mini
```

Provider failures (connection refused, timeouts, non-2xx responses, malformed
bodies, unparseable decisions) never crash a review: they are recorded as
`provider_error` / `invalid_response` / `step_budget_exhausted` /
`context_unavailable` in `agent.stopped_reason` with the failing step's error.
See [`docs/providers.md`](docs/providers.md) for the JSON contract, retries and
failure semantics.

## GitHub Action

The repository ships a composite action ([`action.yml`](action.yml)) that
installs RepoPilot from the action checkout and runs `repopilot github-review`
against the triggering pull request.

```yaml
name: RepoPilot AI Review
on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  pull-requests: write

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: your-org/repopilot-ai@v0.1.0
        with:
          # The default provider is the deterministic offline reviewer.
          # For real LLM review use provider "openai" with an API key, e.g.
          provider: offline
          mode: llm_rag_static
          # provider: openai
          # model: gpt-4o-mini
          # openai-api-key: ${{ secrets.OPENAI_API_KEY }}
```

- Inline comments and the summary are posted as one PR review; comments
  outside the diff or beyond 40 inline anchors go into the review body, which
  is truncated if needed to fit GitHub's size limit.
- If GitHub rejects the inline review with HTTP 422, the action falls back to a
  single issue comment containing the Markdown review.
- Fork PRs triggered with `pull_request` receive a read-only `GITHUB_TOKEN`; use
  `pull_request_target`, a GitHub App token or a separate workflow for posting
  to fork PRs. Never expose provider API keys to untrusted fork code.
- Copy [`examples/repopilot-review.yml`](examples/repopilot-review.yml) into
  `.github/workflows/` of your repository and adjust the `uses:` reference.

Full details: [`docs/github-action.md`](docs/github-action.md).

## Docker

```bash
# Build and run the dashboard with the checked-in offline benchmark report
docker compose up --build
# or manually
docker build -t repopilot-ai .
docker run --rm -p 8000:8000 \
  -e REPOPILOT_AUTH_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -v repopilot-data:/data repopilot-ai
```

The image serves the dashboard at `http://localhost:8000`, stores the app
database and vectors in the `/data` volume, and includes the benchmark dataset
and the checked-in offline reports. Set `REPOPILOT_AUTH_SECRET` in any shared
deployment. See [`docs/deployment.md`](docs/deployment.md).

## Evaluation snapshot (offline provider — not an LLM)

Checked-in results from `repopilot benchmark --dataset benchmarks/dataset.json --output reports --provider offline`
on a curated 16-case benchmark (16 expected findings):

| Configuration | Precision | Recall | F1 | FP / PR | Mean latency | TP | FP | FN |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `static_only` | 1.000 | 0.438 | 0.609 | 0.000 | ~1.0 s | 7 | 0 | 9 |
| `llm_only` | 1.000 | 0.375 | 0.545 | 0.000 | <1 ms | 6 | 0 | 10 |
| `llm_rag` | 1.000 | 0.562 | 0.720 | 0.000 | ~44 ms | 9 | 0 | 7 |
| `llm_rag_static` | 1.000 | 0.688 | 0.815 | 0.000 | ~1.0 s | 11 | 0 | 5 |

**Read this carefully:** these numbers were produced by the deterministic
`offline` rule-based provider, not a language model. They validate the harness,
configuration wiring, reporting and duplicate handling. The five hand-labelled
semantic/security cases are all missed by the offline rules, while RAG lets the
offline call-signature check resolve imported callees and static tools recover
lint/security findings. Re-run the benchmark with `--provider ollama` or
`--provider openai` to measure LLM quality and latency. Exact per-case numbers
live in [`reports/benchmark_results.json`](reports/benchmark_results.json); the
full narrative, failure analysis and limitations are in
[`reports/evaluation_report.md`](reports/evaluation_report.md) and
[`docs/evaluation.md`](docs/evaluation.md).

## Real-world demo run (offline provider — not an LLM)

[`demo_runs/vuln-flask-web-app/`](demo_runs/vuln-flask-web-app/README.md) records
a full human-in-the-loop run against the public, intentionally vulnerable
training repository [`guiadeappsec/vuln-flask-web-app`](https://github.com/guiadeappsec/vuln-flask-web-app)
(MIT, `main` @ `b622a325`):

- **Before:** RepoPilot reported 20 findings (12 high, 5 medium, 3 low) from
  Ruff/Bandit via the deterministic `offline` provider, including 3 false-positive
  `B608` alerts on already-parameterized queries.
- **Fixes applied locally (never pushed):** SQL injection, weak MD5 hashes,
  OS command injection and unsafe upload names, cookie-based IDOR, SSRF, path
  traversal, reflected/stored XSS, arbitrary iframe injection, hardcoded secrets,
  mutable default argument and lint errors — each marked in source with a
  `REPOPILOT-FIX [TAG]` comment and mapped in
  [`REPOPILOT_FIXES.md`](demo_runs/vuln-flask-web-app/REPOPILOT_FIXES.md).
- **After:** RepoPilot reports **0** findings; Ruff and Bandit are clean; the 13
  exploit-oriented Flask/Pillow regression tests in
  [`verification/`](demo_runs/vuln-flask-web-app/verification/test_security_fixes.py)
  pass. Before/after reports, `stats.json`, and the unified diff
  [`fixes.patch`](demo_runs/vuln-flask-web-app/fixes.patch) are in the same folder.

This run also uncovered and fixed a real RepoPilot bug: `download_tarball` sent
an `Accept` header GitHub rejects with HTTP 415 and crashed reading the streamed
error body ([`src/repopilot/github.py`](src/repopilot/github.py)).

## Configuration

All settings come from environment variables. See [`.env.example`](.env.example)
and [`docs/configuration.md`](docs/configuration.md) for the full table.

| Variable | Default | Notes |
|---|---|---|
| `REPOPILOT_DATA_DIR` | `data` | SQLite app DB and vector store. |
| `REPOPILOT_REPORTS_DIR` | `<project>/reports` or `./reports` | Benchmark output/read location. |
| `REPOPILOT_AUTH_SECRET` | dev-only placeholder | **Set in any shared deployment.** |
| `REPOPILOT_TOKEN_TTL_SECONDS` | `604800` | Bearer token lifetime. |
| `REPOPILOT_ALLOW_DEMO` | `true` | Expose bundled demo PR endpoints/UI. |
| `REPOPILOT_LLM_PROVIDER` | `offline` | `offline`, `ollama` or `openai`. |
| `REPOPILOT_LLM_MODEL` | `qwen2.5-coder:7b` | `openai` maps this default to `gpt-4o-mini`; set explicitly for other models. |
| `REPOPILOT_LLM_TIMEOUT_SECONDS` | `120` | Per-request LLM timeout. |
| `REPOPILOT_OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama HTTP API. |
| `REPOPILOT_OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL. |
| `REPOPILOT_OPENAI_API_KEY` | empty | Required by hosted providers (unless the endpoint allows anonymous access). |
| `REPOPILOT_EMBEDDING_BACKEND` | `hashing` | Or `sentence-transformers` (optional extra). |
| `REPOPILOT_VECTOR_BACKEND` | `sqlite` | Or `chroma` (optional extra). |
| `REPOPILOT_GITHUB_TOKEN` / `GITHUB_TOKEN` | empty | Used for GitHub API calls. |
| `REPOPILOT_GITHUB_API_URL` | `https://api.github.com` | Override for GitHub Enterprise. |
| `REPOPILOT_MAX_AGENT_STEPS` | `3` | Clamped to 1–3. |
| `REPOPILOT_RAG_TOP_K` / `REPOPILOT_RAG_FOLLOWUP_TOP_K` | `4` / `3` | Retrieval sizes. |
| `REPOPILOT_MAX_CHANGED_FILES` | `50` | PR Python-file limit. |
| `REPOPILOT_MAX_REPO_FILES` / `REPOPILOT_MAX_FILE_BYTES` | `1500` / `512000` | Snapshot indexing limits. |

Optional heavier stack: `pip install -e ".[rag]"` installs
`sentence-transformers` and `chromadb` and enables
`REPOPILOT_EMBEDDING_BACKEND=sentence-transformers` and
`REPOPILOT_VECTOR_BACKEND=chroma`. These extras are optional and were not
required for development/testing.

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — modules, data flow, data model, request lifecycle.
- [`docs/configuration.md`](docs/configuration.md) — installation, env vars, storage, local development.
- [`docs/providers.md`](docs/providers.md) — provider contract, prompt/JSON schema, retries, failure modes.
- [`docs/evaluation.md`](docs/evaluation.md) — benchmark design, metric definitions, interpretation, limitations, adding cases.
- [`docs/dashboard.md`](docs/dashboard.md) — dashboard walkthrough and API reference.
- [`docs/github-action.md`](docs/github-action.md) — action inputs, workflow example, posting fallback.
- [`docs/deployment.md`](docs/deployment.md) — Docker, compose, CI workflow, hardening checklist.

## Testing and quality checks

```bash
pytest tests -q                                  # 155 tests
ruff check src tests benchmarks                  # lint + import order
bandit -q -r src -c pyproject.toml               # security scan of src/
```

The test suite uses FastAPI's `TestClient`, `httpx.MockTransport` for GitHub and
LLM HTTP calls, temporary directories for SQLite, and the deterministic offline
provider — no network access, API keys or live LLM are required. Some tests
shell out to Ruff and Bandit, which must be installed (`pip install -e ".[dev]"`).

## Repository layout

```
benchmarks/            curated dataset + generator script (16 cases, 16 labels)
docs/                  architecture, config, providers, evaluation, dashboard, action, deployment
examples/              example GitHub Actions workflow
reports/               checked-in benchmark outputs (offline provider — not an LLM)
src/repopilot/
  auth.py              PBKDF2 passwords, HMAC bearer tokens
  config.py            environment-driven Settings
  diff_parser.py       unified-diff parsing and new-line mapping
  indexing.py          AST chunking into CodeChunks
  embeddings.py        HashingEmbedder (+ optional SentenceTransformerEmbedder)
  vector_store.py      SQLiteVectorStore, cosine similarity, optional Chroma
  rag.py               Retriever: index snapshot, search, exclude changed chunks
  static_analysis.py   Ruff + Bandit adapters
  llm/                 provider interface/parsing, prompts, offline/ollama/openai
  reviewer.py          ReviewEngine: static + RAG + bounded agent loop + validation
  validation.py        schema/scope/evidence/dedupe checks, Markdown rendering
  evaluation.py        matching, metrics, benchmark runner, SVG charts, reports
  github.py            GitHub REST client, URL parsing, tarball extraction
  service.py           pull-request fetch/review orchestration + ReviewService
  storage.py           SQLite users/repositories/reviews
  factory.py           shared wiring
  demo.py              bundled demo PR
  cli.py               CLI entry point
  web/                 FastAPI app + static dashboard assets
tests/                 pytest suite (unit, API, CLI, mocked GitHub/LLM)
Dockerfile, docker-compose.yml, action.yml, pyproject.toml
```

## Limitations and responsible use

- **Curated miniature benchmark.** The 16 cases come from three small bundled
  projects (`tasklite`, `miniblog`, `shopapi`) with injected defects plus five
  hand-labelled feature PRs. It is not a random sample of real open-source pull
  requests, so absolute scores do not generalise to large repositories.
- **Offline provider ≠ LLM.** Checked-in reports are from the deterministic
  rule-based provider. No live LLM benchmark numbers are claimed here; run the
  harness against your chosen model and hardware with `--provider ollama` or
  `--provider openai`.
- **Python only.** Diffs and indexing consider `.py` files; other languages are
  ignored and non-Python-only PRs are rejected.
- **Bounded and heuristic.** Reviews are capped at 3 LLM steps, 50 changed
  Python files, 1500 repo files, 512 KB per file and 50 MB per tarball. Matching
  tolerates ±1 line and requires the same category, so valid findings on a
  different category/line count as errors.
- **Not a replacement for human review.** Findings are heuristic/static/LLM
  signals and should be verified before merging. Static tools must be on `PATH`
  for `static_only` / `llm_rag_static` to add findings; missing tools are
  surfaced in `static_errors` without failing the review.
- **Runtime verification.** The pytest suite passes locally on Python 3.12.
  Docker image builds and GitHub Actions runs require those services and were
  not executed as part of producing the checked-in artifacts.

## License

MIT — see [`LICENSE`](LICENSE).
