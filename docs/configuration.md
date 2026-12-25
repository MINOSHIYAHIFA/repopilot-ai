# Installation and configuration

## Requirements

- Python **3.11+** (development and tests were run on Python 3.12).
- No database server: state lives in SQLite.
- For static analysis inside reviews, Ruff and Bandit must be importable in the
  same Python environment (`python -m ruff`, `python -m bandit`); install the
  `static` extra.
- Optional RAG extras (`sentence-transformers`, `chromadb`) are only needed if
  you switch away from the default hashing embedder / SQLite vector store.

## Install

From a source checkout:

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate

pip install -e ".[static]"   # runtime + Ruff + Bandit
pip install -e ".[dev]"      # + pytest, pytest-cov (also includes static tools)
pip install -e ".[rag]"      # optional sentence-transformers + chromadb stack
pip install -e ".[static,rag,dev]"
```

Editable installs expose the `repopilot` console script. From a checkout
without installing, use `PYTHONPATH=src python -m repopilot ...`.

## Run

```bash
# Dashboard + API
repopilot serve --host 127.0.0.1 --port 8000
# -> UI http://127.0.0.1:8000/  · OpenAPI docs http://127.0.0.1:8000/docs
# -> health http://127.0.0.1:8000/health

# Deterministic demo (no network)
repopilot demo --mode llm_rag_static
repopilot demo --mode static_only --json

# Full offline benchmark (writes reports/)
repopilot benchmark --dataset benchmarks/dataset.json --output reports --provider offline

# Review a GitHub PR and print Markdown (no posting)
GITHUB_TOKEN=ghp_... repopilot review --repo acme/demo --pr 9 --mode llm_rag_static

# Post inline comments back to the PR
repopilot review --repo acme/demo --pr 9 --post --event COMMENT
```

`repopilot serve` also accepts `--provider`, `--model` and `--data-dir`
overrides on top of environment variables.

## Environment variables

All configuration is read from the environment when `Settings` is created
(application startup or CLI command start). `.env` files are **not** loaded
automatically; `docker compose` reads `.env` for its variable substitution. Copy
[`.env.example`](../.env.example) as a starting point.

### Storage & runtime

| Variable | Default | Description |
|---|---|---|
| `REPOPILOT_DATA_DIR` | `data` (relative to CWD) | SQLite app DB (`repopilot.db`) and vector store directory (`vectors/`). Created on startup. |
| `REPOPILOT_REPORTS_DIR` | `<repo>/reports` for source checkouts, else `./reports` | Where `benchmark` writes reports and where `/api/evaluation/latest` reads `benchmark_results.json` + `charts/`. |
| `REPOPILOT_DATASET` | – | Optional default dataset path for `benchmark` when `--dataset` is omitted. |
| `REPOPILOT_AUTH_SECRET` | `dev-only-change-this-secret` | HMAC key for bearer tokens. **Must be overridden** for shared deployments. |
| `REPOPILOT_TOKEN_TTL_SECONDS` | `604800` (7 days) | Token lifetime. |
| `REPOPILOT_ALLOW_DEMO` | `true` | When false, `POST /api/demo/reviews` returns 403 and the UI hides the demo action. |

### LLM provider

| Variable | Default | Description |
|---|---|---|
| `REPOPILOT_LLM_PROVIDER` | `offline` | `offline`, `ollama`, `openai` (aliases: `heuristic`/`none` → offline; `openai_compatible`/`hosted` → openai). |
| `REPOPILOT_LLM_MODEL` | `qwen2.5-coder:7b` | Model sent to Ollama, or to OpenAI-compatible endpoints. When the provider is `openai` and the model is still the Ollama default, it is mapped to `gpt-4o-mini`. |
| `REPOPILOT_LLM_TIMEOUT_SECONDS` | `120` | Per-request timeout. |
| `REPOPILOT_OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama base URL (`/api/chat` is appended). |
| `REPOPILOT_OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL (`/chat/completions` is appended). |
| `REPOPILOT_OPENAI_API_KEY` | empty | Required by the `openai` provider; constructor raises `ValueError` if missing. |

### Embeddings & vector store

| Variable | Default | Description |
|---|---|---|
| `REPOPILOT_EMBEDDING_BACKEND` | `hashing` | `hashing` (no downloads, deterministic) or `sentence-transformers` (requires `rag` extra). |
| `REPOPILOT_EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | Sentence-transformers model name. |
| `REPOPILOT_EMBEDDING_DIMENSION` | `384` | Hashing vector dimension. |
| `REPOPILOT_VECTOR_BACKEND` | `sqlite` | `sqlite` or `chroma` (requires `rag` extra; persistent store under `REPOPILOT_DATA_DIR/vectors`). |

### GitHub

| Variable | Default | Description |
|---|---|---|
| `REPOPILOT_GITHUB_TOKEN` | falls back to `GITHUB_TOKEN` | Token for GitHub API calls (repo read + PR write scopes). |
| `REPOPILOT_GITHUB_API_URL` | `https://api.github.com` | Override for GitHub Enterprise Server. |
| `REPOPILOT_GITHUB_TIMEOUT_SECONDS` | `30` | Request timeout (tarball downloads use at least 60 s). |

### Review budgets

| Variable | Default | Description |
|---|---|---|
| `REPOPILOT_MAX_AGENT_STEPS` | `3` | Clamped to 1–3 everywhere (config, API request validation, service, reviewer). |
| `REPOPILOT_RAG_TOP_K` | `4` | Initial retrieved chunks. |
| `REPOPILOT_RAG_FOLLOWUP_TOP_K` | `3` | Chunks per `request_context` step. |
| `REPOPILOT_MAX_CHANGED_FILES` | `50` | Maximum changed Python files per reviewed PR. |
| `REPOPILOT_MAX_REPO_FILES` | `1500` | Maximum Python files extracted from a snapshot tarball. |
| `REPOPILOT_MAX_FILE_BYTES` | `512000` | Per-file size limit for indexing. |

### Server defaults

| Variable | Default | Description |
|---|---|---|
| `REPOPILOT_HOST` | `127.0.0.1` | `serve --host` default. |
| `REPOPILOT_PORT` | `8000` | `serve --port` default. |

## Local development

```bash
pytest tests -q
ruff check src tests benchmarks
bandit -q -r src -c pyproject.toml
```

- API tests use `fastapi.testclient.TestClient` with temporary data/report
  directories and the offline provider.
- GitHub and LLM HTTP clients are exercised through `httpx.MockTransport`; no
  network is needed.
- Tests that run static analysis use `python -m ruff` / `python -m bandit` from
  the active interpreter, so install the `static`/`dev` extras first.
- Ruff configuration lives in `pyproject.toml` (`E4,E7,E9,F,B,I`, line length
  100, target py311); Bandit skips the same subprocess/pickle-style checks the
  analyzer ignores so scanning RepoPilot itself stays actionable.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Hosted LLM provider requires REPOPILOT_OPENAI_API_KEY` | Set `REPOPILOT_OPENAI_API_KEY` or use `ollama`/`offline`. |
| `Could not reach Ollama at ...` | Start `ollama serve` (or set `REPOPILOT_OLLAMA_BASE_URL`); pull the model first (`ollama pull qwen2.5-coder:7b`). |
| `static_errors` mentions Ruff/Bandit unavailable | Install `.[static]` in the same environment as RepoPilot. |
| `No benchmark report found` in the dashboard | Run `repopilot benchmark` (writes to `REPOPILOT_REPORTS_DIR`) or point the variable at an existing report directory. |
| `Benchmark dataset not found` | Pass `--dataset` explicitly, or make `benchmarks/dataset.json` available from the project root/CWD. |
| Windows SQLite file lock | Close the app/CLI before deleting `data/`; the FastAPI lifespan and engines close connections on shutdown. |
| Tokens rejected after restarting with a different secret | Tokens are stateless HMACs; keep `REPOPILOT_AUTH_SECRET` stable across restarts. |
