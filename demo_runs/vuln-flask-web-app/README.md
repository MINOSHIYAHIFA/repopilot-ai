# Real-world RepoPilot demo — `guiadeappsec/vuln-flask-web-app`

This folder contains the evidence from a human-in-the-loop RepoPilot run against a real public GitHub repository.

- **Repository:** `guiadeappsec/vuln-flask-web-app` (MIT, intentionally vulnerable Python/Flask training app)
- **Snapshot:** `main` @ `b622a3257938a54e238b17558183a1c8287cd2c5`
- **Review mode:** `llm_rag_static`
- **Provider actually used:** `offline` / `rules-v1` — deterministic rules + Ruff + Bandit, **not an LLM**
- **Interaction:** findings were validated manually, the scope was approved by the user ("fix the app and add tags on what have been fixed"), and only the local downloaded copy was modified. Nothing was pushed or committed to GitHub.

## Results

| Check | Before | After fixes |
|---|---|---|
| RepoPilot comments (`llm_rag_static`, offline) | 20 (12 high, 5 medium, 3 low) | **0** |
| Ruff (`E4,E7,E9,F,B`) | 9 errors | **0** |
| Bandit (project config) | 12 issues | **0** |
| Targeted security regression tests | — | **13 / 13 passed** |

RepoPilot's 20 comments included **3 false-positive `B608` alerts** on already-parameterized queries and **17 actionable findings**. Manual inspection found additional high-impact issues RepoPilot did not report (path traversal, reflected/stored XSS, iframe injection, the IDOR root cause, and upload path traversal). All confirmed issues were fixed and tagged in source with `REPOPILOT-FIX [TAG]` comments.

## Files

| Path | What it is |
|---|---|
| [`REPOPILOT_FIXES.md`](REPOPILOT_FIXES.md) | Complete tagged fix log: every tag → finding → file → fix → test |
| [`before/review.md`](before/review.md) | RepoPilot review of the untouched snapshot (20 findings) |
| [`before/review.json`](before/review.json) | Raw machine-readable initial review |
| [`after/review.md`](after/review.md) | RepoPilot re-scan of the locally fixed code (0 findings) |
| [`after/review.json`](after/review.json) | Raw machine-readable post-fix review |
| [`stats.json`](stats.json) | Before/after totals, raw Ruff/Bandit breakdown, changed files and extracted tags |
| [`fixes.patch`](fixes.patch) | Unified diff from the pristine snapshot to the fixed app copy |
| [`verification/test_security_fixes.py`](verification/test_security_fixes.py) | 13 exploit-oriented regression tests (Flask test client + Pillow) |
| [`verification/test_results.txt`](verification/test_results.txt) | Captured test run (`Ran 13 tests ... OK`) |

The actual fixed app files live in the local sandbox at:

`C:\Users\mino\AppData\Local\Temp\opencode\repopilot-realworld\vuln-flask-web-app`

A pristine copy was kept at `...\vuln-flask-web-app-before` to generate `fixes.patch`.

## How to rerun the verification

From this folder, with the demo venv active:

```powershell
$env:REPOPILOT_DEMO_APP_DIR = 'C:\Users\mino\AppData\Local\Temp\opencode\repopilot-realworld\vuln-flask-web-app'
& 'C:\Users\mino\AppData\Local\Temp\opencode\repopilot-realworld\venv\Scripts\python.exe' -m unittest discover -s verification -p 'test_*.py' -v
```

Static checks from `C:\REPOPILOT AI`:

```powershell
python -m ruff check "$env:REPOPILOT_DEMO_APP_DIR"
python -m bandit -q -r "$env:REPOPILOT_DEMO_APP_DIR" -c pyproject.toml
```

## Tooling bug found during the demo

RepoPilot's GitHub tarball download was broken against the live API: it requested `Accept: application/x-gzip`, which GitHub rejects with HTTP 415, and the streaming error path then crashed with `httpx.ResponseNotRead`. This was fixed in `src/repopilot/github.py` with regression coverage in `tests/test_github_service.py`.

## Important limitations

- The review used the offline rule-based provider, **not an LLM**; it does not demonstrate LLM reasoning or the LLM benchmark numbers in the main project.
- The target is deliberately vulnerable educational software. Its optional API-key middleware and unauthenticated database-reset endpoint remain intentional demo behavior; do not deploy it publicly.
- No GitHub commit, tag, PR, or push was created. The "tags" are in-source `REPOPILOT-FIX` annotations plus the mapping in `REPOPILOT_FIXES.md`.
- Test runtime used an isolated Python 3.12 venv with Flask 3.1.3 and Pillow 13.0.0 rather than installing the repository's 2022 pins wholesale.
- See `REPOPILOT_FIXES.md` for residual security notes (SSRF DNS-rebinding caveat, production session settings).
