# LLM providers and the review agent protocol

RepoPilot talks to language models through one small interface
(`repopilot.llm.base.LLMProvider`):

```python
class LLMProvider(ABC):
    name: str
    model: str | None

    def complete(
        self,
        messages: list[ChatMessage],
        task: ReviewTask,
        *,
        step: int,
        must_final: bool,
    ) -> str: ...
```

`complete` returns the raw text of one model reply; RepoPilot parses it as an
agent decision. `task` carries the structured view (`title`, `description`,
`repo_full_name`, `diff`, `config`, `static_findings`, retrieved `context`,
previous `context_requests`). Most providers only need `messages`; the offline
provider uses `task` directly.

## Providers

| Provider | `name` / `model` | Endpoint | Notes |
|---|---|---|---|
| **Offline** (default) | `offline` / `rules-v1` | none | Deterministic pattern rules + call-signature checking. **Not a language model.** No downloads, keys or network. |
| **Ollama** | `ollama` / configured model (default `qwen2.5-coder:7b`) | `POST {base}/api/chat` | Sends `stream: false`, `format: "json"`, `options: {temperature: 0.1, num_ctx: 8192}`. Accepts `message.content` (or legacy `response`). |
| **OpenAI-compatible** | `openai` / configured model | `POST {base}/chat/completions` | Sends `temperature: 0.1` and `response_format: {"type": "json_object"}`. If an endpoint returns HTTP 400/404/422 mentioning `response_format`, the call is retried once without it. Works with hosted OpenAI-style APIs and self-hosted gateways (vLLM, LiteLLM, etc.). |

Select with `REPOPILOT_LLM_PROVIDER` or `--provider`. `create_provider` also
accepts aliases (`heuristic`, `none` → offline; `openai_compatible`, `hosted` →
openai). Unknown names raise `ValueError`.

Model defaults: `REPOPILOT_LLM_MODEL` defaults to `qwen2.5-coder:7b`. For the
`openai` provider that exact default is mapped to `gpt-4o-mini`; any other model
name is sent verbatim, so set `REPOPILOT_LLM_MODEL` explicitly when using a
different hosted or local model.

### Ollama

```bash
ollama serve                 # if not already running as a service
ollama pull qwen2.5-coder:7b # or another coding model that fits your machine
export REPOPILOT_LLM_PROVIDER=ollama
export REPOPILOT_OLLAMA_BASE_URL=http://localhost:11434
repopilot demo --mode llm_rag_static
```

Ollama responses are checked for HTTP errors, non-JSON bodies, missing content
and empty content; each becomes `ProviderError` with a short diagnostic.

### OpenAI-compatible endpoints

```bash
export REPOPILOT_LLM_PROVIDER=openai
export REPOPILOT_OPENAI_API_KEY=sk-...
export REPOPILOT_OPENAI_BASE_URL=https://api.openai.com/v1
export REPOPILOT_LLM_MODEL=gpt-4o-mini
repopilot demo --mode llm_rag_static
```

Notes:

- The API key is sent as `Authorization: Bearer <key>`. It is never logged.
- For gateways that require extra headers, construct `OpenAICompatibleProvider`
  directly in Python with `extra_headers={...}` or front the gateway with a
  proxy.
- `create_provider("openai", settings)` raises `ValueError` when
  `REPOPILOT_OPENAI_API_KEY` is empty.
- `REPOPILOT_OPENAI_BASE_URL` may point at any compatible `/v1` base URL,
  including self-hosted or regional endpoints.

## The bounded agent protocol

The reviewer sends a system message and a user prompt containing:

1. PR title, description and repository name.
2. Mode label and whether RAG is enabled.
3. The step budget ("at most 3 model steps; earlier steps may request context,
   the last step must be final").
4. Static analysis findings (when the mode enables them) — already included in
   the final review, so the model is asked not to duplicate them as separate
   comments; they may be cited as evidence.
5. Retrieved repository context chunks `[C1]`, `[C2]`, … with file path, line
   range, chunk type, qualified name, similarity score, docstring and code.
6. The PR diff with **new-file line numbers** on added/context lines.
7. A reminder of the required JSON.

The model must answer with exactly one JSON object:

```json
{"action": "request_context", "query": "definition of calculate_total"}
```

or

```json
{
  "action": "final",
  "comments": [
    {
      "file_path": "pkg/orders.py",
      "line": 42,
      "end_line": null,
      "severity": "high",
      "category": "bug",
      "title": "Pass tax as a keyword argument",
      "body": "Why it is wrong and how it manifests.",
      "suggestion": "Smallest correct change.",
      "evidence": ["pkg/orders.py:42 calls calculate_total(subtotal, 0.08)"],
      "confidence": 0.87
    }
  ]
}
```

### Parsing tolerance

`parse_decision` / `extract_json_object`:

- Accepts raw JSON, JSON inside a Markdown code fence, or the first decodable
  JSON object embedded in surrounding text.
- Normalises action aliases: `request_context`, `request`, `retrieve`,
  `retrieve_context`, `context`, `tool`; and `final`, `finalize`, `answer`,
  `review`, `finish`.
- Infers the action when omitted: a `query` without `comments` means
  `request_context`; presence of `comments` means `final`.
- Accepts `query`/`request`/`arguments` (string or `{"query"|"question": ...}`)
  for context requests, trimmed to 1000 characters.
- Accepts a single comment object or `null` for `comments`.
- Anything else raises `DecisionParseError`; the reviewer records an
  `invalid_response` step and stops the loop (the review still completes using
  static findings and any comments already produced — none for a parse failure).

### Loop mechanics and limits

- `max_steps` is clamped to **1–3** in `ReviewConfig`, the API request models,
  `ReviewService`, `review_github_pull` and the CLI. `MAX_AGENT_STEPS = 3`.
- A `request_context` decision is honoured only when `step < max_steps` and the
  mode has RAG (`llm_rag`, `llm_rag_static`). The query is embedded, and the
  top `rag_followup_top_k` chunks excluding changed chunks and chunks already in
  context are appended. The assistant reply and a user message with the new
  chunks (`### Context response for query: …`) are added to the conversation.
- Otherwise:
  - RAG disabled → step recorded as `no_action` with error "RAG is disabled…",
    `stopped_reason = "context_unavailable"`;
  - final step → step recorded as `no_action` with error "final step…",
    `stopped_reason = "step_budget_exhausted"`.
- On every call the provider receives `must_final=True` on the final step or
  whenever RAG is disabled. The system/user prompts repeat the constraint.
- After the loop, raw comments (from a `final` decision only) pass through
  validation; a provider failure or parse error leaves raw comments empty.

### Failure semantics

| Failure | Where recorded | Review outcome |
|---|---|---|
| Connection error, timeout, HTTP ≥ 400, non-JSON body, missing/empty content | `ProviderError` → `agent.steps[-1].action == "invalid_response"`, `.error` set, `stopped_reason = "provider_error"` | `ReviewResult` returned with static findings only (if enabled). Web API returns 502 for `ProviderError` raised outside the engine; demo/PR review inside the engine surfaces the trace. |
| Invalid JSON / unknown action / empty query | `invalid_response` step, `stopped_reason = "invalid_response"` | Same as above. |
| Context requested when unavailable | `no_action` step, `stopped_reason = "context_unavailable"` | Normal result with whatever the model produced previously (usually no comments). |
| Context requested on the last step | `no_action` step, `stopped_reason = "step_budget_exhausted"` | Normal result. |

The benchmark converts any `provider_error` in an LLM-enabled configuration
into a hard error (`BenchmarkError`), so a broken endpoint cannot quietly look
like a weak model.

## The offline provider (deterministic rules)

`OfflineProvider` exists so the application, dashboard, CLI and evaluation
harness run with zero credentials. It is explicitly **not an LLM** and its
number `rules-v1` is shown in reports.

What it does:

1. **Line patterns on added lines of non-test Python files.** It looks for:
   - bare `except:`;
   - mutable default arguments (`=[]`, `={}`, `=set()`);
   - `eval(` / `exec(`;
   - SQL built with f-strings or `%`/concatenation and passed to `execute`/`executemany`;
   - hardcoded credentials assigned to names matching `password|secret|api_key|token|…`
     (placeholder-like values are skipped);
   - `os.system(...)` and `subprocess` calls with `shell=True`;
   - `pickle`/`marshal`/`dill`/`cProfile` load/loads;
   - `yaml.load(...)` without `SafeLoader`/`safe_load`;
   - `requests`/`httpx` calls without a `timeout=`;
   - `random.*` used for security-sensitive names.
3. **Call-signature checking using retrieved definitions.** For unbound calls in
   added lines, it matches the callee name against function chunks in
   `task.context`; for `self.method(...)` / `cls.method(...)` it matches method
   chunks in the same file. It parses call arguments with `ast` (skipping
   calls with `*args`/`**kwargs` spreads) and checks too many positional args,
   unexpected keyword arguments, duplicate keyword/positional arguments and
   missing required arguments. When an unbound callee is unresolved and steps
   remain, it emits `{"action": "request_context", "query": "def <name> …"}` up
   to its budget; retrieved definitions then let it validate the call. This is
   how `llm_rag` scores higher than `llm_only` in the offline benchmark.
4. It deliberately skips test files (`tests/`, `test_*.py`, `*_test.py`,
   `conftest.py`) for line-pattern noise and returns a deterministic JSON
   decision on every step (`final` immediately if there is nothing to look up).

Limitations: it only finds patterns encoded in its rules; it does not
understand arbitrary semantics, data flow or architecture. The five
hand-labelled semantic/security cases in the benchmark are not detected by it.

## Adding another provider

Implement `LLMProvider` in `repopilot/llm/`, return a string containing the JSON
decision from `complete`, and register it in `repopilot/llm/__init__.py`
`create_provider`. Keep provider-specific retries/timeouts inside `complete`
and translate transport failures to `ProviderError`. No changes to the
reviewer are needed. Tests can inject a fake provider or use
`httpx.MockTransport` like `tests/test_llm.py`.
