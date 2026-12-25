from __future__ import annotations

import json

import httpx
import pytest

from repopilot.config import Settings
from repopilot.diff_parser import build_unified_diff, parse_unified_diff
from repopilot.llm import (
    ChatMessage,
    DecisionParseError,
    OllamaProvider,
    OpenAICompatibleProvider,
    ProviderError,
    ReviewTask,
    create_provider,
    extract_json_object,
    parse_decision,
)
from repopilot.llm.offline import OfflineProvider, _check_call_sites
from repopilot.models import ContextChunk, PullRequestDiff, ReviewConfig, stable_id

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_task(
    base: dict[str, str],
    head: dict[str, str],
    *,
    mode: str = "llm_only",
    context: list[ContextChunk] | None = None,
) -> ReviewTask:
    diff = parse_unified_diff(build_unified_diff(base, head))
    return ReviewTask(
        title="Test PR",
        description="",
        repo_full_name="acme/demo",
        diff=diff,
        config=ReviewConfig(mode=mode),  # type: ignore[arg-type]
        context=list(context or []),
    )


def make_context(
    file_path: str,
    qualname: str,
    source: str,
    *,
    chunk_type: str = "function",
    name: str | None = None,
) -> ContextChunk:
    lines = source.rstrip("\n").splitlines()
    return ContextChunk(
        id=stable_id(file_path, qualname, source),
        file_path=file_path,
        name=name or qualname.split(".")[-1],
        qualname=qualname,
        chunk_type=chunk_type,  # type: ignore[arg-type]
        start_line=1,
        end_line=len(lines),
        source=source.rstrip("\n"),
        score=0.9,
        rank=1,
    )


# ---------------------------------------------------------------------------
# Decision parsing
# ---------------------------------------------------------------------------


def test_extract_json_object_handles_fences_prose_and_invalid_input():
    assert extract_json_object('```json\n{"action": "final"}\n```') == {"action": "final"}
    assert extract_json_object('Sure, here is the result:\n{"action": "final", "comments": []}\nThanks') == {
        "action": "final",
        "comments": [],
    }
    assert extract_json_object('{"nested": {"a": 1}} trailing') == {"nested": {"a": 1}}
    for bad in ["", "   ", "not json at all", "[1, 2, 3]", "prefix {broken} suffix"]:
        with pytest.raises(DecisionParseError):
            extract_json_object(bad)
    with pytest.raises(DecisionParseError):
        extract_json_object(None)  # type: ignore[arg-type]


def test_parse_decision_request_context_aliases_and_validation():
    decision = parse_decision('{"action": "request_context", "query": "  def add_note  "}')
    assert decision.action == "request_context"
    assert decision.query == "def add_note"

    # Missing action but a query means the model wants more context.
    inferred = parse_decision('{"query": "signature of save"}')
    assert inferred.action == "request_context" and inferred.query == "signature of save"

    # Tool-style payloads with a nested "arguments" object are accepted.
    tool = parse_decision('{"action": "tool", "arguments": {"query": "load notes"}}')
    assert tool.action == "request_context" and tool.query == "load notes"

    for bad in [
        '{"action": "request_context"}',
        '{"action": "request_context", "query": "   "}',
        '{"action": "request_context", "query": 42}',
    ]:
        with pytest.raises(DecisionParseError):
            parse_decision(bad)

    exploded = parse_decision('{"action": "request_context", "query": "' + "x" * 2000 + '"}')
    assert len(exploded.query or "") == 1000


def test_parse_decision_final_shapes():
    final = parse_decision('{"action": "final", "comments": [{"title": "x"}], "rationale": "done"}')
    assert final.action == "final"
    assert final.comments == [{"title": "x"}]
    assert final.rationale == "done"

    single = parse_decision('{"action": "final", "comments": {"title": "only one"}}')
    assert single.comments == [{"title": "only one"}]

    assert parse_decision('{"action":"final","comments":null}').comments == []
    assert parse_decision('{"comments": []}').action == "final"
    assert parse_decision('{"action": "finish", "comments": []}').action == "final"

    with pytest.raises(DecisionParseError):
        parse_decision('{"action": "delete_everything"}')


# ---------------------------------------------------------------------------
# Offline provider
# ---------------------------------------------------------------------------

PATTERN_SOURCE = '''\
def bad(items, defaults=[]):
    try:
        eval(user_input)
    except:
        pass
    query = f"SELECT * FROM t WHERE id={user_id}"
    API_TOKEN = "sk_live_1234567890abcdef"
    subprocess.run(cmd, shell=True)
    data = pickle.loads(blob)
    response = requests.get(url)
    token = random.choice(items)
'''


def test_offline_provider_flags_added_line_patterns():
    task = make_task({}, {"app/patterns.py": PATTERN_SOURCE}, mode="llm_only")
    raw = OfflineProvider().complete([], task, step=1, must_final=True)
    decision = parse_decision(raw)
    assert decision.action == "final"
    by_line = {}
    for comment in decision.comments:
        by_line.setdefault(comment["line"], []).append(comment)

    expected_lines = {1, 3, 4, 6, 7, 8, 9, 10, 11}
    assert set(by_line) == expected_lines
    assert len(decision.comments) == 9

    mutable = by_line[1][0]
    assert mutable["category"] == "bug" and mutable["severity"] == "medium"
    assert "Mutable default" in mutable["title"]

    assert by_line[3][0]["category"] == "security"
    assert "eval" in by_line[3][0]["title"]
    assert by_line[4][0]["category"] == "bug"
    assert "Bare except" in by_line[4][0]["title"]

    sql = by_line[6][0]
    assert sql["category"] == "security" and "SQL" in sql["title"]
    token = by_line[7][0]
    assert token["category"] == "security" and "Hardcoded credential" in token["title"]
    assert "API_TOKEN" in token["title"]

    shell = by_line[8][0]
    assert shell["category"] == "security" and "shell=True" in shell["title"]
    deserialize = by_line[9][0]
    assert deserialize["category"] == "security" and "pickle" in deserialize["title"]
    timeout = by_line[10][0]
    assert timeout["category"] == "bug" and "timeout" in timeout["title"]
    weak_random = by_line[11][0]
    assert weak_random["category"] == "security" and "PRNG" in weak_random["title"]

    for comment in decision.comments:
        assert comment["evidence"], "every offline finding must carry evidence"
        assert comment["file_path"] == "app/patterns.py"
        assert 0.0 < comment["confidence"] <= 1.0
        assert comment["suggestion"]


def test_offline_provider_skips_comments_tests_placeholders_and_clean_lines():
    source = '''\
# API_TOKEN = "sk_live_1234567890abcdef"
PASSWORD = "changeme"
token = "short"
API_KEY = "your-api-key-here"
request = requests.get(url, timeout=5)
yaml.safe_load(stream)
only_safe_calls = True
'''
    task = make_task({}, {"app/clean.py": source}, mode="llm_only")
    decision = parse_decision(OfflineProvider().complete([], task, step=1, must_final=True))
    assert decision.comments == []

    tests_task = make_task({}, {"tests/test_patterns.py": "def test_x():\n    eval(user_input)\n"}, mode="llm_only")
    assert parse_decision(OfflineProvider().complete([], tests_task, step=1, must_final=True)).comments == []


def test_offline_provider_ignores_deleted_and_unchanged_lines():
    base = {"app/mod.py": "API_TOKEN = 'sk_live_base123456789'\n\n\ndef keep():\n    return 1\n"}
    head = {"app/mod.py": "API_TOKEN = 'sk_live_base123456789'\n\n\ndef keep():\n    return 2\n"}
    task = make_task(base, head, mode="llm_only")
    decision = parse_decision(OfflineProvider().complete([], task, step=1, must_final=True))
    assert decision.comments == []


def test_offline_provider_does_not_request_context_without_rag() -> None:
    context = [make_context("pkg/service.py", "create_note", "def create_note(store, title):\n    return None\n")]
    task = make_task(
        {},
        {"app/caller.py": "def run(store):\n    return create_note(store, unknown_kw=1)\n"},
        mode="llm_only",
        context=context,
    )
    # In llm_only mode the signature checker is not consulted at all, and the
    # provider must answer with a final response even on early steps.
    raw = OfflineProvider().complete([], task, step=1, must_final=False)
    decision = parse_decision(raw)
    assert decision.action == "final" and decision.comments == []


# ---------------------------------------------------------------------------
# RAG call-signature checker
# ---------------------------------------------------------------------------

CREATE_NOTE_DEF = "def create_note(store, title, body, *, pinned=False):\n    return None\n"
MISSING_HELPER_DEF = "def missing_helper(value, flag=False):\n    return value\n"
CALLER_SOURCE = '''\
from pkg.service import create_note


def duplicate_note(store):
    create_note(store, "t", "b", source="import")
    return missing_helper()
'''


def test_signature_checker_detects_bad_calls_and_requests_missing_definitions():
    create_chunk = make_context("pkg/service.py", "create_note", CREATE_NOTE_DEF)
    task = make_task(
        {},
        {"app/caller.py": CALLER_SOURCE},
        mode="llm_rag",
        context=[create_chunk],
    )
    provider = OfflineProvider()

    first = parse_decision(provider.complete([], task, step=1, must_final=False))
    assert first.action == "request_context"
    assert "missing_helper" in (first.query or "")
    # Already-requested names are not requested a second time.
    task.context_requests.append(first.query or "")
    again = parse_decision(provider.complete([], task, step=2, must_final=False))
    assert again.action == "final"

    # Once the missing definition is retrieved, both bad calls are reported.
    task.context.append(make_context("app/caller.py", "missing_helper", MISSING_HELPER_DEF))
    final = parse_decision(provider.complete([], task, step=3, must_final=True))
    assert final.action == "final"
    titles = {comment["title"] for comment in final.comments}
    assert any("create_note()" in title and "unexpected keyword argument 'source'" in title for title in titles)
    assert any("missing_helper()" in title and "missing required argument 'value'" in title for title in titles)
    for comment in final.comments:
        assert comment["category"] == "bug" and comment["severity"] == "high"
        assert comment["line"] in {5, 6}
        assert any("Definition" in item for item in comment["evidence"])


def test_signature_checker_handles_bound_methods_and_valid_calls():
    base = {
        "pkg/storage.py": "class NoteStore:\n    def add_note(self, title, body, pinned=False):\n        return None\n"
    }
    head = {
        "pkg/storage.py": (
            "class NoteStore:\n"
            "    def add_note(self, title, body, pinned=False):\n"
            "        return None\n"
            "\n"
            "    def duplicate(self, title, body):\n"
            "        ok = self.add_note(title, body, pinned=True)\n"
            "        bad = self.add_note(title)\n"
            "        return ok, bad\n"
        )
    }
    context = [
        make_context(
            "pkg/storage.py",
            "NoteStore.add_note",
            "def add_note(self, title, body, pinned=False):\n        return None\n",
            chunk_type="method",
        )
    ]
    task = make_task(base, head, mode="llm_rag", context=context)
    comments, unresolved = _check_call_sites(task)
    assert unresolved == []
    assert len(comments) == 1
    bad = comments[0]
    assert bad["line"] == 7
    assert "add_note()" in bad["title"] and "missing required argument 'body'" in bad["title"]
    assert "NoteStore.add_note" in bad["body"]


def test_signature_checker_ignores_starred_and_double_star_calls():
    task = make_task(
        {},
        {
            "app/caller.py": (
                "def run(store, args, kwargs):\n"
                "    create_note(*args)\n"
                "    create_note(**kwargs)\n"
                "    create_note(store, 't', 'b', pinned=True)\n"
            )
        },
        mode="llm_rag",
        context=[make_context("pkg/service.py", "create_note", CREATE_NOTE_DEF)],
    )
    comments, unresolved = _check_call_sites(task)
    assert comments == []
    assert unresolved == []


# ---------------------------------------------------------------------------
# Provider factory and HTTP providers
# ---------------------------------------------------------------------------


def test_create_provider_selection(tmp_path):
    settings = Settings(data_dir=tmp_path, openai_api_key="", llm_model="qwen2.5-coder:7b")
    assert isinstance(create_provider("offline", settings), OfflineProvider)
    ollama = create_provider("ollama", settings)
    assert isinstance(ollama, OllamaProvider) and ollama.model == "qwen2.5-coder:7b"
    with pytest.raises(ValueError, match="REPOPILOT_OPENAI_API_KEY"):
        create_provider("openai", settings)
    with pytest.raises(ValueError, match="Unknown LLM provider"):
        create_provider("mystery", settings)

    configured = Settings(data_dir=tmp_path, openai_api_key="sk-test", llm_model="qwen2.5-coder:7b")
    hosted = create_provider("hosted", configured)
    assert isinstance(hosted, OpenAICompatibleProvider)
    # The Ollama-style default model is swapped for a hosted identifier.
    assert hosted.model == "gpt-4o-mini"


def _ollama_client(handler) -> OllamaProvider:
    return OllamaProvider(
        base_url="http://ollama.test",
        model="qwen-test",
        timeout=5.0,
        transport=httpx.MockTransport(handler),
    )


def test_ollama_provider_sends_chat_payload_and_returns_content():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200, json={"message": {"role": "assistant", "content": '{"action":"final","comments":[]}'}}
        )

    provider = _ollama_client(handler)
    task = make_task({}, {"a.py": "x = 1\n"})
    content = provider.complete(
        [ChatMessage(role="system", content="sys"), ChatMessage(role="user", content="hi")],
        task,
        step=1,
        must_final=True,
    )
    assert parse_decision(content).action == "final"
    assert captured["url"] == "http://ollama.test/api/chat"
    assert captured["payload"]["model"] == "qwen-test"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["format"] == "json"
    assert captured["payload"]["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]


def test_ollama_provider_errors_become_provider_error():
    task = make_task({}, {"a.py": "x = 1\n"})
    messages = [ChatMessage(role="user", content="hi")]

    with pytest.raises(ProviderError, match="HTTP 500"):
        _ollama_client(lambda request: httpx.Response(500, text="boom")).complete(
            messages, task, step=1, must_final=True
        )
    with pytest.raises(ProviderError, match="non-JSON"):
        _ollama_client(lambda request: httpx.Response(200, text="<html>")).complete(
            messages, task, step=1, must_final=True
        )
    with pytest.raises(ProviderError, match="empty response"):
        _ollama_client(lambda request: httpx.Response(200, json={"message": {"content": "  "}})).complete(
            messages, task, step=1, must_final=True
        )

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(ProviderError, match="Could not reach Ollama"):
        _ollama_client(boom).complete(messages, task, step=1, must_final=True)


def test_openai_provider_retries_without_response_format():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append({"payload": payload, "auth": request.headers.get("authorization"), "url": str(request.url)})
        if "response_format" in payload:
            return httpx.Response(400, text="response_format is not supported by this model")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"action":"final","comments":[]}'}}]},
        )

    provider = OpenAICompatibleProvider(
        api_key="sk-test",
        model="small-model",
        base_url="https://llm.test/v1",
        timeout=5.0,
        transport=httpx.MockTransport(handler),
    )
    task = make_task({}, {"a.py": "x = 1\n"})
    content = provider.complete([ChatMessage(role="user", content="hi")], task, step=1, must_final=True)
    assert parse_decision(content).action == "final"
    assert len(calls) == 2
    assert calls[0]["url"] == "https://llm.test/v1/chat/completions"
    assert calls[0]["auth"] == "Bearer sk-test"
    assert calls[0]["payload"]["response_format"] == {"type": "json_object"}
    assert "response_format" not in calls[1]["payload"]
    assert calls[0]["payload"]["model"] == "small-model"


def test_openai_provider_response_errors():
    task = make_task({}, {"a.py": "x = 1\n"})
    messages = [ChatMessage(role="user", content="hi")]

    def provider(handler):
        return OpenAICompatibleProvider(
            api_key="sk-test", model="m", base_url="https://llm.test/v1", transport=httpx.MockTransport(handler)
        )

    with pytest.raises(ProviderError, match="HTTP 401"):
        provider(lambda request: httpx.Response(401, text="bad key")).complete(
            messages, task, step=1, must_final=True
        )
    with pytest.raises(ProviderError, match="non-JSON"):
        provider(lambda request: httpx.Response(200, text="oops")).complete(
            messages, task, step=1, must_final=True
        )
    with pytest.raises(ProviderError, match="missing choices"):
        provider(lambda request: httpx.Response(200, json={"choices": []})).complete(
            messages, task, step=1, must_final=True
        )
    with pytest.raises(ProviderError, match="empty response"):
        provider(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
        ).complete(messages, task, step=1, must_final=True)


def test_offline_provider_models_demo_diff_without_llm():
    # Direct sanity check that OfflineProvider completes even when the diff is
    # empty and no context is provided.
    task = ReviewTask(
        title="Empty",
        description="",
        repo_full_name="acme/demo",
        diff=PullRequestDiff(),
        config=ReviewConfig(mode="llm_rag_static"),
    )
    decision = parse_decision(OfflineProvider().complete([], task, step=1, must_final=True))
    assert decision.action == "final" and decision.comments == []
