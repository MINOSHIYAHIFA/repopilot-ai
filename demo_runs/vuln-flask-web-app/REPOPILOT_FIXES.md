# RepoPilot AI real-world demo — tagged fix log

**Target repository:** [`guiadeappsec/vuln-flask-web-app`](https://github.com/guiadeappsec/vuln-flask-web-app)  
**Snapshot:** `main` @ `b622a3257938a54e238b17558183a1c8287cd2c5` (commit dated 2022-04-29, MIT licensed, intentionally vulnerable training app)  
**Review mode:** `llm_rag_static`  
**Provider actually used:** `offline` (`rules-v1`) — **a deterministic rule-based provider plus Ruff/Bandit, not an LLM**  
**Changes:** applied only to the local sandbox copy at `C:\Users\mino\AppData\Local\Temp\opencode\repopilot-realworld\vuln-flask-web-app`; **nothing was committed or pushed to GitHub**.

## How the fix tags work

Every fix is marked in the modified source with a comment of the form `# REPOPILOT-FIX [TAG]` (HTML/Jinja comments in templates, `#` in `requirements.txt`). The tags are in-source annotations, **not git tags**. This file maps every tag to its finding, files, and regression test.

## Applied fixes

| Tag | Finding | Original location | Fix applied | Files | Regression test(s) |
|---|---|---|---|---|---|
| `SECRETS-1` | Hardcoded reCAPTCHA keys (RepoPilot/Bandit **B105**) and secret key rendered in HTML | `api_keys.py:4`, `templates/base.html` | Keys now read from `GOOGLE_RECAPTCHA_*` environment variables; embedded keys and the browser-side secret variable removed from the template | `api_keys.py`, `templates/base.html` | `test_no_known_secret_literals_render_or_remain_in_fixed_sources` |
| `SECRETS-2` | Hardcoded unused DB host/user/password (RepoPilot/Bandit **B105**) | `db_helper.py:14` | Removed the unused credential attributes (the demo uses SQLite only) | `db_helper.py` | `test_no_known_secret_literals_render_or_remain_in_fixed_sources` |
| `SQLI-1` | SQL injection in login (RepoPilot/Bandit **B608**) | `vulns/sql_injection/sql_injection_login.py:20` | Replaced f-string SQL with `SELECT * FROM users WHERE username = :username`; password verified in Python | `vulns/sql_injection/sql_injection_login.py` | `test_sql_injection_login_does_not_bypass_authentication` |
| `SQLI-2` | SQL injection in product search (RepoPilot/Bandit **B608**) | `vulns/sql_injection/sql_injection_search.py:7` | Replaced f-string SQL with `LIKE :search` and a bound parameter | `vulns/sql_injection/sql_injection_search.py` | `test_sql_injection_search_is_parameterized` |
| `SQLI-3` | Placeholder-less f-string (**F541**) and **B608 false positive** on an already-parameterized query | `vulns/idor/idor.py:17` | Static parameterized query without the `f` prefix; no user input is interpolated | `vulns/idor/idor.py` | `test_idor_uses_signed_session_and_cannot_be_switched_with_cookie` |
| `HASH-1` | Weak MD5 password hashing (RepoPilot/Bandit **B324** twice) and MD5 seed digests | `vulns/idor/idor.py:14`, `vulns/sql_injection/sql_injection_login.py:43`, `db_helper.py:73-75` | Salted `werkzeug.security.generate_password_hash` for seeded users and `check_password_hash` for verification; MD5 removed | `db_helper.py`, `vulns/idor/idor.py`, `vulns/sql_injection/sql_injection_login.py` | `test_passwords_are_salted_hashes_not_md5` |
| `UPLOAD-1` | OS command injection via `os.system` (RepoPilot/Bandit **B605** at lines 31 and 49) | `vulns/file_upload/file_upload.py` | Removed both shell calls. Uploads are decoded, validated, resized 50% and re-encoded to PNG in-process with Pillow; `os.replace` moves the result | `vulns/file_upload/file_upload.py`, `requirements.txt` (`DEPS-1`) | `test_file_upload_sanitizes_names_and_never_calls_a_shell` |
| `UPLOAD-2` | Unsafe upload filename: `../` write outside the upload dir, NUL/extension bypass, attacker-controlled output path (manual finding; not reported by RepoPilot) | `vulns/file_upload/file_upload.py:15-49` | `secure_filename`, basename + extension allowlist (`png/jpg/jpeg`), 25 MP limit, fixed generated output name, all files kept under temp/public upload dirs, invalid image bytes rejected | `vulns/file_upload/file_upload.py`, `app.py` | `test_file_upload_sanitizes_names_and_never_calls_a_shell`, `test_file_upload_rejects_invalid_extensions_and_fake_images` |
| `IDOR-1` | IDOR: `user_id` and `session_token` stored in client-controlled cookies; plus undefined name `user` (RepoPilot/Ruff **F821**) | `vulns/idor/idor.py:31-47` | Replaced cookies with Flask's signed session; login stores the verified user id in `session['user_id']`; profile loads only that id. Editing a `user_id` cookie no longer changes the account | `vulns/idor/idor.py`, `app.py` | `test_idor_uses_signed_session_and_cannot_be_switched_with_cookie` |
| `SESSION-1` | No application secret, insecure session defaults, unbounded upload body | `app.py` | `SECRET_KEY` from `FLASK_SECRET_KEY` or random per-process fallback; `SESSION_COOKIE_HTTPONLY=True`; `SESSION_COOKIE_SAMESITE='Lax'`; `MAX_CONTENT_LENGTH=5 MB` | `app.py` | `test_idor_uses_signed_session_and_cannot_be_switched_with_cookie` |
| `SSRF-1` | SSRF via unrestricted `urllib.request.urlopen` (RepoPilot/Bandit **B310**); `file://` and internal hosts reachable | `vulns/ssrf/ssrf.py:35` | Only public `http`/`https` URLs on ports 80/443; reject userinfo; resolve every address and require all to be globally routable; re-validate redirect targets; 5 s timeout; 2 MB cap; raster `image/*` content-type allowlist; 400 response with user-visible error | `vulns/ssrf/ssrf.py`, `templates/ssrf.html` | `test_ssrf_blocks_file_private_loopback_metadata_and_odd_ports`, `test_ssrf_validator_requires_every_resolved_address_to_be_public` |
| `PATH-1` | Path traversal in image endpoint (manual finding; RepoPilot did **not** flag it) | `vulns/path_traversal/path_traversal.py:12-14` | Replaced string-built path + `send_file` with `send_from_directory(PUBLIC_IMG_FOLDER, filename)` (Werkzeug safe join) | `vulns/path_traversal/path_traversal.py` | `test_path_traversal_is_blocked` |
| `XSS-1` | Reflected XSS via `{% autoescape false %}` (manual finding; RepoPilot did **not** flag it) | `templates/xss-reflected.html:11` | Removed the autoescape bypass so Jinja escapes the query string | `templates/xss-reflected.html`, `vulns/xssinjection/xss_reflected.py` | `test_reflected_xss_is_escaped` |
| `XSS-2` | Stored XSS via `{% autoescape false %}` (manual finding; RepoPilot did **not** flag it) | `templates/xss-stored.html:33` | Removed the autoescape bypass so stored messages are HTML-escaped | `templates/xss-stored.html` | `test_stored_xss_is_escaped` |
| `IFRAME-1` | Arbitrary iframe injection / external page framing (manual finding; RepoPilot did **not** flag it) | `vulns/iframe_injection/iframe_injection.py:5` | Only HTML filenames actually present in `static/pages/` are accepted; anything else falls back to local `about.html`; URL is generated with `url_for('static', ...)` | `vulns/iframe_injection/iframe_injection.py` | `test_iframe_injection_is_restricted_to_local_pages` |
| `AUTH-1` | API-key comparison not constant time; unused `redirect`/`url_for` imports (Ruff **F401** ×2 on one line) | `middlewares.py:3,13` | `hmac.compare_digest` over UTF-8 bytes; removed unused imports; kept optional-key demo behavior intact | `middlewares.py` | `test_security_fixes` suite (regression smoke through all routes) |
| `BUG-1` | Mutable default argument `params={}` (RepoPilot/Ruff **B006**) | `db_helper.py:26` | Default is now `None`, replaced with a fresh `{}` per call | `db_helper.py` | `test_security_fixes` suite |
| `LINT-1` | Unused import `flask.send_file` (RepoPilot/Ruff **F401**) | `vulns/iframe_injection/iframe_injection.py:1` | Removed the import | `vulns/iframe_injection/iframe_injection.py` | Ruff check |
| `LINT-2` | Unused local variable `result` (RepoPilot/Ruff **F841**) | `vulns/xssinjection/xss_stored.py:13` | Dropped the unused assignment | `vulns/xssinjection/xss_stored.py` | Ruff check |
| `LINT-3` | Placeholder-less f-string on an already-parameterized query (RepoPilot/Ruff **F541**; **B608 false positive**) | `vulns/xssinjection/xss_reflected.py:8` | Plain string literal, bound `:search` parameter unchanged | `vulns/xssinjection/xss_reflected.py` | `test_reflected_xss_is_escaped` |
| `DEPS-1` | Safe image resizing needs a non-shell decoder | `requirements.txt` | Added `Pillow>=10.0.0` | `requirements.txt` | Upload tests run with Pillow 13.0.0 |

Additionally, Ruff's import-sorting pass (`I001`) normalized import order in touched files plus `prod.py` and `util.py`; those are style-only edits with no behavior change.

## RepoPilot findings: true positives vs noise

The initial full-snapshot review produced **20 comments** (12 high, 5 medium, 3 low), all from static tools; the offline rule provider found nothing extra in this code.

- **Raw tool diagnostics:** Ruff 9 + Bandit 12 = 21. RepoPilot merges the two unused-import `F401` messages on `middlewares.py:3` into one comment, yielding 20.
- **Confirmed / actionable (17 of 20 comments):**
  - Bandit: `B605` ×2 (OS command injection), `B324` ×2 (MD5), `B105` ×2 (hardcoded credential literals), `B310` ×1 (SSRF-capable URL fetch), `B608` ×2 (real SQL injection in `sql_injection_login.py:20` and `sql_injection_search.py:7`).
  - Ruff: `B006` ×1, `F401` ×2 (after merging same-line imports), `F541` ×3, `F821` ×1, `F841` ×1.
  - Note: the two `B105` values in `api_keys.py` are Google's published reCAPTCHA **test** keys, not live secrets; the `db_helper.py` password was unused. They were still removed to eliminate hardcoded credential patterns and the template's secret exposure.
- **False positives (3 of 20 comments):**
  - `B608` on `vulns/idor/idor.py:17`, `vulns/idor/idor.py:47`, and `vulns/xssinjection/xss_reflected.py:8`. Each query already used named bound parameters; the only real problem on those lines was the placeholder-less `f` prefix (`F541`), which was fixed. The f-strings contained no interpolation from user input.
- **High-impact issues RepoPilot/Ruff/Bandit did NOT report (found by manual inspection and also fixed):**
  - Path traversal in `path_traversal_image` (`PATH-1`).
  - Reflected and stored XSS from `autoescape false` templates (`XSS-1`, `XSS-2`).
  - Arbitrary external iframe URLs (`IFRAME-1`).
  - IDOR design flaw: trust in the `user_id` cookie (`IDOR-1`; only the downstream `F821` symptom was flagged).
  - Upload path traversal / unsafe filename handling (`UPLOAD-2`; only the `os.system` calls were flagged).
- **Tooling bug found and fixed in RepoPilot itself while running this demo:** `GitHubClient.download_tarball()` sent `Accept: application/x-gzip`, which GitHub rejects with HTTP 415, and the streaming error path crashed with `httpx.ResponseNotRead` because the error body had not been read. Fixed in `src/repopilot/github.py` and covered in `tests/test_github_service.py`.

## Verification

| Check | Before | After |
|---|---|---|
| RepoPilot `llm_rag_static` comments (offline provider) | 20 (12 high, 5 medium, 3 low) | **0** |
| RepoPilot agent loop | 3/3 steps, stop `final` | 3/3 steps, stop `final` |
| Ruff (`E4,E7,E9,F,B`) | 9 errors | **0** |
| Bandit (project config) | 12 issues | **0** |
| Security regression tests (`verification/test_security_fixes.py`) | n/a | **13/13 passed** |

- Full RepoPilot review reports: [`before/review.md`](before/review.md) / [`after/review.md`](after/review.md); raw JSON in `before/review.json` and `after/review.json`; machine-readable totals in [`stats.json`](stats.json).
- Tests were executed in an isolated Python 3.12 venv containing Flask 3.1.3 and Pillow 13.0.0. The repo's 2022 pinned `requirements.txt` was not installed wholesale; `Pillow>=10.0.0` was added for the fix. Test log: [`verification/test_results.txt`](verification/test_results.txt).
- A full unified diff of the app changes is in [`fixes.patch`](fixes.patch).

## Residual notes and honest limitations

- **No LLM ran.** The review shown here used RepoPilot's offline `rules-v1` provider plus Ruff and Bandit. It does not demonstrate real-LLM reasoning quality or the project's LLM-backed benchmark numbers.
- This is an **intentionally vulnerable teaching app**. Two deliberate demo behaviors remain: `VULN_FLASK_APP_API_KEY` is optional (unset = open access, by design), and `POST /reset-database` is unauthenticated (the Reset button relies on it). They are not production-ready controls; do not deploy this demo publicly.
- The SSRF fix validates DNS resolution before connecting and on each redirect. A determined attacker with control of DNS could attempt DNS rebinding between validation and connection; a production fetcher should additionally pin the validated IP at connect time and isolate egress. For this demo, all tested file/private/loopback/link-local/userinfo/non-standard-port and redirect cases are blocked.
- The IDOR flow now uses Flask's signed session cookie. For any real deployment, set a strong `FLASK_SECRET_KEY` environment variable, serve over HTTPS, and set `SESSION_COOKIE_SECURE=True`.
- The reCAPTCHA values were removed from source/template; no reCAPTCHA flow is wired up in this demo app.
