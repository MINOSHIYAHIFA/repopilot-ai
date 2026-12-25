# RepoPilot AI — Evaluation Report

Generated: `2026-12-25T10:51:29Z`

Provider: `offline` · Model: `rules-v1`
Embedding backend: `hashing-384` · Vector backend: `sqlite`

> **Provider note.** This report was generated with the deterministic `offline` rule-based provider, **not a language model**. It verifies the benchmark harness, the four configurations and the reporting pipeline. Re-run the same command with `--provider ollama` or `--provider openai` to measure a real LLM; offline numbers must not be presented as LLM performance.

## 1. Benchmark design

- **Dataset:** `repopilot-curated-benchmark-v1` (schema v1)
- **Size:** 16 pull requests, 16 expected findings
- **Composition:** 11 injected-defect PRs and 5 hand-labelled feature PRs across 3 bundled project(s) (`miniblog`, `shopapi`, `tasklite`). The labels are authored for this benchmark, not sampled from third-party repositories.
- **Matching:** same file and category, line distance ≤ 1; greedy one-to-one matching ordered by line distance. Each unmatched prediction is a false positive and each unmatched label is a false negative.
- **Configurations:** `static_only` (Ruff + Bandit), `llm_only` (no repository context), `llm_rag` (retrieved repository context), `llm_rag_static` (RAG + static signals + validated LLM comments).
- **Metrics:** precision = TP/(TP+FP), recall = TP/(TP+FN), FP/PR = false positives divided by all pull requests, latency = wall-clock time for one review (mean, median and p95).

## 2. Results

| Configuration | Precision | Recall | F1 | FP / PR | Mean latency (ms) | Median latency (ms) | TP | FP | FN |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Static only (Ruff + Bandit) | 1.000 | 0.438 | 0.609 | 0.000 | 925.4 | 923.9 | 7 | 0 | 9 |
| LLM only | 1.000 | 0.375 | 0.545 | 0.000 | 0.4 | 0.4 | 6 | 0 | 10 |
| LLM + RAG | 1.000 | 0.562 | 0.720 | 0.000 | 34.7 | 35.2 | 9 | 0 | 7 |
| LLM + RAG + Static | 1.000 | 0.688 | 0.815 | 0.000 | 980.3 | 995.0 | 11 | 0 | 5 |

### Recall by label source

| Configuration | Injected bugs (TP/11) | Injected recall | Hand-labelled (TP/5) | Hand-labelled recall |
|---|---:|---:|---:|---:|
| Static only | 7/11 | 0.636 | 0/5 | 0.000 |
| LLM only | 6/11 | 0.545 | 0/5 | 0.000 |
| LLM + RAG | 9/11 | 0.818 | 0/5 | 0.000 |
| LLM + RAG + Static | 11/11 | 1.000 | 0/5 | 0.000 |

### Validation and agent behaviour

| Configuration | Invalid schema | Out of scope | No evidence | Duplicates merged | Mean agent steps | Context requests |
|---|---:|---:|---:|---:|---:|---:|
| Static only | 0 | 0 | 0 | 0 | 0.00 | 0 |
| LLM only | 0 | 0 | 0 | 0 | 1.00 | 0 |
| LLM + RAG | 0 | 0 | 0 | 0 | 1.12 | 2 |
| LLM + RAG + Static | 0 | 0 | 0 | 5 | 1.12 | 2 |

## 3. Charts

![Precision, recall and F1 by configuration](charts/precision_recall.svg)

![False positives per pull request](charts/false_positives_per_pr.svg)

![Review latency by configuration](charts/latency.svg)

## 4. Failure analysis

### Static only (Ruff + Bandit)

**Missed findings (9):**
- `inj-task-01-e1` · bug/high · complete_task is called without the required task_id
- `inj-blog-04-e1` · bug/high · render_post options must be passed as keyword arguments
- `inj-shop-01-e1` · bug/high · calculate_total has no tax keyword argument
- `inj-shop-03-e1` · bug/medium · HTTP request has no timeout
- `real-blog-01-e1` · bug/medium · Off-by-one pagination skips the first page
- `real-blog-02-e1` · bug/medium · CSV rows are assembled without escaping
- `real-blog-03-e1` · security/high · Blocklist sanitizer can be bypassed
- `real-task-01-e1` · bug/medium · Filters are combined with OR and no-filter calls return nothing
- `real-shop-01-e1` · bug/medium · Dollars are compared with a cents threshold

**False positives:** none.

### LLM only

**Missed findings (10):**
- `inj-task-01-e1` · bug/high · complete_task is called without the required task_id
- `inj-task-03-e1` · bug/high · Python 2 raw_input is undefined in Python 3
- `inj-blog-04-e1` · bug/high · render_post options must be passed as keyword arguments
- `inj-shop-01-e1` · bug/high · calculate_total has no tax keyword argument
- `inj-shop-04-e1` · bug/high · customer_name is never defined
- `real-blog-01-e1` · bug/medium · Off-by-one pagination skips the first page
- `real-blog-02-e1` · bug/medium · CSV rows are assembled without escaping
- `real-blog-03-e1` · security/high · Blocklist sanitizer can be bypassed
- `real-task-01-e1` · bug/medium · Filters are combined with OR and no-filter calls return nothing
- `real-shop-01-e1` · bug/medium · Dollars are compared with a cents threshold

**False positives:** none.

### LLM + RAG

**Missed findings (7):**
- `inj-task-03-e1` · bug/high · Python 2 raw_input is undefined in Python 3
- `inj-shop-04-e1` · bug/high · customer_name is never defined
- `real-blog-01-e1` · bug/medium · Off-by-one pagination skips the first page
- `real-blog-02-e1` · bug/medium · CSV rows are assembled without escaping
- `real-blog-03-e1` · security/high · Blocklist sanitizer can be bypassed
- `real-task-01-e1` · bug/medium · Filters are combined with OR and no-filter calls return nothing
- `real-shop-01-e1` · bug/medium · Dollars are compared with a cents threshold

**False positives:** none.

### LLM + RAG + Static

**Missed findings (5):**
- `real-blog-01-e1` · bug/medium · Off-by-one pagination skips the first page
- `real-blog-02-e1` · bug/medium · CSV rows are assembled without escaping
- `real-blog-03-e1` · security/high · Blocklist sanitizer can be bypassed
- `real-task-01-e1` · bug/medium · Filters are combined with OR and no-filter calls return nothing
- `real-shop-01-e1` · bug/medium · Dollars are compared with a cents threshold

**False positives:** none.

### Interpretation

- The offline provider can only recognise patterns encoded in its rules (plus simple call-signature mismatches against retrieved definitions). Hand-labelled semantic and security defects (5 in this benchmark) are largely out of its reach; a capable LLM is needed to test whether those labels are reachable.
- Differences between configurations therefore measure the *harness wiring*: RAG lets the offline rule checker validate calls against retrieved definitions, and static signals add lint/security findings the rule provider does not cover.
- Duplicate comments from the LLM and static tools are merged, with the tool-grounded finding retained as the anchor. This prevents inflated false-positive counts and keeps evidence attached to one location.
- Static-only precision/recall reflects Ruff rule selection (`E4,E7,E9,F,B`) and Bandit skips (`B101,B110,B112,B113,B403,B404,B603,B607`) anchored to added lines only.

## 5. Limitations

- **Small, curated benchmark.** The 16 cases come from bundled miniature projects or hand-written feature PRs. They are not a random sample of real open-source pull requests, so absolute precision, recall and latency do not establish performance on large repositories.
- **Label subjectivity.** Each target issue is labelled by the project author; there is no multi-annotator agreement study. Matching requires the same category and a line within one line, so valid comments on a different category or distant line count as errors.
- **Latency variance.** Static analysis launches Ruff and Bandit subprocesses and latency depends on hardware, cold caches, provider network latency and model speed. The offline numbers are only a lower bound for network-backed LLMs.
- **Offline provider is not an LLM.** The checked-in offline report demonstrates reproducibility and harness correctness. Conclusions about LLM review quality require re-running the benchmark with Ollama or a hosted provider.
- **Scope and budgets.** Reviews are limited to Python files, the configured changed-file and repository-size caps, and at most three agent steps. Review comments are not executed against the code; evaluation compares against known labels.

## 6. Reproduce

```bash
# Offline, zero-dependency run used for this report
repopilot benchmark --dataset benchmarks/dataset.json --output reports --provider offline

# Real LLM run (local Ollama; model must be pulled first)
ollama pull qwen2.5-coder:7b
repopilot benchmark --dataset benchmarks/dataset.json --output reports-llm --provider ollama
```

Full per-case predictions, matches and timing data are in `benchmark_results.json` (total benchmark wall time: 31.2 s).
