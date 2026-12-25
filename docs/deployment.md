# Deployment: Docker, compose and CI

## Docker image

[`Dockerfile`](../Dockerfile) builds a slim Python 3.12 image that installs
RepoPilot with the `static` extra (so Ruff and Bandit are available inside the
container), copies the bundled benchmark dataset and the checked-in offline
reports, and runs the dashboard as an unprivileged user.

```bash
docker build -t repopilot-ai .

docker run --rm -p 8000:8000 \
  -e REPOPILOT_AUTH_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -v repopilot-data:/data \
  repopilot-ai
```

- **App data:** `/data` (volume) holds `repopilot.db` and `vectors/`. It is
  owned by the `repopilot` user (UID 10001).
- **Reports & dataset:** `/app/reports` and `/app/benchmarks/dataset.json` are
  baked into the image. The benchmark report in `/app/reports` was generated
  with the `offline` provider and is labelled as such in the dashboard.
- **Healthcheck:** `GET http://127.0.0.1:8000/health` every 30 s via Python's
  `urllib` (no curl in the image).
- **Exposed port:** `8000`.

### Running the benchmark inside the container

```bash
docker run --rm repopilot-ai \
  benchmark --dataset /app/benchmarks/dataset.json --output /app/reports --provider offline --quiet
```

To keep regenerated reports on the host, mount a directory over
`/app/reports`. With the default hashing embedder + SQLite vector store there
are no model downloads; running with `--provider openai` requires
`-e REPOPILOT_OPENAI_API_KEY=...`.

### Using a real LLM with Docker

```bash
# Hosted / OpenAI-compatible endpoint
docker run --rm -p 8000:8000 \
  -e REPOPILOT_AUTH_SECRET=... \
  -e REPOPILOT_LLM_PROVIDER=openai \
  -e REPOPILOT_LLM_MODEL=gpt-4o-mini \
  -e REPOPILOT_OPENAI_API_KEY=sk-... \
  -v repopilot-data:/data repopilot-ai

# Ollama running on the Docker host (Linux uses host networking or the bridge IP;
# Docker Desktop on Windows/macOS resolves host.docker.internal)
docker run --rm -p 8000:8000 \
  -e REPOPILOT_AUTH_SECRET=... \
  -e REPOPILOT_LLM_PROVIDER=ollama \
  -e REPOPILOT_OLLAMA_BASE_URL=http://host.docker.internal:11434 \
  -v repopilot-data:/data repopilot-ai
```

The `rag` optional extra (`sentence-transformers`, `chromadb`) is intentionally
not installed in the image to keep it small; the default hashing + SQLite stack
is fully functional. Build a custom image with `pip install ".[static,rag]"` if
you need it.

## Docker Compose

[`docker-compose.yml`](../docker-compose.yml) defines a single `repopilot`
service with a named volume and env substitution:

```bash
cp .env.example .env       # edit REPOPILOT_AUTH_SECRET and provider settings
docker compose up --build
# http://localhost:8000
```

Compose-specific notes:

- `docker compose` substitutes `${VAR:-default}` values from your shell and
  `.env`. The app itself does not read `.env`.
- The default `REPOPILOT_LLM_PROVIDER` is `offline`. Set it to `openai` (and
  fill `REPOPILOT_OPENAI_API_KEY`) or `ollama` (and point
  `REPOPILOT_OLLAMA_BASE_URL` at a reachable daemon) for real LLM reviews.
- The named volume `repopilot-data` persists SQLite and vectors across
  restarts. Delete it to reset all users/reviews.

## GitHub Actions CI for this repository

[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs on pushes to
`main` and pull requests, across Python 3.11 and 3.12:

1. `pip install -e ".[dev]"`
2. `ruff check src tests benchmarks`
3. `bandit -q -r src -c pyproject.toml`
4. `pytest tests -q`
5. an offline benchmark smoke run into `reports-ci/` checking that the JSON,
   Markdown report and a chart file are produced.

[`examples/repopilot-review.yml`](../examples/repopilot-review.yml) is a
separate example workflow showing how to use RepoPilot as a PR review action in
another repository — see [`docs/github-action.md`](github-action.md).

## Hardening checklist for shared deployments

- [ ] Set a long random `REPOPILOT_AUTH_SECRET` and keep it stable (rotating it
      revokes all tokens). Never ship the default.
- [ ] Terminate TLS in front of Uvicorn (reverse proxy / ingress); the app
      serves plain HTTP.
- [ ] Put login/registration behind rate limiting or SSO if exposed publicly.
      The MVP has no rate limiter or password reset.
- [ ] Set `REPOPILOT_ALLOW_DEMO=false` if the demo PR shouldn't be exposed.
- [ ] Keep one Uvicorn worker (SQLite + in-process vector store); scale
      vertically or replace storage before scaling horizontally.
- [ ] Back up the `/data` volume (SQLite DB and vectors).
- [ ] Restrict who can set `X-GitHub-Token`/repo tokens; tokens are only used
      for the request that supplies them and are never persisted.
- [ ] Remember benchmark reports are visible to every authenticated user; run
      real-LLM benchmarks with `--output` to a directory you intend to publish.
- [ ] Install the `static` extra so `static_only`/`llm_rag_static` have Ruff
      and Bandit available.

## Verification status

The Dockerfile, compose file and both workflow YAMLs were authored for this
delivery but **not built or executed** in the development environment (no
Docker daemon or GitHub Actions runner was available). The Python entry points
they invoke (`repopilot serve`, `repopilot benchmark`, `repopilot github-review`,
`pytest`, Ruff, Bandit) are covered by the local test and benchmark runs
described in the README.
