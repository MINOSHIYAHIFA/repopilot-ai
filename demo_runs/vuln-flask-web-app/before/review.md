## RepoPilot AI review — guiadeappsec/vuln-flask-web-app
**Mode:** `llm_rag_static` · **Provider:** `offline` (`rules-v1`)
**Latency:** 765 ms

Found **20** finding(s) (high: 12, medium: 5, low: 3).

### 1. [HIGH] `api_keys.py:4` — B105: Possible hardcoded password: '[REDACTED]'

- **Category:** security
- **Source:** static (B105)
- **Confidence:** 0.88

`bandit` reported **B105** on `api_keys.py:4`: Possible hardcoded password: '[REDACTED]'

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B105 at api_keys.py:4: Possible hardcoded password: '[REDACTED]'
- api_keys.py:4 assigns a string literal to GOOGLE_RECAPTCHA_SECRET_KEY

### 2. [HIGH] `db_helper.py:14` — B105: Possible hardcoded password: '[REDACTED]'

- **Category:** security
- **Source:** static (B105)
- **Confidence:** 0.82

`bandit` reported **B105** on `db_helper.py:14`: Possible hardcoded password: '[REDACTED]'

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B105 at db_helper.py:14: Possible hardcoded password: '[REDACTED]'

### 3. [MEDIUM] `db_helper.py:26` — B006: Do not use mutable data structures for parameter defaults

- **Category:** bug
- **Source:** static (B006)
- **Confidence:** 0.90

`ruff` reported **B006** on `db_helper.py:26`: Do not use mutable data structures for parameter defaults

**Suggested fix:** Use `None` as the default and create a new container inside the function.

**Evidence:**
- ruff B006 at db_helper.py:26: Do not use mutable data structures for parameter defaults
- db_helper.py:26 declares a mutable default value

### 4. [LOW] `middlewares.py:3` — F401: `flask.redirect` imported but unused

- **Category:** maintainability
- **Source:** static (F401)
- **Confidence:** 0.86

`ruff` reported **F401** on `middlewares.py:3`: `flask.redirect` imported but unused

**Evidence:**
- ruff F401 at middlewares.py:3: `flask.redirect` imported but unused

### 5. [HIGH] `vulns/file_upload/file_upload.py:31` — B605: Starting a process with a shell, possible injection detected, security issue.

- **Category:** security
- **Source:** static (B605)
- **Confidence:** 0.92

`bandit` reported **B605** on `vulns/file_upload/file_upload.py:31`: Starting a process with a shell, possible injection detected, security issue.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B605 at vulns/file_upload/file_upload.py:31: Starting a process with a shell, possible injection detected, security issue.
- vulns/file_upload/file_upload.py:31 calls os.system()

### 6. [HIGH] `vulns/file_upload/file_upload.py:49` — B605: Starting a process with a shell, possible injection detected, security issue.

- **Category:** security
- **Source:** static (B605)
- **Confidence:** 0.92

`bandit` reported **B605** on `vulns/file_upload/file_upload.py:49`: Starting a process with a shell, possible injection detected, security issue.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B605 at vulns/file_upload/file_upload.py:49: Starting a process with a shell, possible injection detected, security issue.
- vulns/file_upload/file_upload.py:49 calls os.system()

### 7. [HIGH] `vulns/idor/idor.py:14` — B324: Use of weak MD5 hash for security. Consider usedforsecurity=False

- **Category:** security
- **Source:** static (B324)
- **Confidence:** 0.92

`bandit` reported **B324** on `vulns/idor/idor.py:14`: Use of weak MD5 hash for security. Consider usedforsecurity=False

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B324 at vulns/idor/idor.py:14: Use of weak MD5 hash for security. Consider usedforsecurity=False

### 8. [HIGH] `vulns/idor/idor.py:17` — B608: Possible SQL injection vector through string-based query construction.

- **Category:** security
- **Source:** static (B608)
- **Confidence:** 0.82

`bandit` reported **B608** on `vulns/idor/idor.py:17`: Possible SQL injection vector through string-based query construction.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B608 at vulns/idor/idor.py:17: Possible SQL injection vector through string-based query construction.

### 9. [MEDIUM] `vulns/idor/idor.py:17` — F541: f-string without any placeholders

- **Category:** bug
- **Source:** static (F541)
- **Confidence:** 0.86

`ruff` reported **F541** on `vulns/idor/idor.py:17`: f-string without any placeholders

**Evidence:**
- ruff F541 at vulns/idor/idor.py:17: f-string without any placeholders

### 10. [HIGH] `vulns/idor/idor.py:40` — F821: Undefined name `user`

- **Category:** bug
- **Source:** static (F821)
- **Confidence:** 0.96

`ruff` reported **F821** on `vulns/idor/idor.py:40`: Undefined name `user`

**Suggested fix:** Import or define the missing name, or remove the stale reference.

**Evidence:**
- ruff F821 at vulns/idor/idor.py:40: Undefined name `user`

### 11. [HIGH] `vulns/idor/idor.py:47` — B608: Possible SQL injection vector through string-based query construction.

- **Category:** security
- **Source:** static (B608)
- **Confidence:** 0.82

`bandit` reported **B608** on `vulns/idor/idor.py:47`: Possible SQL injection vector through string-based query construction.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B608 at vulns/idor/idor.py:47: Possible SQL injection vector through string-based query construction.

### 12. [MEDIUM] `vulns/idor/idor.py:47` — F541: f-string without any placeholders

- **Category:** bug
- **Source:** static (F541)
- **Confidence:** 0.86

`ruff` reported **F541** on `vulns/idor/idor.py:47`: f-string without any placeholders

**Evidence:**
- ruff F541 at vulns/idor/idor.py:47: f-string without any placeholders

### 13. [LOW] `vulns/iframe_injection/iframe_injection.py:1` — F401: `flask.send_file` imported but unused

- **Category:** maintainability
- **Source:** static (F401)
- **Confidence:** 0.86

`ruff` reported **F401** on `vulns/iframe_injection/iframe_injection.py:1`: `flask.send_file` imported but unused

**Evidence:**
- ruff F401 at vulns/iframe_injection/iframe_injection.py:1: `flask.send_file` imported but unused

### 14. [HIGH] `vulns/sql_injection/sql_injection_login.py:20` — B608: Possible SQL injection vector through string-based query construction.

- **Category:** security
- **Source:** static (B608)
- **Confidence:** 0.88

`bandit` reported **B608** on `vulns/sql_injection/sql_injection_login.py:20`: Possible SQL injection vector through string-based query construction.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B608 at vulns/sql_injection/sql_injection_login.py:20: Possible SQL injection vector through string-based query construction.
- vulns/sql_injection/sql_injection_login.py:20 interpolates values into a SQL statement

### 15. [HIGH] `vulns/sql_injection/sql_injection_login.py:43` — B324: Use of weak MD5 hash for security. Consider usedforsecurity=False

- **Category:** security
- **Source:** static (B324)
- **Confidence:** 0.92

`bandit` reported **B324** on `vulns/sql_injection/sql_injection_login.py:43`: Use of weak MD5 hash for security. Consider usedforsecurity=False

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B324 at vulns/sql_injection/sql_injection_login.py:43: Use of weak MD5 hash for security. Consider usedforsecurity=False

### 16. [HIGH] `vulns/sql_injection/sql_injection_search.py:7` — B608: Possible SQL injection vector through string-based query construction.

- **Category:** security
- **Source:** static (B608)
- **Confidence:** 0.88

`bandit` reported **B608** on `vulns/sql_injection/sql_injection_search.py:7`: Possible SQL injection vector through string-based query construction.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B608 at vulns/sql_injection/sql_injection_search.py:7: Possible SQL injection vector through string-based query construction.
- vulns/sql_injection/sql_injection_search.py:7 interpolates values into a SQL statement

### 17. [MEDIUM] `vulns/ssrf/ssrf.py:35` — B310: Audit url open for permitted schemes. Allowing use of file:/ or custom schemes is often unexpected.

- **Category:** security
- **Source:** static (B310)
- **Confidence:** 0.92

`bandit` reported **B310** on `vulns/ssrf/ssrf.py:35`: Audit url open for permitted schemes. Allowing use of file:/ or custom schemes is often unexpected.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B310 at vulns/ssrf/ssrf.py:35: Audit url open for permitted schemes. Allowing use of file:/ or custom schemes is often unexpected.

### 18. [HIGH] `vulns/xssinjection/xss_reflected.py:8` — B608: Possible SQL injection vector through string-based query construction.

- **Category:** security
- **Source:** static (B608)
- **Confidence:** 0.82

`bandit` reported **B608** on `vulns/xssinjection/xss_reflected.py:8`: Possible SQL injection vector through string-based query construction.

**Suggested fix:** Replace the unsafe construct with a safer standard-library alternative and validate all inputs.

**Evidence:**
- bandit B608 at vulns/xssinjection/xss_reflected.py:8: Possible SQL injection vector through string-based query construction.

### 19. [MEDIUM] `vulns/xssinjection/xss_reflected.py:8` — F541: f-string without any placeholders

- **Category:** bug
- **Source:** static (F541)
- **Confidence:** 0.86

`ruff` reported **F541** on `vulns/xssinjection/xss_reflected.py:8`: f-string without any placeholders

**Evidence:**
- ruff F541 at vulns/xssinjection/xss_reflected.py:8: f-string without any placeholders

### 20. [LOW] `vulns/xssinjection/xss_stored.py:13` — F841: Local variable `result` is assigned to but never used

- **Category:** maintainability
- **Source:** static (F841)
- **Confidence:** 0.86

`ruff` reported **F841** on `vulns/xssinjection/xss_stored.py:13`: Local variable `result` is assigned to but never used

**Evidence:**
- ruff F841 at vulns/xssinjection/xss_stored.py:13: Local variable `result` is assigned to but never used
