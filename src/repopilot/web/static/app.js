/* RepoPilot AI dashboard — vanilla JS, no build step or external dependencies. */
(() => {
  'use strict';

  const TOKEN_KEY = 'repopilot_token';
  const state = {
    token: localStorage.getItem(TOKEN_KEY) || '',
    config: null,
    user: null,
    authMode: 'login',
    repos: [],
    selectedRepoId: null,
    pulls: [],
    reviews: [],
    reviewsTotal: 0,
    currentReview: null,
    evaluation: null,
    view: 'dashboard',
  };

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const esc = (value) =>
    String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));

  const MODE_SHORT = {
    static_only: 'Static only',
    llm_only: 'LLM only',
    llm_rag: 'LLM + RAG',
    llm_rag_static: 'LLM + RAG + Static',
  };

  function modeLabel(id) {
    const found = (state.config?.modes || []).find((m) => m.id === id);
    return found ? found.label : (MODE_SHORT[id] || id);
  }

  function sevClass(sev) {
    return 'sev-' + (['critical', 'high', 'medium', 'low', 'info'].includes(sev) ? sev : 'info');
  }

  function fmtMs(ms) {
    if (ms === null || ms === undefined) return '—';
    return ms >= 1000 ? (ms / 1000).toFixed(2) + ' s' : Math.round(ms) + ' ms';
  }

  function fmtDate(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
  }

  function fmtNum(value, digits = 2) {
    return Number(value || 0).toFixed(digits);
  }

  // ------------------------------------------------------------------ toast
  let toastTimer = null;
  function toast(message, kind = '') {
    const el = $('#toast');
    el.textContent = message;
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 4200);
  }

  // -------------------------------------------------------------------- API
  async function api(path, options = {}) {
    const { method = 'GET', body, headers = {} } = options;
    const finalHeaders = { ...headers };
    if (state.token) finalHeaders.Authorization = 'Bearer ' + state.token;
    if (body !== undefined) finalHeaders['Content-Type'] = 'application/json';
    let response;
    try {
      response = await fetch(path, {
        method,
        headers: finalHeaders,
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });
    } catch (err) {
      throw new Error('Network error — is the RepoPilot server running?');
    }
    if (response.status === 401 && !path.startsWith('/api/auth/')) {
      handleSessionExpired();
      throw new Error('Your session has expired. Please sign in again.');
    }
    if (response.status === 204) return null;
    const contentType = response.headers.get('content-type') || '';
    const data = contentType.includes('application/json')
      ? await response.json().catch(() => null)
      : await response.text();
    if (!response.ok) {
      let detail = data && data.detail ? data.detail : (typeof data === 'string' && data ? data : `Request failed (${response.status})`);
      if (Array.isArray(detail)) {
        detail = detail.map((item) => item.msg || JSON.stringify(item)).join('; ');
      }
      const error = new Error(String(detail));
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function handleSessionExpired() {
    state.token = '';
    state.user = null;
    localStorage.removeItem(TOKEN_KEY);
    $('#main-view').hidden = true;
    $('#auth-view').hidden = false;
  }

  function setBusy(button, busy, label) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.original) button.dataset.original = button.innerHTML;
      button.disabled = true;
      button.innerHTML = `<span class="spinner"></span>${esc(label || 'Working…')}`;
    } else {
      button.disabled = false;
      if (button.dataset.original) {
        button.innerHTML = button.dataset.original;
        delete button.dataset.original;
      }
    }
  }

  function setStatus(el, message, kind = '') {
    if (!el) return;
    if (!message) { el.hidden = true; return; }
    el.hidden = false;
    el.className = 'status-line' + (kind ? ' ' + kind : '');
    el.textContent = message;
  }

  // ------------------------------------------------------------------- auth
  function setAuthMode(mode) {
    state.authMode = mode;
    $$('.auth-tab').forEach((tab) => tab.classList.toggle('active', tab.dataset.authTab === mode));
    $('#auth-submit').textContent = mode === 'login' ? 'Sign in' : 'Create account';
    $('#auth-password').autocomplete = mode === 'login' ? 'current-password' : 'new-password';
    $('#auth-error').hidden = true;
  }

  function authError(message) {
    const el = $('#auth-error');
    el.textContent = message;
    el.hidden = false;
  }

  async function submitAuth(event) {
    event.preventDefault();
    const email = $('#auth-email').value.trim();
    const password = $('#auth-password').value;
    if (!email || !password) { authError('Enter your email and password.'); return; }
    if (state.authMode === 'register' && password.length < 8) {
      authError('Password must be at least 8 characters long.'); return;
    }
    const button = $('#auth-submit');
    setBusy(button, true, state.authMode === 'login' ? 'Signing in…' : 'Creating account…');
    try {
      const data = await api(state.authMode === 'login' ? '/api/auth/login' : '/api/auth/register', {
        method: 'POST',
        body: { email, password },
      });
      state.token = data.access_token;
      localStorage.setItem(TOKEN_KEY, state.token);
      $('#auth-password').value = '';
      await enterApp(data.user);
    } catch (err) {
      authError(err.message);
    } finally {
      setBusy(button, false);
    }
  }

  function logout(message) {
    state.token = '';
    state.user = null;
    state.repos = [];
    state.reviews = [];
    state.currentReview = null;
    state.selectedRepoId = null;
    state.evaluation = null;
    localStorage.removeItem(TOKEN_KEY);
    $('#main-view').hidden = true;
    $('#auth-view').hidden = false;
    setAuthMode('login');
    if (message) toast(message);
  }

  // ---------------------------------------------------------------- config
  function renderProviderInfo() {
    const config = state.config;
    if (!config) return;
    const offline = config.provider === 'offline';
    $('#provider-pill').textContent = offline ? 'Offline rules (not an LLM)' : `LLM: ${config.provider}${config.model ? ' · ' + config.model : ''}`;
    const heroNote = $('#auth-provider-note');
    if (heroNote) {
      heroNote.innerHTML = offline
        ? 'Zero-configuration mode runs the deterministic <strong>offline rule-based reviewer</strong> — useful for demos and tests, not a language model. Set <code>REPOPILOT_LLM_PROVIDER=ollama</code> (or <code>openai</code>) for real LLM reviews.'
        : `Active LLM provider: <strong>${esc(config.provider)}</strong>${config.model ? ` · model <code>${esc(config.model)}</code>` : ''}.`;
    }
    const banner = $('#provider-banner');
    banner.hidden = false;
    if (offline) {
      banner.className = 'banner banner-warn';
      banner.innerHTML = '<strong>Offline rule-based provider active.</strong> Reviews use deterministic pattern rules and retrieved signatures, not a language model. ' +
        'Start the server with <code>REPOPILOT_LLM_PROVIDER=ollama</code> or <code>openai</code> (plus model/API key env vars) for real LLM reviews.';
    } else {
      banner.className = 'banner banner-info';
      banner.innerHTML = `<strong>LLM provider: ${esc(config.provider)}</strong>${config.model ? ` · model <code>${esc(config.model)}</code>` : ''}. ` +
        `Embeddings: <code>${esc(config.embedding_backend)}</code> · Vectors: <code>${esc(config.vector_backend)}</code>.`;
    }
    $$('.mode-select').forEach((select) => {
      const current = select.value || 'llm_rag_static';
      select.innerHTML = (config.modes || []).map((mode) => `<option value="${esc(mode.id)}">${esc(mode.label)}</option>`).join('');
      select.value = (config.modes || []).some((mode) => mode.id === current) ? current : 'llm_rag_static';
    });
  }

  async function loadPublicConfig() {
    try {
      state.config = await api('/api/config');
    } catch (err) {
      state.config = {
        provider: 'offline', model: null, allow_local_demo: true, modes: Object.keys(MODE_SHORT).map((id) => ({ id, label: MODE_SHORT[id] })),
      };
    }
    renderProviderInfo();
  }

  // ------------------------------------------------------------------ views
  function showView(name) {
    state.view = name;
    $$('.nav-link').forEach((link) => link.classList.toggle('active', link.dataset.view === name));
    $$('.view').forEach((section) => { section.hidden = section.id !== 'view-' + name; });
    if (name === 'reviews') showReviewHistory();
    if (name === 'repositories') { renderRepos(); }
    if (name === 'dashboard') renderDashboard();
    if (name === 'evaluation') loadEvaluation();
  }

  async function enterApp(user) {
    state.user = user;
    $('#user-email').textContent = user.email;
    $('#auth-view').hidden = true;
    $('#main-view').hidden = false;
    renderProviderInfo();
    await Promise.all([loadRepos(), loadReviews()]);
    showView('dashboard');
  }

  // -------------------------------------------------------------- dashboard
  function renderDashboard() {
    const reviews = state.reviews;
    const meanLatency = reviews.length
      ? reviews.reduce((sum, r) => sum + (r.latency_ms || 0), 0) / reviews.length
      : null;
    const totalFindings = reviews.reduce((sum, r) => sum + (r.comments_count || 0), 0);
    const offline = state.config?.provider === 'offline';
    const stats = [
      { label: 'Repositories', value: state.repos.length, sub: 'Connected GitHub repositories' },
      { label: 'Reviews saved', value: state.reviewsTotal, sub: `${totalFindings} findings recorded` },
      { label: 'Mean latency', value: meanLatency === null ? '—' : fmtMs(meanLatency), sub: `Across ${reviews.length} most recent review${reviews.length === 1 ? '' : 's'}` },
      { label: 'Active provider', value: offline ? 'Offline' : (state.config?.provider || '—'), sub: offline ? 'Rule-based — not an LLM' : (state.config?.model || 'Configured LLM'), accent: true },
    ];
    $('#overview-stats').innerHTML = stats.map((item) => `
      <div class="stat-card${item.accent ? ' accent' : ''}">
        <div class="stat-label">${esc(item.label)}</div>
        <div class="stat-value">${esc(item.value)}</div>
        <div class="stat-sub">${esc(item.sub)}</div>
      </div>`).join('');
    renderReviewsTable($('#recent-reviews'), reviews.slice(0, 5), true);

    const demoButton = $('#demo-run');
    const demoSelect = $('#demo-mode');
    const allowDemo = state.config?.allow_local_demo !== false;
    demoButton.disabled = !allowDemo;
    demoSelect.disabled = !allowDemo;
    if (!allowDemo) $('#demo-status').hidden = false;
    if (!allowDemo) setStatus($('#demo-status'), 'The bundled demo is disabled on this server (REPOPILOT_ALLOW_DEMO=false).', 'error');
  }

  function severityChips(record) {
    const bits = [];
    for (const [key, cls] of [['critical', 'sev-critical'], ['high', 'sev-high'], ['medium', 'sev-medium'], ['low', 'sev-low']]) {
      if (record[key]) bits.push(`<span class="severity ${cls}">${key[0].toUpperCase()} ${record[key]}</span>`);
    }
    return bits.join(' ') || '<span class="chip">clean</span>';
  }

  function renderReviewsTable(container, reviews, compact) {
    if (!reviews.length) {
      container.innerHTML = `
        <div class="empty">
          <strong>No reviews yet</strong>
          Run the bundled demo review on the Dashboard or connect a repository and review a pull request.
        </div>`;
      return;
    }
    const rows = reviews.map((review) => {
      const title = review.pull_title || `Pull request #${review.pull_number ?? '—'}`;
      return `
        <tr class="clickable" data-action="open-review" data-id="${esc(review.review_id)}">
          <td>
            <div class="title-cell">${esc(review.repo_full_name)}${review.pull_number ? ' #' + esc(review.pull_number) : ''}</div>
            <div class="sub-cell">${esc(title)}</div>
          </td>
          <td><span class="chip">${esc(MODE_SHORT[review.mode] || review.mode)}</span></td>
          ${compact ? '' : `<td><span class="chip ${review.provider === 'static-only' ? 'chip-static' : 'chip-llm'}">${esc(review.provider)}</span></td>`}
          <td>${compact ? '' : severityChips(review)}</td>
          <td class="num">${esc(review.comments_count)}</td>
          <td class="num">${esc(fmtMs(review.latency_ms))}</td>
          <td class="sub-cell">${esc(fmtDate(review.created_at))}</td>
        </tr>`;
    }).join('');
    container.innerHTML = `
      <div class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>Pull request</th>
              <th>Mode</th>
              ${compact ? '' : '<th>Provider</th><th>Severity mix</th>'}
              <th class="num">Findings</th>
              <th class="num">Latency</th>
              <th>When</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  }

  // ------------------------------------------------------------ repositories
  async function loadRepos() {
    try {
      state.repos = await api('/api/repositories');
    } catch (err) {
      state.repos = [];
      toast(err.message, 'error');
    }
  }

  function renderRepos() {
    const list = $('#repo-list');
    $('#repo-count').textContent = `${state.repos.length} connected`;
    if (!state.repos.length) {
      list.innerHTML = `
        <div class="empty">
          <strong>No repositories connected</strong>
          Paste a GitHub repository URL above. Public repositories work without a token (subject to GitHub rate limits).
        </div>`;
    } else {
      list.innerHTML = state.repos.map((repo) => `
        <div class="repo-item${repo.id === state.selectedRepoId ? ' selected' : ''}">
          <div class="repo-info">
            <div class="repo-name">
              <a href="${esc(repo.html_url || repo.url)}" target="_blank" rel="noopener noreferrer">${esc(repo.full_name)}</a>
              ${repo.private ? '<span class="badge badge-amber">Private</span>' : '<span class="badge">Public</span>'}
              <span class="badge badge-indigo">${esc(repo.default_branch)}</span>
            </div>
            <div class="repo-desc">${esc(repo.description || 'No description provided.')}</div>
          </div>
          <div class="repo-actions">
            <button class="btn btn-primary btn-small" data-action="repo-pulls" data-id="${repo.id}">Pull requests</button>
            <button class="btn btn-danger btn-small" data-action="repo-delete" data-id="${repo.id}" data-name="${esc(repo.full_name)}">Remove</button>
          </div>
        </div>`).join('');
    }
    if (!state.selectedRepoId) $('#pulls-card').hidden = true;
  }

  async function connectRepo(event) {
    event.preventDefault();
    const url = $('#repo-url').value.trim();
    const token = $('#repo-token').value.trim();
    if (!url) { setStatus($('#repo-status'), 'Enter a GitHub repository URL.', 'error'); return; }
    const button = $('#repo-submit');
    setBusy(button, true, 'Connecting…');
    setStatus($('#repo-status'), 'Verifying repository with GitHub…');
    try {
      const repo = await api('/api/repositories', {
        method: 'POST',
        body: token ? { url, token } : { url },
      });
      $('#repo-form').reset();
      setStatus($('#repo-status'), `Connected ${repo.full_name} (default branch: ${repo.default_branch}).`, 'ok');
      toast(`Connected ${repo.full_name}`, 'ok');
      await loadRepos();
      state.selectedRepoId = repo.id;
      renderRepos();
      await loadPulls(repo.id);
    } catch (err) {
      setStatus($('#repo-status'), err.message, 'error');
    } finally {
      setBusy(button, false);
    }
  }

  async function selectRepoForPulls(repoId) {
    state.selectedRepoId = Number(repoId);
    renderRepos();
    await loadPulls(state.selectedRepoId);
  }

  async function loadPulls(repoId) {
    const repo = state.repos.find((r) => r.id === repoId);
    if (!repo) return;
    const card = $('#pulls-card');
    card.hidden = false;
    $('#pulls-title').textContent = `Pull requests — ${repo.full_name}`;
    $('#pulls-sub').textContent = 'Choose a pull request and a review mode.';
    setStatus($('#pulls-status'), 'Loading pull requests from GitHub…');
    $('#pulls-list').innerHTML = '';
    try {
      const stateFilter = $('#pulls-state').value;
      const pulls = await api(`/api/repositories/${repoId}/pulls?state=${encodeURIComponent(stateFilter)}`);
      state.pulls = pulls;
      setStatus($('#pulls-status'), '');
      renderPulls(pulls);
      card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (err) {
      $('#pulls-list').innerHTML = '';
      setStatus($('#pulls-status'), err.message, 'error');
    }
  }

  function renderPulls(pulls) {
    const container = $('#pulls-list');
    if (!pulls.length) {
      container.innerHTML = `
        <div class="empty">
          <strong>No pull requests found</strong>
          Try changing the state filter or check that the repository has pull requests.
        </div>`;
      return;
    }
    container.innerHTML = `
      <div class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>#</th>
              <th>Pull request</th>
              <th>State</th>
              <th class="num">Changes</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${pulls.map((pull) => `
              <tr>
                <td class="mono">#${esc(pull.number)}</td>
                <td>
                  <div class="title-cell">${esc(pull.title)}</div>
                  <div class="sub-cell">by ${esc(pull.author)} · ${esc(pull.head_ref || '')}${pull.base_ref ? ' → ' + esc(pull.base_ref) : ''}</div>
                </td>
                <td><span class="badge ${pull.state === 'open' ? 'badge-green' : ''}">${esc(pull.state)}</span></td>
                <td class="num"><span class="sub-cell">+${esc(pull.additions)} / −${esc(pull.deletions)} · ${esc(pull.changed_files)} files</span></td>
                <td style="text-align:right">
                  <button class="btn btn-primary btn-small" data-action="pr-review" data-pr="${esc(pull.number)}">Review</button>
                </td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>`;
  }

  async function reviewPull(button, pullNumber) {
    const repoId = state.selectedRepoId;
    if (!repoId) return;
    const mode = $('#pr-mode').value;
    setBusy(button, true, 'Reviewing…');
    setStatus($('#pulls-status'), `Reviewing PR #${pullNumber} in mode “${modeLabel(mode)}”. Static analysis, indexing and the agent loop can take a moment…`);
    try {
      const result = await api(`/api/repositories/${repoId}/reviews`, {
        method: 'POST',
        body: { pull_number: Number(pullNumber), mode, max_steps: 3 },
      });
      setStatus($('#pulls-status'), '');
      toast(`Review complete — ${result.comments.length} finding${result.comments.length === 1 ? '' : 's'}`, 'ok');
      await loadReviews();
      openReview(result, true);
    } catch (err) {
      setStatus($('#pulls-status'), err.message, 'error');
      setBusy(button, false);
    }
  }

  async function deleteRepo(repoId, name) {
    if (!window.confirm(`Remove ${name} from RepoPilot? Existing review history is kept.`)) return;
    try {
      await api(`/api/repositories/${repoId}`, { method: 'DELETE' });
      toast(`Removed ${name}`, 'ok');
      if (state.selectedRepoId === Number(repoId)) {
        state.selectedRepoId = null;
        $('#pulls-card').hidden = true;
      }
      await loadRepos();
      renderRepos();
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  // ------------------------------------------------------------------ demo
  async function runDemo() {
    const button = $('#demo-run');
    const mode = $('#demo-mode').value;
    const status = $('#demo-status');
    setBusy(button, true, 'Running demo review…');
    setStatus(status, `Running the bundled demo pull request in mode “${modeLabel(mode)}”…`);
    try {
      const result = await api('/api/demo/reviews', { method: 'POST', body: { mode, max_steps: 3 } });
      setStatus(status, '');
      toast(`Demo review complete — ${result.comments.length} finding${result.comments.length === 1 ? '' : 's'}`, 'ok');
      await loadReviews();
      openReview(result, true);
    } catch (err) {
      setStatus(status, err.message, 'error');
    } finally {
      setBusy(button, false);
    }
  }

  // --------------------------------------------------------------- reviews
  async function loadReviews() {
    try {
      const data = await api('/api/reviews?limit=50');
      state.reviews = data.items || [];
      state.reviewsTotal = data.total ?? state.reviews.length;
    } catch (err) {
      state.reviews = [];
      state.reviewsTotal = 0;
      toast(err.message, 'error');
    }
  }

  function showReviewHistory() {
    state.currentReview = null;
    $('#review-detail').hidden = true;
    $('#reviews-history').hidden = false;
    renderReviewsTable($('#reviews-list'), state.reviews, false);
  }

  async function refreshReviewsView() {
    await loadReviews();
    if (state.view === 'reviews') {
      if (state.currentReview) {
        // keep the open detail; history table refreshes in the background
      } else {
        showReviewHistory();
      }
    }
    if (state.view === 'dashboard') renderDashboard();
  }

  async function openReview(resultOrId, alreadyLoaded = false) {
    let result = resultOrId;
    try {
      if (!alreadyLoaded) {
        setStatus($('#demo-status'), '');
        result = await api(`/api/reviews/${encodeURIComponent(resultOrId)}`);
      }
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
    state.currentReview = result;
    // Ensure we are on the reviews view.
    if (state.view !== 'reviews') {
      state.view = 'reviews';
      $$('.nav-link').forEach((link) => link.classList.toggle('active', link.dataset.view === 'reviews'));
      $$('.view').forEach((section) => { section.hidden = section.id !== 'view-reviews'; });
    }
    $('#reviews-history').hidden = true;
    const detail = $('#review-detail');
    detail.hidden = false;
    detail.innerHTML = renderReviewDetail(result);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function renderReviewDetail(result) {
    const comments = result.comments || [];
    const staticFindings = result.static_findings || [];
    const steps = result.agent?.steps || [];
    const context = result.retrieved_context || [];
    const validation = result.validation || {};
    const metrics = result.metrics || {};
    const highCritical = comments.filter((c) => c.severity === 'critical' || c.severity === 'high').length;
    const dropped = (validation.dropped_invalid || 0) + (validation.dropped_out_of_scope || 0) +
      (validation.dropped_no_evidence || 0) + (validation.dropped_duplicate || 0);
    const title = result.pull_title || (result.pull_number ? `Pull request #${result.pull_number}` : 'Review');
    const repoLabel = result.repo_full_name + (result.pull_number ? ` #${result.pull_number}` : '');

    const metricTiles = `
      <div class="metric-grid">
        <div class="metric-tile"><div class="metric-label">Findings</div><div class="metric-value">${esc(comments.length)}</div><div class="metric-note">After validation &amp; dedupe</div></div>
        <div class="metric-tile"><div class="metric-label">High + critical</div><div class="metric-value">${esc(highCritical)}</div><div class="metric-note">${esc(comments.filter((c) => c.severity === 'medium').length)} medium · ${esc(comments.filter((c) => c.severity === 'low' || c.severity === 'info').length)} low/info</div></div>
        <div class="metric-tile"><div class="metric-label">Static warnings</div><div class="metric-value">${esc(staticFindings.length)}</div><div class="metric-note">Ruff + Bandit on added lines</div></div>
        <div class="metric-tile"><div class="metric-label">Retrieved chunks</div><div class="metric-value">${esc(context.length)}</div><div class="metric-note">Top-k repository context</div></div>
        <div class="metric-tile"><div class="metric-label">Agent steps</div><div class="metric-value">${esc(steps.length)} / ${esc(result.agent?.max_steps ?? 3)}</div><div class="metric-note">${esc(result.agent?.stopped_reason || '—')}</div></div>
        <div class="metric-tile"><div class="metric-label">Validation drops</div><div class="metric-value">${esc(dropped)}</div><div class="metric-note">${esc(validation.retained ?? comments.length)} retained</div></div>
      </div>`;

    const findingsPanel = comments.length ? comments.map((comment, index) => `
      <div class="comment-card">
        <div class="comment-head">
          <div>
            <div class="comment-meta">
              <span class="severity ${sevClass(comment.severity)}">${esc(comment.severity)}</span>
              <span class="chip chip-cat">${esc(comment.category)}</span>
              <span class="chip ${comment.source === 'static' ? 'chip-static' : 'chip-llm'}">${comment.source === 'static' ? 'static' : 'llm'}${comment.rule_id ? ' · ' + esc(comment.rule_id) : ''}</span>
              <span class="comment-loc">${esc(comment.file_path)}:${esc(comment.line)}${comment.end_line && comment.end_line !== comment.line ? '–' + esc(comment.end_line) : ''}</span>
            </div>
            <h4 class="comment-title" style="margin-top:.45rem">${esc(index + 1)}. ${esc(comment.title)}</h4>
          </div>
          <span class="confidence">confidence ${esc(Number(comment.confidence).toFixed(2))}</span>
        </div>
        <p class="comment-body">${esc(comment.body)}</p>
        ${comment.suggestion ? `<div class="comment-section"><div class="suggestion-box"><span class="section-label">Suggested fix</span>${esc(comment.suggestion)}</div></div>` : ''}
        ${(comment.evidence || []).length ? `<div class="comment-section"><span class="section-label">Evidence</span><ul class="evidence-list">${comment.evidence.map((ev) => `<li>${esc(ev)}</li>`).join('')}</ul></div>` : ''}
      </div>`).join('') : `
      <div class="empty"><strong>No findings retained</strong>The reviewed changes passed all configured checks and validators.</div>`;

    const tracePanel = `
      <div class="kv" style="margin-bottom:.8rem">
        <div class="kv-item"><div class="k">Provider</div><div class="v">${esc(result.agent?.provider || result.provider || '—')}</div></div>
        <div class="kv-item"><div class="k">Model</div><div class="v">${esc(result.agent?.model || result.model || 'n/a')}</div></div>
        <div class="kv-item"><div class="k">Steps used</div><div class="v">${esc(steps.length)} / ${esc(result.agent?.max_steps ?? 3)}</div></div>
        <div class="kv-item"><div class="k">Stopped reason</div><div class="v">${esc(result.agent?.stopped_reason || '—')}</div></div>
        <div class="kv-item"><div class="k">Context requests</div><div class="v">${esc((steps || []).filter((s) => s.action === 'request_context').length)}</div></div>
        <div class="kv-item"><div class="k">LLM latency</div><div class="v">${esc(fmtMs(metrics.llm_ms))}</div></div>
      </div>
      ${steps.length ? steps.map((step) => {
        const cls = step.action === 'final' ? 'final' : (step.action === 'request_context' ? '' : 'invalid');
        const parts = [];
        if (step.query) parts.push(`<div class="trace-detail">Query: <span class="trace-query">${esc(step.query)}</span></div>`);
        if ((step.retrieved || []).length) parts.push(`<div class="trace-detail">Retrieved: ${step.retrieved.map((item) => `<code>${esc(item)}</code>`).join(' ')}</div>`);
        if (step.error) parts.push(`<div class="trace-detail" style="color:#b91c1c">Error: ${esc(step.error)}</div>`);
        if (step.raw_excerpt) parts.push(`<details class="context-item" style="margin-top:.4rem"><summary>Raw response excerpt</summary><pre>${esc(step.raw_excerpt)}</pre></details>`);
        return `
          <div class="trace-step ${cls}">
            <div class="trace-index">${esc(step.step)}</div>
            <div>
              <div class="trace-action">${esc(step.action)} ${step.must_final ? '<span class="badge badge-amber">final required</span>' : ''} <span class="sub-cell">· ${esc(fmtMs(step.duration_ms))}</span></div>
              ${parts.join('')}
            </div>
          </div>`;
      }).join('') : '<div class="empty"><strong>No agent steps</strong>Static-only reviews skip the LLM loop.</div>'}`;

    const contextPanel = context.length ? context.map((chunk) => `
      <details class="context-item">
        <summary>
          <code>${esc(chunk.file_path)}:${esc(chunk.start_line)}–${esc(chunk.end_line)}</code>
          <strong>${esc(chunk.qualname || chunk.name)}</strong>
          <span class="chip">${esc(chunk.chunk_type)}</span>
          <span class="badge badge-indigo">score ${esc(Number(chunk.score).toFixed(3))}</span>
          ${chunk.rank ? `<span class="sub-cell">rank ${esc(chunk.rank)}</span>` : ''}
        </summary>
        <pre>${esc(chunk.source)}</pre>
      </details>`).join('') : '<div class="empty"><strong>No repository context retrieved</strong>RAG was disabled for this mode, or the repository had no indexable Python chunks.</div>';

    const drops = validation.drops || [];
    const validationPanel = `
      <div class="kv" style="margin-bottom:.8rem">
        <div class="kv-item"><div class="k">Generated</div><div class="v">${esc(validation.total_generated ?? 0)}</div></div>
        <div class="kv-item"><div class="k">Schema valid</div><div class="v">${esc(validation.schema_valid ?? 0)}</div></div>
        <div class="kv-item"><div class="k">Retained</div><div class="v">${esc(validation.retained ?? comments.length)}</div></div>
        <div class="kv-item"><div class="k">Dropped invalid</div><div class="v">${esc(validation.dropped_invalid ?? 0)}</div></div>
        <div class="kv-item"><div class="k">Out of scope</div><div class="v">${esc(validation.dropped_out_of_scope ?? 0)}</div></div>
        <div class="kv-item"><div class="k">No evidence</div><div class="v">${esc(validation.dropped_no_evidence ?? 0)}</div></div>
        <div class="kv-item"><div class="k">Duplicates merged</div><div class="v">${esc(validation.dropped_duplicate ?? 0)}</div></div>
      </div>
      ${(result.static_errors || []).length ? `<div class="banner banner-danger" style="margin-bottom:.8rem"><strong>Static tool warnings:</strong> ${result.static_errors.map(esc).join(' · ')}</div>` : ''}
      <h4 style="margin:.9rem 0 .4rem">Dropped comments (${esc(drops.length)})</h4>
      ${drops.length ? `
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Reason</th><th>Location</th><th>Title</th><th>Detail</th></tr></thead>
          <tbody>${drops.map((drop) => `
            <tr>
              <td><span class="chip">${esc(drop.reason)}</span></td>
              <td class="mono">${drop.file_path ? esc(drop.file_path) + (drop.line ? ':' + esc(drop.line) : '') : '—'}</td>
              <td>${esc(drop.title || '—')}</td>
              <td class="sub-cell">${esc(drop.detail)}</td>
            </tr>`).join('')}</tbody>
        </table></div>` : '<p class="muted small">No comments were dropped during validation.</p>'}
      <h4 style="margin:1rem 0 .4rem">Static findings (${esc(staticFindings.length)})</h4>
      ${staticFindings.length ? `
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Tool</th><th>Rule</th><th>Location</th><th>Severity</th><th>Category</th><th>Message</th></tr></thead>
          <tbody>${staticFindings.map((finding) => `
            <tr>
              <td><span class="chip">${esc(finding.tool)}</span></td>
              <td class="mono">${esc(finding.rule_id)}</td>
              <td class="mono">${esc(finding.file_path)}:${esc(finding.line)}</td>
              <td><span class="severity ${sevClass(finding.severity)}">${esc(finding.severity)}</span></td>
              <td>${esc(finding.category)}</td>
              <td class="sub-cell">${esc(finding.message)}</td>
            </tr>`).join('')}</tbody>
        </table></div>` : '<p class="muted small">No static findings on added lines.</p>'}`;

    const diffFiles = result.diff?.files || [];
    const diffPanel = diffFiles.length ? diffFiles.map((file) => {
      const lines = [];
      for (const hunk of file.hunks || []) {
        lines.push(`@@ -${hunk.old_start},${hunk.old_lines} +${hunk.new_start},${hunk.new_lines} @@${hunk.section ? ' ' + hunk.section : ''}`);
        for (const line of hunk.lines || []) {
          const prefix = line.kind === 'added' ? '+' : (line.kind === 'deleted' ? '-' : ' ');
          lines.push(prefix + line.content);
        }
      }
      return `
        <details class="context-item" ${file.is_python ? 'open' : ''}>
          <summary>
            <code>${esc(file.new_path || file.old_path || '')}</code>
            <span class="chip">${esc(file.status)}</span>
            <span class="sub-cell">+${esc(file.additions)} / −${esc(file.deletions)}${file.is_python ? ' · Python' : ''}</span>
          </summary>
          <pre>${esc(lines.join('\n'))}</pre>
        </details>`;
    }).join('') : '<div class="empty">No diff data available.</div>';

    return `
      <div class="card">
        <div class="detail-head">
          <div>
            <button class="back-link" data-action="back-history">← Back to reviews</button>
            <div class="detail-title" style="margin-top:.45rem">${esc(repoLabel)} — ${esc(title)}</div>
            <div class="detail-sub">
              <span class="badge badge-indigo">${esc(modeLabel(result.mode))}</span>
              <span class="badge ${result.provider === 'static-only' ? '' : 'badge-green'}">provider: ${esc(result.provider)}${result.model ? ' · ' + esc(result.model) : ''}</span>
              <span class="badge">${esc(fmtDate(result.created_at))}</span>
              <span class="badge">total ${esc(fmtMs(metrics.latency_ms))}</span>
              ${(metrics.indexing_ms || metrics.static_ms || metrics.retrieval_ms) ? `<span class="sub-cell">static ${esc(fmtMs(metrics.static_ms))} · index ${esc(fmtMs(metrics.indexing_ms))} · retrieval ${esc(fmtMs(metrics.retrieval_ms))} · llm ${esc(fmtMs(metrics.llm_ms))} · validation ${esc(fmtMs(metrics.validation_ms))}</span>` : ''}
            </div>
          </div>
          <div class="detail-actions">
            ${result.pull_url ? `<a class="btn btn-ghost btn-small" href="${esc(result.pull_url)}" target="_blank" rel="noopener noreferrer">Open on GitHub ↗</a>` : ''}
            <button class="btn btn-ghost btn-small" data-action="export" data-id="${esc(result.review_id || '')}" data-fmt="md">Export Markdown</button>
            <button class="btn btn-ghost btn-small" data-action="export" data-id="${esc(result.review_id || '')}" data-fmt="json">Export JSON</button>
          </div>
        </div>
      </div>

      ${metricTiles}

      <div class="card">
        <div class="tabs" role="tablist">
          <button class="tab active" data-dtab="findings">Findings <span class="tab-count">${esc(comments.length)}</span></button>
          <button class="tab" data-dtab="trace">Agent trace <span class="tab-count">${esc(steps.length)}</span></button>
          <button class="tab" data-dtab="context">Retrieved context <span class="tab-count">${esc(context.length)}</span></button>
          <button class="tab" data-dtab="validation">Validation &amp; static <span class="tab-count">${esc(staticFindings.length)}</span></button>
          <button class="tab" data-dtab="diff">Diff <span class="tab-count">${esc(diffFiles.length)}</span></button>
        </div>
        <div class="detail-panel" data-panel="findings">${findingsPanel}</div>
        <div class="detail-panel" data-panel="trace" hidden>${tracePanel}</div>
        <div class="detail-panel" data-panel="context" hidden>${contextPanel}</div>
        <div class="detail-panel" data-panel="validation" hidden>${validationPanel}</div>
        <div class="detail-panel" data-panel="diff" hidden>${diffPanel}</div>
      </div>`;
  }

  function switchDetailTab(name) {
    const detail = $('#review-detail');
    $$('.tab', detail).forEach((tab) => tab.classList.toggle('active', tab.dataset.dtab === name));
    $$('.detail-panel', detail).forEach((panel) => { panel.hidden = panel.dataset.panel !== name; });
  }

  async function exportReview(reviewId, format) {
    if (!reviewId) return;
    try {
      const response = await fetch(`/api/reviews/${encodeURIComponent(reviewId)}/export?format=${encodeURIComponent(format)}`, {
        headers: { Authorization: 'Bearer ' + state.token },
      });
      if (!response.ok) throw new Error('Export failed (' + response.status + ')');
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `repopilot-review-${reviewId}.${format}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  // ------------------------------------------------------------ evaluation
  async function loadEvaluation() {
    const body = $('#evaluation-body');
    body.innerHTML = '<div class="card"><div class="empty">Loading evaluation report…</div></div>';
    let payload;
    try {
      payload = await api('/api/evaluation/latest');
    } catch (err) {
      if (err.status === 404) {
        body.innerHTML = `
          <div class="card">
            <div class="empty">
              <strong>No benchmark report generated yet</strong>
              Run the benchmark to compare the four review configurations:<br /><br />
              <code>repopilot benchmark --dataset benchmarks/dataset.json --output reports --provider offline</code><br /><br />
              Replace <code>--provider offline</code> with <code>ollama</code> or <code>openai</code> to measure a real LLM.
            </div>
          </div>`;
      } else {
        body.innerHTML = `<div class="banner banner-danger">${esc(err.message)}</div>`;
      }
      return;
    }
    state.evaluation = payload;
    renderEvaluation(payload);
    await renderCharts(payload.charts || {});
  }

  function renderEvaluation(payload) {
    const results = payload.results || {};
    const configs = results.configs || [];
    const body = $('#evaluation-body');
    const offline = results.provider === 'offline';
    const disclosure = offline
      ? `<div class="banner banner-warn"><strong>Offline rule-based provider — not a language model.</strong> This report was generated with <code>${esc(results.provider)}</code>, which validates the pipeline and benchmark harness only. Re-run with <code>--provider ollama</code> or <code>--provider openai</code> to measure LLM review quality.</div>`
      : `<div class="banner banner-info"><strong>Provider: ${esc(results.provider)}</strong>${results.model ? ` · model <code>${esc(results.model)}</code>` : ''}. Generated ${esc(fmtDate(results.generated_at))}. LLM outputs can vary between runs; keep temperature low and record the model version.</div>`;

    const cards = configs.map((config) => {
      const injected = config.by_source?.injected;
      const hand = config.by_source?.hand_labelled;
      return `
        <div class="eval-card">
          <h4>${esc(config.short_label)}</h4>
          <div class="eval-big">${esc(fmtNum(config.f1))} <small>F1</small></div>
          <div class="eval-row"><span>Precision</span><span>${esc(fmtNum(config.precision))}</span></div>
          <div class="eval-row"><span>Recall</span><span>${esc(fmtNum(config.recall))}</span></div>
          <div class="eval-row"><span>FP / PR</span><span>${esc(fmtNum(config.false_positives_per_pr))}</span></div>
          <div class="eval-row"><span>Mean latency</span><span>${esc(fmtMs(config.mean_latency_ms))}</span></div>
          <div class="eval-row"><span>TP / FP / FN</span><span>${esc(config.tp)} / ${esc(config.fp)} / ${esc(config.fn)}</span></div>
          <div class="eval-row"><span>Injected recall</span><span>${injected ? esc(fmtNum(injected.recall)) + ` (${esc(injected.tp)}/${esc(injected.tp + injected.fn)})` : 'n/a'}</span></div>
          <div class="eval-row"><span>Hand-labelled recall</span><span>${hand ? esc(fmtNum(hand.recall)) + ` (${esc(hand.tp)}/${esc(hand.tp + hand.fn)})` : 'n/a'}</span></div>
        </div>`;
    }).join('');

    const tableRows = configs.map((config) => `
      <tr>
        <td class="title-cell">${esc(config.label)}</td>
        <td class="num">${esc(fmtNum(config.precision, 3))}</td>
        <td class="num">${esc(fmtNum(config.recall, 3))}</td>
        <td class="num">${esc(fmtNum(config.f1, 3))}</td>
        <td class="num">${esc(fmtNum(config.false_positives_per_pr, 3))}</td>
        <td class="num">${esc(fmtMs(config.mean_latency_ms))}</td>
        <td class="num">${esc(fmtMs(config.median_latency_ms))}</td>
        <td class="num">${esc(fmtMs(config.p95_latency_ms))}</td>
        <td class="num">${esc(config.tp)} / ${esc(config.fp)} / ${esc(config.fn)}</td>
        <td class="num">${esc(fmtNum(config.mean_agent_steps))}</td>
      </tr>`).join('');

    const caseResults = results.case_results || [];
    const failures = configs.map((config) => {
      const rows = caseResults.filter((row) => row.config === config.config);
      const missed = rows.flatMap((row) => row.false_negatives || []);
      const falsePositives = rows.flatMap((row) => row.false_positives || []);
      const perCaseRows = rows.map((row) => `
        <tr>
          <td class="mono">${esc(row.case_id)}</td>
          <td><span class="chip">${esc(row.source === 'injected' ? 'injected' : 'hand-labelled')}</span></td>
          <td class="num">${esc(row.tp)}</td>
          <td class="num">${esc(row.fp)}</td>
          <td class="num">${esc(row.fn)}</td>
          <td class="num">${esc(fmtNum(row.precision))}</td>
          <td class="num">${esc(fmtNum(row.recall))}</td>
          <td class="num">${esc(fmtMs(row.latency_ms))}</td>
          <td class="num">${esc(row.agent_steps)}</td>
          <td class="sub-cell">${esc(row.stopped_reason || '—')}</td>
        </tr>`).join('');
      return `
        <details class="context-item" open>
          <summary>
            <strong>${esc(config.short_label)}</strong>
            <span class="badge badge-amber">${esc(missed.length)} missed</span>
            <span class="badge">${esc(falsePositives.length)} false positive${falsePositives.length === 1 ? '' : 's'}</span>
          </summary>
          <div style="padding:.7rem .85rem">
            <div class="fail-group">
              <h4>Missed findings (${esc(missed.length)})</h4>
              ${missed.length ? `<ul class="fail-list missed">${missed.map((label) => `<li><code>${esc(label.id)}</code> · ${esc(label.category)} / ${esc(label.severity)} — <strong>${esc(label.title)}</strong><br /><span class="sub-cell">${esc(label.rationale)}</span></li>`).join('')}</ul>` : '<p class="muted small">None — every expected finding was matched.</p>'}
            </div>
            <div class="fail-group">
              <h4>False positives (${esc(falsePositives.length)})</h4>
              ${falsePositives.length ? `<ul class="fail-list fp">${falsePositives.map((pred) => `<li><code>${esc(pred.file_path)}:${esc(pred.line)}</code> · ${esc(pred.category)} / ${esc(pred.severity)} — <strong>${esc(pred.title)}</strong> <span class="sub-cell">(${esc(pred.source)}${pred.rule_id ? ' · ' + esc(pred.rule_id) : ''})</span></li>`).join('')}</ul>` : '<p class="muted small">No unmatched predictions.</p>'}
            </div>
            <details class="context-item" style="margin-top:.6rem">
              <summary>Per-case results (${esc(rows.length)})</summary>
              <div style="padding:.6rem .8rem">
                <div class="table-wrap"><table class="data">
                  <thead><tr><th>Case</th><th>Source</th><th class="num">TP</th><th class="num">FP</th><th class="num">FN</th><th class="num">Precision</th><th class="num">Recall</th><th class="num">Latency</th><th class="num">Steps</th><th>Stop reason</th></tr></thead>
                  <tbody>${perCaseRows}</tbody>
                </table></div>
              </div>
            </details>
          </div>
        </details>`;
    }).join('');

    body.innerHTML = `
      ${disclosure}
      <div class="eval-cards" style="margin-bottom:1rem">${cards}</div>
      <div class="card" style="margin-bottom:1rem">
        <div class="card-head">
          <h3>Configuration comparison</h3>
          <span class="badge">${esc(results.cases_count)} PRs · ${esc(results.expected_findings)} expected findings · ${esc(results.dataset_name)}</span>
        </div>
        <div class="table-wrap">
          <table class="data">
            <thead>
              <tr><th>Configuration</th><th class="num">Precision</th><th class="num">Recall</th><th class="num">F1</th><th class="num">FP / PR</th><th class="num">Mean latency</th><th class="num">Median</th><th class="num">p95</th><th class="num">TP / FP / FN</th><th class="num">Mean steps</th></tr>
            </thead>
            <tbody>${tableRows}</tbody>
          </table>
        </div>
        <p class="hint">Matching: same file and category, predicted line within ±${esc(results.matching?.line_tolerance ?? 1)} of the expected line, greedy one-to-one by line distance. Embedding backend <code>${esc(results.embedding_backend)}</code> · vector backend <code>${esc(results.vector_backend)}</code> · generated ${esc(fmtDate(results.generated_at))}.</p>
      </div>
      <div class="chart-grid" id="chart-grid" style="margin-bottom:1rem"></div>
      <div class="card" style="margin-bottom:1rem">
        <div class="card-head"><h3>Failure analysis</h3><span class="badge">Per configuration</span></div>
        ${failures}
      </div>
      <div class="card">
        <div class="card-head"><h3>Dataset notes &amp; limitations</h3></div>
        <ul class="fail-list" style="margin:0">${(results.notes || []).map((note) => `<li>${esc(note)}</li>`).join('')}
          <li>The benchmark is a small curated dataset: injected-defect PRs in three bundled mini-projects plus hand-labelled feature PRs with semantic or security bugs. It is not a random sample of real open-source pull requests.</li>
          <li>Latency is wall-clock review time on the machine that ran the benchmark and includes Ruff/Bandit subprocess startup, indexing, retrieval, generation and validation.</li>
        </ul>
      </div>`;
  }

  async function renderCharts(charts) {
    const grid = $('#chart-grid');
    if (!grid) return;
    const entries = Object.entries(charts);
    if (!entries.length) {
      grid.innerHTML = '<div class="card"><div class="empty">No chart images were generated with this report.</div></div>';
      return;
    }
    grid.innerHTML = entries.map(([name]) => `<div class="chart-box" data-chart="${esc(name)}"><div class="empty">Loading chart…</div></div>`).join('');
    for (const [name, url] of entries) {
      try {
        const response = await fetch(url, { headers: { Authorization: 'Bearer ' + state.token } });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const svg = await response.text();
        const box = grid.querySelector(`[data-chart="${CSS.escape(name)}"]`);
        if (box) box.innerHTML = svg;
      } catch (err) {
        const box = grid.querySelector(`[data-chart="${CSS.escape(name)}"]`);
        if (box) box.innerHTML = `<div class="empty">Could not load ${esc(name)}: ${esc(err.message)}</div>`;
      }
    }
  }

  // ------------------------------------------------------------- delegation
  function bindEvents() {
    $$('.auth-tab').forEach((tab) => tab.addEventListener('click', () => setAuthMode(tab.dataset.authTab)));
    $('#auth-form').addEventListener('submit', submitAuth);
    $('#logout-btn').addEventListener('click', () => logout('Signed out.'));

    $$('.nav-link').forEach((link) => link.addEventListener('click', () => {
      if (link.dataset.view === 'reviews') { loadReviews().then(() => showReviewHistory()); }
      showView(link.dataset.view);
    }));
    $$('[data-goto]').forEach((button) => button.addEventListener('click', () => showView(button.dataset.goto)));

    $('#demo-run').addEventListener('click', runDemo);
    $('#repo-form').addEventListener('submit', connectRepo);
    $('#pulls-refresh').addEventListener('click', () => { if (state.selectedRepoId) loadPulls(state.selectedRepoId); });
    $('#pulls-state').addEventListener('change', () => { if (state.selectedRepoId) loadPulls(state.selectedRepoId); });
    $('#reviews-refresh').addEventListener('click', async () => {
      await loadReviews();
      if (state.currentReview) {
        try {
          const fresh = await api(`/api/reviews/${encodeURIComponent(state.currentReview.review_id)}`);
          openReview(fresh, true);
        } catch (err) { toast(err.message, 'error'); }
      } else {
        showReviewHistory();
      }
    });
    $('#eval-refresh').addEventListener('click', loadEvaluation);

    document.addEventListener('click', async (event) => {
      const tab = event.target.closest('[data-dtab]');
      if (tab) { switchDetailTab(tab.dataset.dtab); return; }
      const actionEl = event.target.closest('[data-action]');
      if (!actionEl) return;
      const action = actionEl.dataset.action;
      if (action === 'open-review') {
        openReview(actionEl.dataset.id);
      } else if (action === 'back-history') {
        showReviewHistory();
      } else if (action === 'export') {
        exportReview(actionEl.dataset.id, actionEl.dataset.fmt);
      } else if (action === 'repo-pulls') {
        await selectRepoForPulls(actionEl.dataset.id);
      } else if (action === 'repo-delete') {
        await deleteRepo(Number(actionEl.dataset.id), actionEl.dataset.name);
      } else if (action === 'pr-review') {
        await reviewPull(actionEl, actionEl.dataset.pr);
      }
    });
  }

  // ------------------------------------------------------------------- boot
  async function boot() {
    bindEvents();
    await loadPublicConfig();
    if (state.token) {
      try {
        const user = await api('/api/auth/me');
        await enterApp(user);
        return;
      } catch (err) {
        state.token = '';
        localStorage.removeItem(TOKEN_KEY);
      }
    }
    $('#auth-view').hidden = false;
    $('#main-view').hidden = true;
    setAuthMode('login');
  }

  boot();
})();
