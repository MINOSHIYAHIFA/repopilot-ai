"""Deterministic offline reviewer used for zero-configuration demos and tests.

This is intentionally *not* a language model. It applies transparent pattern
rules to added lines and can check call sites against function definitions in
retrieved context. Benchmark reports label it as the ``offline`` provider so its
numbers are never mistaken for LLM results.
"""

from __future__ import annotations

import ast
import builtins
import json
import keyword
import re
import textwrap
from dataclasses import dataclass
from typing import Any

from ..models import ContextChunk, PullRequestDiff
from .base import ChatMessage, LLMProvider, ReviewTask

# ---------------------------------------------------------------------------
# Patterns for added lines
# ---------------------------------------------------------------------------

_ASSIGN_STRING_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+)?=\s*(['\"])([^'\"]{4,})\2\s*(?:#.*)?$")
_CREDENTIAL_NAME_RE = re.compile(
    r"(?i)(password|passwd|secret|api_?key|token|access_?key|private_?key|credential)"
)
_EVAL_RE = re.compile(r"(?<![\w.])(eval|exec)\s*\(")
_SQL_FSTRING_ASSIGN_RE = re.compile(r"(?i)\b(?:sql|query|statement)\s*=\s*f(?:'''|\"\"\"|'|\")")
_SQL_FSTRING_EXEC_RE = re.compile(r"(?i)\.(?:execute|executemany|raw)\s*\(\s*f(?:'''|\"\"\"|'|\")")
_SQL_CONCAT_ASSIGN_RE = re.compile(
    r"(?i)\b(?:sql|query|statement)\s*=\s*.*\b(?:select|insert|update|delete)\b.*(?:\+|%\s*\(|\bformat\s*\()"
)
_SQL_CONCAT_EXEC_RE = re.compile(
    r"(?i)\.(?:execute|executemany)\s*\([^)]*\b(?:select|insert|update|delete)\b[^)]*(?:\+|%\s*\(|\bformat\s*\()"
)
_SQL_KEYWORD_RE = re.compile(r"(?i)\b(?:select|insert|update|delete)\b")
_SHELL_TRUE_RE = re.compile(r"\bshell\s*=\s*True\b")
_OS_SYSTEM_RE = re.compile(r"\bos\.system\s*\(")
_UNSAFE_DESERIALIZE_RE = re.compile(r"\b(pickle|_pickle|dill|marshal|cProfile)\s*\.\s*(loads?|load)\s*\(")
_YAML_LOAD_RE = re.compile(r"\byaml\.load\s*\(")
_HTTP_CALL_RE = re.compile(
    r"\b(?:requests|httpx)\.(?:get|post|put|patch|delete|head|options|request)\s*\(([^()]*)\)"
)
_TIMEOUT_RE = re.compile(r"\btimeout\s*=")
_BARE_EXCEPT_RE = re.compile(r"^\s*except\s*:\s*(?:#.*)?$")
_MUTABLE_DEFAULT_RE = re.compile(
    r"^\s*(?:async\s+)?def\s+[A-Za-z_]\w*\s*\([^)]*=\s*(?:\[\]|\{\}|set\(\))\s*(?:[,)]|$)"
)
_RANDOM_CALL_RE = re.compile(r"\brandom\.(?:choice|choices|randint|randrange|random|sample|shuffle)\s*\(")
_SECURITY_VALUE_RE = re.compile(r"(?i)\b(?:token|secret|password|passwd|nonce|salt|otp|api_?key|session_?id)\b")

_PLACEHOLDER_VALUES = {
    "changeme",
    "change-me",
    "change_me",
    "example",
    "dummy",
    "placeholder",
    "password",
    "secret",
    "none",
    "null",
    "test",
    "testing",
    "development",
    "dev",
    "local",
}

_BARE_CALL_RE = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\s*\(([^()]*)\)")
_BOUND_CALL_RE = re.compile(r"\b(self|cls)\.([A-Za-z_]\w*)\s*\(([^()]*)\)")

_BUILTIN_NAMES: set[str] = set(dir(builtins)) | set(keyword.kwlist)
_COMMON_NON_REPO_CALLS = {
    "main",
    "setup",
    "teardown",
    "run",
    "init",
    "app",
    "fixture",
    "raises",
    "approx",
    "parametrize",
    "mark",
    "depends",
    "getLogger",
}


def _comment(
    *,
    file_path: str,
    line: int,
    severity: str,
    category: str,
    title: str,
    body: str,
    suggestion: str,
    evidence: list[str],
    confidence: float,
) -> dict[str, Any]:
    return {
        "file_path": file_path,
        "line": line,
        "end_line": None,
        "severity": severity,
        "category": category,
        "title": title[:180],
        "body": body,
        "suggestion": suggestion,
        "evidence": evidence,
        "confidence": confidence,
    }


def _is_test_file(path: str) -> bool:
    parts = [part.lower() for part in path.split("/")]
    if any(part in {"tests", "test", "testing"} for part in parts[:-1]):
        return True
    filename = parts[-1] if parts else ""
    return filename.startswith("test_") or filename.endswith("_test.py") or filename == "conftest.py"


def _line_patterns(file_path: str, line: int, raw: str) -> list[dict[str, Any]]:
    stripped = raw.strip()
    findings: list[dict[str, Any]] = []
    if not stripped or stripped.startswith("#"):
        return findings

    # Bare except -----------------------------------------------------------
    if _BARE_EXCEPT_RE.match(raw):
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="medium",
                category="bug",
                title="Bare except hides failures and interrupts",
                body=(
                    "A bare `except:` catches every exception, including `KeyboardInterrupt` and "
                    "`SystemExit`, and silently swallows unrelated bugs such as typos or `NameError`."
                ),
                suggestion=(
                    "Catch the specific exception you can handle (for example `except ValueError:`) "
                    "and let unexpected failures propagate."
                ),
                evidence=[f"{file_path}:{line} uses a bare except clause"],
                confidence=0.9,
            )
        )

    # Mutable default arguments --------------------------------------------
    if _MUTABLE_DEFAULT_RE.match(raw):
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="medium",
                category="bug",
                title="Mutable default argument is shared between calls",
                body=(
                    "The default list/dict/set is created once at function definition time, so "
                    "mutations leak into later calls that rely on the default."
                ),
                suggestion=(
                    "Default the parameter to `None` and create a fresh container inside the "
                    "function body."
                ),
                evidence=[f"{file_path}:{line} declares a mutable default value"],
                confidence=0.9,
            )
        )

    # eval / exec -----------------------------------------------------------
    for match in _EVAL_RE.finditer(raw):
        func = match.group(1)
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="high",
                category="security",
                title=f"Use of `{func}()` executes dynamic code",
                body=(
                    f"`{func}()` evaluates arbitrary Python code. If any part of the input is "
                    "attacker-influenced this becomes remote code execution; restricted globals "
                    "are not a reliable sandbox."
                ),
                suggestion="Replace dynamic evaluation with explicit parsing or a fixed dispatch table.",
                evidence=[f"{file_path}:{line} calls {func}() on dynamic input"],
                confidence=0.86,
            )
        )

    # SQL built with interpolation -----------------------------------------
    if _SQL_KEYWORD_RE.search(raw) and (
        _SQL_FSTRING_ASSIGN_RE.search(raw)
        or _SQL_FSTRING_EXEC_RE.search(raw)
        or _SQL_CONCAT_ASSIGN_RE.search(raw)
        or _SQL_CONCAT_EXEC_RE.search(raw)
    ):
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="high",
                category="security",
                title="SQL statement is built with string interpolation",
                body=(
                    "Values interpolated into the SQL text can change the query structure, "
                    "allowing SQL injection when they originate from user input."
                ),
                suggestion="Use a parameterised query: pass placeholders in the SQL string and bind values separately.",
                evidence=[f"{file_path}:{line} interpolates values into a SQL statement"],
                confidence=0.88,
            )
        )

    # Hardcoded credentials --------------------------------------------------
    assignment = _ASSIGN_STRING_RE.match(raw)
    if assignment is not None:
        variable, value = assignment.group(1), assignment.group(3)
        lowered = value.strip().lower()
        looks_placeholder = (
            len(value.strip()) < 6
            or lowered in _PLACEHOLDER_VALUES
            or lowered.startswith(("<", "{", "$", "your", "xxx", "***"))
            or "example" in lowered
            or "changeme" in lowered
            or "placeholder" in lowered
        )
        if _CREDENTIAL_NAME_RE.search(variable) and not looks_placeholder:
            findings.append(
                _comment(
                    file_path=file_path,
                    line=line,
                    severity="high",
                    category="security",
                    title=f"Hardcoded credential assigned to `{variable}`",
                    body=(
                        f"`{variable}` is assigned a literal secret in source control. Anyone with "
                        "repository access can read and reuse it, and rotation requires a code change."
                    ),
                    suggestion="Load the value from an environment variable or secret manager and rotate the exposed credential.",
                    evidence=[f"{file_path}:{line} assigns a string literal to {variable}"],
                    confidence=0.88,
                )
            )

    # Command execution -----------------------------------------------------
    if _OS_SYSTEM_RE.search(raw):
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="high",
                category="security",
                title="`os.system()` runs a shell command",
                body=(
                    "`os.system()` invokes the system shell. Input containing shell metacharacters "
                    "can execute arbitrary commands and the call has no safe argument boundary."
                ),
                suggestion="Use `subprocess.run()` with an argument list and `shell=False`.",
                evidence=[f"{file_path}:{line} calls os.system()"],
                confidence=0.87,
            )
        )

    if _SHELL_TRUE_RE.search(raw) and not stripped.startswith("def "):
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="high",
                category="security",
                title="Subprocess call uses `shell=True`",
                body=(
                    "When `shell=True`, the command string is interpreted by the shell. Any "
                    "interpolated value can inject extra commands or arguments."
                ),
                suggestion="Pass the program and its arguments as a list to `subprocess.run(..., shell=False)`.",
                evidence=[f"{file_path}:{line} passes shell=True to a subprocess call"],
                confidence=0.87,
            )
        )

    # Unsafe deserialization -------------------------------------------------
    deserialize = _UNSAFE_DESERIALIZE_RE.search(raw)
    if deserialize:
        module, method = deserialize.group(1), deserialize.group(2)
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="high",
                category="security",
                title=f"Unsafe deserialization with `{module}.{method}()`",
                body=(
                    f"Loading data with `{module}.{method}()` can construct arbitrary objects; a "
                    "crafted payload may execute code during deserialization."
                ),
                suggestion="Use a data-only format such as JSON, or authenticate and strictly validate the serialized payload.",
                evidence=[f"{file_path}:{line} calls {module}.{method}()"],
                confidence=0.88,
            )
        )

    if _YAML_LOAD_RE.search(raw) and "SafeLoader" not in raw and "safe_load" not in raw:
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="high",
                category="security",
                title="`yaml.load()` is called without a safe loader",
                body="The default YAML loader can construct arbitrary Python objects from untrusted documents.",
                suggestion="Use `yaml.safe_load()` or pass `Loader=yaml.SafeLoader`.",
                evidence=[f"{file_path}:{line} calls yaml.load() without SafeLoader"],
                confidence=0.86,
            )
        )

    # HTTP calls without a timeout ------------------------------------------
    for match in _HTTP_CALL_RE.finditer(raw):
        arguments = match.group(1)
        if not _TIMEOUT_RE.search(arguments):
            findings.append(
                _comment(
                    file_path=file_path,
                    line=line,
                    severity="medium",
                    category="bug",
                    title="HTTP request has no timeout",
                    body=(
                        "A synchronous `requests`/`httpx` call without `timeout` can block a "
                        "worker forever when the remote service is slow or unreachable."
                    ),
                    suggestion="Pass an explicit timeout, for example `timeout=10` (or a `(connect, read)` tuple).",
                    evidence=[f"{file_path}:{line} performs an HTTP request without a timeout argument"],
                    confidence=0.8,
                )
            )

    # Insecure randomness for security-sensitive values ---------------------
    if _RANDOM_CALL_RE.search(raw) and _SECURITY_VALUE_RE.search(raw):
        findings.append(
            _comment(
                file_path=file_path,
                line=line,
                severity="medium",
                category="security",
                title="Non-cryptographic PRNG used for a security value",
                body="The `random` module is predictable and must not generate tokens, secrets, salts or session identifiers.",
                suggestion="Use the `secrets` module (for example `secrets.token_urlsafe()`).",
                evidence=[f"{file_path}:{line} uses random for a security-sensitive value"],
                confidence=0.8,
            )
        )

    return findings


# ---------------------------------------------------------------------------
# Call-site checking against retrieved definitions
# ---------------------------------------------------------------------------


@dataclass
class CallSite:
    file_path: str
    line: int
    name: str
    args_text: str
    bound: bool
    raw_line: str


@dataclass
class CallArguments:
    positional: int
    keywords: list[str]


@dataclass
class FunctionSignature:
    chunk: ContextChunk
    pos: list[str]
    default_count: int
    kwonly: list[str]
    kw_required: list[str]
    has_varargs: bool
    has_varkw: bool
    is_method: bool
    is_static: bool


def _is_call_definition_line(stripped: str) -> bool:
    return stripped.startswith(("def ", "async def ", "class ", "@"))


def _extract_call_sites(diff: PullRequestDiff) -> list[CallSite]:
    sites: list[CallSite] = []
    seen: set[tuple[str, int, str, bool, str]] = set()
    for file_diff in diff.python_files:
        path = file_diff.new_path
        if not path or _is_test_file(path):
            continue
        for diff_line in file_diff.added_lines():
            if diff_line.new_line is None:
                continue
            raw = diff_line.content
            stripped = raw.strip()
            if not stripped or stripped.startswith("#") or _is_call_definition_line(stripped):
                continue
            for match in _BOUND_CALL_RE.finditer(raw):
                name = match.group(2)
                if name.startswith("__") and name.endswith("__"):
                    continue
                key = (path, diff_line.new_line, name, True, match.group(3))
                if key in seen:
                    continue
                seen.add(key)
                sites.append(
                    CallSite(
                        file_path=path,
                        line=diff_line.new_line,
                        name=name,
                        args_text=match.group(3),
                        bound=True,
                        raw_line=raw,
                    )
                )
            for match in _BARE_CALL_RE.finditer(raw):
                name = match.group(1)
                if name in _BUILTIN_NAMES or name in _COMMON_NON_REPO_CALLS:
                    continue
                if name.startswith("__") and name.endswith("__"):
                    continue
                key = (path, diff_line.new_line, name, False, match.group(2))
                if key in seen:
                    continue
                seen.add(key)
                sites.append(
                    CallSite(
                        file_path=path,
                        line=diff_line.new_line,
                        name=name,
                        args_text=match.group(2),
                        bound=False,
                        raw_line=raw,
                    )
                )
    sites.sort(key=lambda site: (site.line, site.name, site.bound))
    return sites


def _parse_call_arguments(args_text: str) -> CallArguments | None:
    try:
        expression = ast.parse(f"_call({args_text})", mode="eval").body
    except SyntaxError:
        return None
    if not isinstance(expression, ast.Call):
        return None
    if any(isinstance(arg, ast.Starred) for arg in expression.args):
        return None
    keywords: list[str] = []
    for keyword_node in expression.keywords:
        if keyword_node.arg is None:  # **mapping: call shape is unknown statically
            return None
        keywords.append(keyword_node.arg)
    return CallArguments(positional=len(expression.args), keywords=keywords)


def _signature_from_chunk(chunk: ContextChunk) -> FunctionSignature | None:
    try:
        tree = ast.parse(textwrap.dedent(chunk.source))
    except (SyntaxError, ValueError):
        return None
    function = next(
        (node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))),
        None,
    )
    if function is None:
        return None
    args = function.args
    decorators = []
    for decorator in function.decorator_list:
        try:
            decorators.append(ast.unparse(decorator))
        except Exception:  # pragma: no cover - unusual decorator syntax
            decorators.append("")
    is_static = any(name.endswith("staticmethod") for name in decorators)
    positional = [arg.arg for arg in [*args.posonlyargs, *args.args]]
    kwonly = [arg.arg for arg in args.kwonlyargs]
    kw_required = [
        arg.arg
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        if default is None
    ]
    return FunctionSignature(
        chunk=chunk,
        pos=positional,
        default_count=len(args.defaults),
        kwonly=kwonly,
        kw_required=kw_required,
        has_varargs=args.vararg is not None,
        has_varkw=args.kwarg is not None,
        is_method=chunk.chunk_type == "method",
        is_static=is_static,
    )


def _signature_issues(signature: FunctionSignature, arguments: CallArguments, *, drop_first: bool) -> list[str]:
    positional = list(signature.pos)
    drop_bound_receiver = drop_first and signature.is_method and bool(positional) and not signature.is_static
    if drop_bound_receiver:
        # Only drop when the first parameter is the conventional bound receiver.
        if positional[0] in {"self", "cls"}:
            positional = positional[1:]
        else:
            return []
    required_positional = max(0, len(positional) - signature.default_count)
    issues: list[str] = []

    if arguments.positional > len(positional) and not signature.has_varargs:
        plural = "s" if len(positional) != 1 else ""
        issues.append(
            f"expected at most {len(positional)} positional argument{plural}, got {arguments.positional}"
        )

    supplied_by_position = set(positional[: min(arguments.positional, len(positional))])
    supplied_keywords = set(arguments.keywords)
    named_parameters = set(positional) | set(signature.kwonly)

    for keyword_name in arguments.keywords:
        if keyword_name in supplied_by_position:
            issues.append(f"multiple values for argument '{keyword_name}'")
        elif keyword_name not in named_parameters and not signature.has_varkw:
            issues.append(f"unexpected keyword argument '{keyword_name}'")

    if not signature.has_varkw:
        missing = [
            name
            for name in positional[:required_positional]
            if name not in supplied_by_position and name not in supplied_keywords
        ]
        missing.extend(name for name in signature.kw_required if name not in supplied_keywords)
        if missing:
            quoted = ", ".join(f"'{name}'" for name in missing)
            issues.append(f"missing required argument{'s' if len(missing) > 1 else ''} {quoted}")

    # Preserve order while removing accidental duplicates.
    deduped: list[str] = []
    for issue in issues:
        if issue not in deduped:
            deduped.append(issue)
    return deduped


def _call_signature_for_display(signature: FunctionSignature) -> str:
    params = list(signature.pos)
    defaults = max(0, min(signature.default_count, len(params)))
    rendered: list[str] = []
    for index, name in enumerate(params):
        if index >= len(params) - defaults:
            rendered.append(f"{name}=...")
        else:
            rendered.append(name)
    rendered.extend(f"*, {name}" for name in signature.kwonly)
    if signature.has_varargs:
        rendered.append("*args")
    if signature.has_varkw:
        rendered.append("**kwargs")
    return f"{signature.chunk.name}({', '.join(rendered)})"


def _check_call_sites(
    task: ReviewTask,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return (signature mismatch comments, unresolved callee names)."""

    signatures: list[FunctionSignature] = []
    seen_chunks: set[str] = set()
    for chunk in task.context:
        if chunk.id in seen_chunks or chunk.chunk_type not in {"function", "method"}:
            continue
        seen_chunks.add(chunk.id)
        signature = _signature_from_chunk(chunk)
        if signature is not None:
            signatures.append(signature)

    functions_by_name: dict[str, list[FunctionSignature]] = {}
    methods_by_name: dict[str, list[FunctionSignature]] = {}
    for signature in signatures:
        if signature.is_method:
            methods_by_name.setdefault(signature.chunk.name, []).append(signature)
        else:
            functions_by_name.setdefault(signature.chunk.name, []).append(signature)

    unresolved: list[str] = []
    comments: list[dict[str, Any]] = []

    for site in _extract_call_sites(task.diff):
        arguments = _parse_call_arguments(site.args_text)
        if arguments is None:
            continue
        if site.bound:
            candidates = [
                signature
                for signature in methods_by_name.get(site.name, [])
                if signature.chunk.file_path == site.file_path
            ]
            if not candidates:
                continue
            drop_first = True
        else:
            candidates = functions_by_name.get(site.name, [])
            drop_first = False
            if not candidates:
                if site.name not in unresolved:
                    unresolved.append(site.name)
                continue

        failures: list[tuple[list[str], FunctionSignature]] = []
        for signature in candidates:
            issues = _signature_issues(signature, arguments, drop_first=drop_first)
            if not issues:
                failures = []
                break
            if issues:  # empty means the call is compatible or indeterminate
                failures.append((issues, signature))
        if not failures:
            continue
        failures.sort(
            key=lambda item: (
                len(item[0]),
                item[1].chunk.file_path != site.file_path,
                item[1].chunk.file_path,
                item[1].chunk.start_line,
            )
        )
        issues, signature = failures[0]
        issue_text = "; ".join(issues)
        title = f"Invalid call to `{site.name}()`: {issues[0]}"[:180]
        definition_range = f"{signature.chunk.file_path}:{signature.chunk.start_line}-{signature.chunk.end_line}"
        body = (
            f"The call at `{site.file_path}:{site.line}` does not match the retrieved definition of "
            f"`{signature.chunk.qualname}()` at `{definition_range}`: {issue_text}. "
            f"Definition signature: `{_call_signature_for_display(signature)}`. "
            "Python will raise `TypeError` when this line executes."
        )
        suggestion = (
            f"Update the call so its arguments match `{_call_signature_for_display(signature)}`."
        )
        evidence = [
            f"Call site {site.file_path}:{site.line}: {site.raw_line.strip()[:240]}",
            f"Definition {definition_range} ({signature.chunk.qualname}) retrieved with score {signature.chunk.score:.2f}",
        ]
        comments.append(
            _comment(
                file_path=site.file_path,
                line=site.line,
                severity="high",
                category="bug",
                title=title,
                body=body,
                suggestion=suggestion,
                evidence=evidence,
                confidence=0.89 if not site.bound else 0.84,
            )
        )
    return comments, unresolved


class OfflineProvider(LLMProvider):
    name = "offline"
    model = "rules-v1"

    def complete(
        self,
        messages: list[ChatMessage],
        task: ReviewTask,
        *,
        step: int,
        must_final: bool,
    ) -> str:
        pattern_comments: list[dict[str, Any]] = []
        for file_diff in task.diff.python_files:
            path = file_diff.new_path
            if not path or _is_test_file(path):
                continue
            for diff_line in file_diff.added_lines():
                if diff_line.new_line is None:
                    continue
                pattern_comments.extend(_line_patterns(path, diff_line.new_line, diff_line.content))

        signature_comments: list[dict[str, Any]] = []
        unresolved: list[str] = []
        if task.config.use_rag:
            signature_comments, unresolved = _check_call_sites(task)
            if not must_final and unresolved:
                already_requested = set(
                    re.findall(r"[A-Za-z_][A-Za-z0-9_]*", " ".join(task.context_requests))
                )
                fresh = [name for name in unresolved if name not in already_requested]
                if fresh:
                    query = "def " + " ".join(fresh[:4]) + " function definition signature"
                    return json.dumps({"action": "request_context", "query": query})

        comments = sorted(
            [*pattern_comments, *signature_comments],
            key=lambda item: (item["file_path"], item["line"], item["category"], item["title"]),
        )
        return json.dumps({"action": "final", "comments": comments}, ensure_ascii=False)
