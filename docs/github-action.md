# GitHub Action

[`action.yml`](../action.yml) is a **composite action** that:

1. sets up Python 3.12,
2. installs this package from the action checkout with the `static` extra
   (Ruff + Bandit available to the analyzer),
3. runs `repopilot github-review` against the triggering pull request, writes
   the Markdown review to `$RUNNER_TEMP/repopilot-review.md`, and posts inline
   comments to the PR.

The action reads the repository from `GITHUB_REPOSITORY` and the pull request
number from the `pr-number` input, `PR_NUMBER`/`REPOPILOT_PR_NUMBER`, or the
event payload at `GITHUB_EVENT_PATH` (`pull_request.number`, `issue.number` for
`issue_comment` events on PRs, or top-level `number`/`pull_request_number`).
When `GITHUB_STEP_SUMMARY` is set (always true on hosted runners), the review is
also appended to the workflow job summary.

## Example workflow

Copy [`examples/repopilot-review.yml`](../examples/repopilot-review.yml) to
`.github/workflows/` in your repository and replace `your-org/repopilot-ai@v0.1.0`
with the action location (for example `./` if RepoPilot lives in the same
repository).

```yaml
name: RepoPilot AI Review

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]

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
          mode: llm_rag_static
          provider: offline
```

`actions/checkout` is not strictly required by the action itself (it reviews
the PR through the GitHub API), but keeping it is conventional and lets you
combine RepoPilot with other checks.

### Real LLM mode

```yaml
      - uses: your-org/repopilot-ai@v0.1.0
        with:
          mode: llm_rag_static
          provider: openai
          model: gpt-4o-mini
          openai-api-key: ${{ secrets.OPENAI_API_KEY }}
```

or an OpenAI-compatible gateway:

```yaml
        with:
          provider: openai
          model: your-model
          openai-base-url: https://llm.example.com/v1
          openai-api-key: ${{ secrets.LLM_GATEWAY_KEY }}
```

`provider: ollama` is also supported if the runner can reach an Ollama daemon
(for example a self-hosted runner with `ollama-base-url: http://127.0.0.1:11434`);
GitHub-hosted runners do not provide Ollama.

## Inputs

| Input | Default | Description |
|---|---|---|
| `github-token` | `${{ github.token }}` | Token used to read the PR and post the review. Requires `pull-requests: write` (and `contents: read` to download the tarball). |
| `pr-number` | `""` (from event) | Explicit pull request number. |
| `mode` | `llm_rag_static` | `static_only`, `llm_only`, `llm_rag` or `llm_rag_static`. |
| `provider` | `offline` | `offline` (deterministic rules, **not an LLM**), `ollama` or `openai`. |
| `model` | `qwen2.5-coder:7b` | Model for `ollama`/`openai`. With `openai`, the default value is mapped to `gpt-4o-mini`; set it explicitly for other hosted models. |
| `openai-api-key` | `""` | API key for `openai`. Pass from `secrets`, never inline. |
| `openai-base-url` | `""` (provider default `https://api.openai.com/v1`) | Override the OpenAI-compatible base URL. |
| `ollama-base-url` | `""` (provider default `http://localhost:11434`) | Reachable Ollama daemon URL. |
| `max-steps` | `3` | LLM step budget; clamped to 1–3. |
| `event` | `COMMENT` | `COMMENT` or `REQUEST_CHANGES`. |
| `dry-run` | `false` | When `true`, runs `github-review --no-post`: prints the review and writes the step summary/artifact but does not post to GitHub. |

Outputs: `review-file` — path of the Markdown review in `$RUNNER_TEMP`.

## Permissions and events

- **Pull requests from the same repository** with `on: pull_request` and
  `permissions: pull-requests: write` work with the default `github.token`.
- **Fork pull requests** triggered by `pull_request` receive a read-only
  `GITHUB_TOKEN`, so posting fails with 403. Options: use
  `pull_request_target` (be careful: it runs with a write token in the context
  of the base repository; do not check out or execute untrusted PR code), use a
  GitHub App installation token, or post from a separate `workflow_run`
  workflow. Do **not** expose provider API keys or write tokens to untrusted
  fork code.
- For `issue_comment` commands, gate on `github.event.issue.pull_request` and
  author association in your workflow; `github-review` itself only parses the
  PR number from the event.
- If downloading the head tarball by SHA returns 404 (for example some fork PRs
  whose SHA is not reachable through the base repository), `review_github_pull`
  retries with `refs/pull/{n}/head`. It only reads `.py` files from the tarball
  and only changed `.py` files from the PR.
- The workflow needs `contents: read` (default) to download the tarball and
  `pull-requests: write` to submit the review.

## What gets posted

`repopilot github-review` (and `repopilot review --post`) calls
`post_review_to_github`:

1. Fetch the PR's `head.sha` and build the review body: mode, provider/model
   (when present), latency, findings count, severity breakdown when there are
   unanchored findings, and an "Additional findings" section.
2. Convert findings to inline comments:
   - A comment becomes an inline anchor only when its `file_path` is in the diff
     and its `line` is a **new-side** line (added or context) of that file.
   - At most **40** inline comments are created; the rest go into the summary
     body.
   - Each comment payload uses `side: "RIGHT"` and `line`; multi-line ranges
     (`start_line`/`start_side`) are included only when both ends are new-side
     lines in the diff. Bodies include severity, category, title, explanation,
     suggested fix, up to three evidence items and a metadata footer
     (`source · rule · confidence`).
3. Create one PR review (`POST /repos/{owner}/{repo}/pulls/{n}/reviews`) with
   the chosen `event`.
4. **422 fallback:** if GitHub rejects the review with HTTP 422 (for example an
   anchor line is no longer valid) and there was at least one inline comment,
   RepoPilot logs a note to stderr and posts the full Markdown review as a single
   issue comment (`POST /repos/{owner}/{repo}/issues/{n}/comments`) instead. If
   there were no inline comments, or the error is anything other than 422, the
   error is raised and the command exits 1. If the PR has no `head.sha`, posting
   fails with a clear `GitHubError`.

The job summary (`GITHUB_STEP_SUMMARY`) receives `comments_to_markdown(result)`.
With `--output PATH`, the Markdown is also written to that file; the action
writes it to `$RUNNER_TEMP/repopilot-review.md` and exposes it as the
`review-file` output so you can upload it as an artifact.

## Dry run and local testing

You can reproduce what the action does locally:

```bash
# Print only (no token required)
GITHUB_REPOSITORY=acme/demo PR_NUMBER=9 repopilot github-review --mode static_only --no-post

# With the offline rules provider and a synthetic event file
GITHUB_EVENT_PATH=/tmp/event.json repopilot github-review --provider offline --no-post

# Real posting (needs a token with repo read + PR write)
GITHUB_TOKEN=ghp_... repopilot github-review --repo acme/demo --pr 9 --mode llm_rag_static
```

Useful exit codes: `2` for missing repo, undeterminable PR number, or missing
token when posting (unless `--no-post`); `1` for review fetch/provider or
posting failures.

## Notes and limitations

- The default `offline` provider is deterministic pattern rules — useful for
  trying the action without secrets, but not an LLM. The job summary and PR
  comment include the provider line so readers can tell.
- Static analysis assumes Ruff and Bandit are importable in the same Python as
  RepoPilot; the action installs the `static` extra for that reason. Missing
  tools show up in `static_errors` in the review detail but do not fail the job.
- Optional `rag` extras (`sentence-transformers`, `chromadb`) are not installed
  by the action; the default hashing embedder and SQLite vector store are used.
- Reviews are bounded: ≤ 3 LLM steps, 50 changed Python files, 1500 repo files,
  512 KB per file, 50 MB tarball. PRs with no Python changes fail with a clear
  message.
- GitHub Enterprise is supported by setting `REPOPILOT_GITHUB_API_URL` in the
  job environment; the action does not expose a separate input for it.
- **Verification status:** the action steps call the same CLI code covered by
  the automated tests, and the posting/fallback logic is tested with mocked
  GitHub responses, but the composite action itself was not executed on a
  GitHub-hosted runner while preparing this repository.
