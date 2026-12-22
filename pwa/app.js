(() => {
  const TOKEN_KEY = 'agy_remote_token';
  const state = {
    token: localStorage.getItem(TOKEN_KEY) || '',
    tab: 'inbox',
    bedsideMode: false,
    hookPolicy: {},
    machineName: '',
    info: null,
    inbox: [],
    liveTasks: [],
    liveTasksCollapsed: false,
    projects: [],
    sessions: [],
    activities: [],
    acpSessions: [],
    acpStatus: {},
    acpCatalog: null,
    activeAcpId: null,
    inboxSubTab: 'requests',
    notifFilter: 'all',
    unreadNotifs: 0,
    suggestionsCache: {},
    chatSubTab: 'live',
    creatingAcp: false,
    sendingAcpPrompt: false,
    loadingAcpId: null,
    inFlightDecisions: new Set(),
    selectedOptions: {},
    inboxDrafts: {},
    lastLiveTasksSig: '',
    sheetStack: [],
    screenStatus: null,
    screenSheetUpdater: null,
    usageSummary: null,
    usageAckLevel: localStorage.getItem('agy_usage_ack') || '',
    usageSheetUpdater: null,
    ws: null,
    wsReconnectTimer: null,
  };

  const QUICK_PROMPTS = [
    'Rulează testele și repară erorile',
    'Fă un rezumat scurt al progresului',
    'Verifică bug-uri și git diff',
    'Pregătește commit',
    '/plan',
  ];

  const $ = (id) => document.getElementById(id);

  // Crisp inline SVG snippets (zero emojis)
  const SVG = {
    chevron: '<svg class="ic ic-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>',
    branch: '<svg class="ic ic-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="6" y1="3" x2="6" y2="15"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/></svg>',
    checkDone: '<svg class="ic ic-sm" style="color:var(--green)" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="9 12 11.2 14.2 15.5 9.8"/></svg>',
    checkProg: '<svg class="ic ic-sm" style="color:var(--amber)" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>',
    checkPend: '<svg class="ic ic-sm" style="color:var(--text-3)" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/></svg>',
    file: '<svg class="ic ic-sm" style="color:var(--text-2)" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
    folder: '<svg class="ic ic-sm" style="color:var(--amber)" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>',
    tool: '<svg class="ic ic-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
    x: '<svg class="ic ic-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    check: '<svg class="ic ic-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
    plus: '<svg class="ic ic-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
    search: '<svg class="ic ic-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>',
  };

  async function copyText(text, label = 'Copiat') {
    const val = String(text ?? '');
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(val);
      } else {
        throw new Error('fallback');
      }
      showToast(label);
    } catch {
      try {
        const ta = document.createElement('textarea');
        ta.value = val;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
        showToast(label);
      } catch {
        showToast('Nu s-a putut copia');
      }
    }
  }

  function wireQuickTray(btnEl, trayEl, inputEl) {
    if (!btnEl || !trayEl || !inputEl) return;
    trayEl.innerHTML = '';
    QUICK_PROMPTS.forEach((p) => {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'quick-chip';
      chip.textContent = p;
      chip.onclick = () => {
        inputEl.value = p;
        resizeComposerTextarea(inputEl);
        trayEl.classList.add('hidden');
        btnEl.classList.remove('open');
        inputEl.focus();
      };
      trayEl.appendChild(chip);
    });
    btnEl.onclick = () => {
      const willOpen = trayEl.classList.contains('hidden');
      trayEl.classList.toggle('hidden', !willOpen);
      btnEl.classList.toggle('open', willOpen);
    };
  }

  function resizeComposerTextarea(el) {
    if (!el || el.tagName !== 'TEXTAREA') return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(132, Math.max(34, el.scrollHeight))}px`;
  }

  function wireMultilineTextarea(ta, onCmdEnter = null) {
    if (!ta) return;
    ta.addEventListener('input', () => resizeComposerTextarea(ta));
    ta.addEventListener('keydown', (e) => {
      // Never auto-submit on plain Enter/Return (prevents accidental sends on iPhone!)
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && typeof onCmdEnter === 'function') {
        e.preventDefault();
        onCmdEnter();
      }
    });
    resizeComposerTextarea(ta);
  }

  function buildToolFold(text, status = 'done') {
    const det = document.createElement('details');
    det.className = 'msg-tool-fold';
    const firstLine = String(text || 'tool').replace(/\s+/g, ' ').trim();
    const short = firstLine.length > 52 ? firstLine.slice(0, 52) + '…' : firstLine;
    const stDot =
      status === 'completed' || status === 'done'
        ? 'var(--green)'
        : status === 'failed' || status === 'error'
        ? 'var(--red)'
        : 'var(--amber)';
    det.innerHTML = `
      <summary>
        ${SVG.tool}
        <span class="tool-one-line">${esc(short)}</span>
        <span class="tool-st-dot" style="background:${stDot}"></span>
      </summary>
      <pre>${esc(text)}</pre>
    `;
    return det;
  }

  function buildAssistantBubble(text) {
    const wrap = document.createElement('div');
    wrap.className = 'msg-wrap';
    const div = document.createElement('div');
    div.className = 'msg msg-assistant md-body';
    div.innerHTML = renderMarkdown(text);
    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = 'msg-copy-btn';
    copyBtn.textContent = 'Copiază';
    copyBtn.onclick = () => copyText(text, 'Răspuns copiat');
    wrap.appendChild(div);
    wrap.appendChild(copyBtn);
    return wrap;
  }

  function syncSelectOptions(selectEl, items, currentValue) {
    if (!selectEl) return;
    const list = Array.isArray(items) ? items : [];
    selectEl.classList.toggle('hidden', list.length === 0);
    if (!list.length) return;
    const sig = list.map((x) => `${x.id}:${x.name}`).join('|');
    if (selectEl.dataset.sig !== sig) {
      selectEl.innerHTML = list
        .map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`)
        .join('');
      selectEl.dataset.sig = sig;
    }
    if (currentValue && document.activeElement !== selectEl) {
      selectEl.value = currentValue;
    }
  }

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function relTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    const diff = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
    if (diff < 60) return 'acum';
    if (diff < 3600) return `${Math.floor(diff / 60)}m`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
    return `${Math.floor(diff / 86400)}z`;
  }

  // Lightweight safe Markdown renderer for artifacts & assistant replies
  function renderMarkdown(md) {
    const src = String(md || '');
    const blocks = src.split(/```([\s\S]*?)```/g);
    let html = '';
    for (let i = 0; i < blocks.length; i++) {
      if (i % 2 === 1) {
        const lines = blocks[i].replace(/^\r?\n/, '').split('\n');
        if (lines.length > 1 && /^[a-zA-Z0-9_-]{1,16}$/.test(lines[0].trim())) lines.shift();
        html += `<pre><code>${esc(lines.join('\n'))}</code></pre>`;
        continue;
      }
      const lines = blocks[i].split('\n');
      let inList = false;
      for (const raw of lines) {
        const ln = raw.trimEnd();
        const fmt = (s) =>
          esc(s)
            .replace(/`([^`]+)`/g, '<code>$1</code>')
            .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

        if (/^#{1,3}\s+/.test(ln)) {
          if (inList) { html += '</ul>'; inList = false; }
          const lvl = ln.match(/^#+/)[0].length;
          html += `<h${lvl}>${fmt(ln.replace(/^#+\s+/, ''))}</h${lvl}>`;
        } else if (/^\s*[-*]\s+/.test(ln)) {
          if (!inList) { html += '<ul>'; inList = true; }
          html += `<li>${fmt(ln.replace(/^\s*[-*]\s+/, ''))}</li>`;
        } else if (!ln.trim()) {
          if (inList) { html += '</ul>'; inList = false; }
        } else {
          if (inList) { html += '</ul>'; inList = false; }
          html += `<p>${fmt(ln)}</p>`;
        }
      }
      if (inList) html += '</ul>';
    }
    return html || `<p>${esc(src)}</p>`;
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), 2400);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
    if (state.token) headers['Authorization'] = `Bearer ${state.token}`;
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    if (res.status === 401) {
      logout(false);
      throw new Error('Unauthorized');
    }
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        detail = j.detail || detail;
      } catch {}
      throw new Error(detail);
    }
    const ct = res.headers.get('content-type') || '';
    return ct.includes('application/json') ? res.json() : res.text();
  }

  // ── Pairing ───────────────────────────────────────────────────────────────
  async function exchangePairCode(code) {
    const errEl = $('pair-error');
    errEl.classList.add('hidden');
    try {
      const res = await fetch('/api/pair/exchange', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          code: code.trim(),
          device_name: navigator.userAgent.includes('iPhone') ? 'iPhone Safari' : 'Mobile Web',
        }),
      });
      if (!res.ok) throw new Error('Cod invalid. Verifică codul de pe laptop.');
      const data = await res.json();
      state.token = data.token;
      localStorage.setItem(TOKEN_KEY, data.token);
      history.replaceState({}, '', window.location.pathname + window.location.hash);
      await bootApp();
    } catch (e) {
      errEl.textContent = e.message;
      errEl.classList.remove('hidden');
      $('pair-screen').classList.remove('hidden');
      $('app-shell').classList.add('hidden');
    }
  }

  function logout(notify = true) {
    state.token = '';
    localStorage.removeItem(TOKEN_KEY);
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    $('app-shell').classList.add('hidden');
    $('pair-screen').classList.remove('hidden');
    if (notify) showToast('Deconectat');
  }

  // ── WebSocket (incremental streaming) ─────────────────────────────────────
  function connectWS() {
    if (!state.token) return;
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws?token=${encodeURIComponent(state.token)}`);
    state.ws = ws;

    ws.onopen = () => {
      $('conn-dot').className = 'status-dot online';
      clearTimeout(state.wsReconnectTimer);
    };

    ws.onclose = () => {
      $('conn-dot').className = 'status-dot offline';
      if (state.token) {
        state.wsReconnectTimer = setTimeout(connectWS, 2500);
      }
    };

    ws.onmessage = (ev) => {
      try {
        handleWsEvent(JSON.parse(ev.data));
      } catch {}
    };
  }

  function handleWsEvent(msg) {
    if (msg.type === 'inbox_updated') {
      loadInbox();
      if (msg.data?.item?.status === 'pending') {
        showToast(msg.data.item.title);
      }
    } else if (msg.type === 'mode_changed') {
      state.bedsideMode = !!msg.data.bedside_mode;
      state.hookPolicy = msg.data.hook_policy || state.hookPolicy;
      renderModeUI();
    } else if (msg.type === 'activity_event') {
      state.activities.unshift(msg.data);
      state.activities = state.activities.slice(0, 100);
      if (!(state.tab === 'inbox' && state.inboxSubTab === 'notifs')) {
        state.unreadNotifs += 1;
      }
      renderActivity();
      renderInboxNotifications();
      if (['progress', 'turn_stopped', 'session_start', 'acp_event'].includes(msg.data?.kind)) {
        scheduleLiveTasksRefresh();
      }
    } else if (msg.type === 'activity_cleared') {
      state.activities = [];
      state.unreadNotifs = 0;
      renderActivity();
      renderInboxNotifications();
    } else if (msg.type === 'acp_update') {
      applyAcpDelta(msg.data);
      if (state.tab === 'inbox') scheduleLiveTasksRefresh();
    } else if (msg.type === 'acp_session_updated') {
      const s = state.acpSessions.find((x) => x.session_id === msg.data?.session_id);
      if (s) {
        if (msg.data?.title) s.title = msg.data.title;
        if (msg.data?.current_model_id) s.current_model_id = msg.data.current_model_id;
        if (msg.data?.current_mode_id) s.current_mode_id = msg.data.current_mode_id;
        if (state.tab === 'chat') renderAcp(false);
      }
    } else if (msg.type === 'session_prefs_updated') {
      // Sync live model/mode selects if that laptop session sheet is currently open
      const openM = document.getElementById('sheet-session-model');
      const openMode = document.getElementById('sheet-session-mode');
      if (openM && openM.dataset.sessionId === msg.data?.session_id && msg.data?.current_model_id) {
        openM.value = msg.data.current_model_id;
      }
      if (openMode && openMode.dataset.sessionId === msg.data?.session_id && msg.data?.current_mode_id) {
        openMode.value = msg.data.current_mode_id;
      }
    } else if (msg.type === 'screen_status') {
      state.screenStatus = msg.data;
      renderScreenBadge();
      if (state.screenSheetUpdater) state.screenSheetUpdater(msg.data);
    } else if (msg.type === 'usage_alert') {
      state.usageAckLevel = '';
      localStorage.removeItem('agy_usage_ack');
      showToast(msg.data?.title || 'Alertă consum AI');
      loadInfo().catch(() => {});
      if (state.usageSheetUpdater) state.usageSheetUpdater();
    } else if (msg.type === 'usage_updated') {
      state.usageSummary = msg.data || state.usageSummary;
      if (state.usageSummary?.level === 'ok') {
        state.usageAckLevel = '';
        localStorage.removeItem('agy_usage_ack');
      }
      renderUsageBadge();
    } else if (
      msg.type === 'acp_turn_started' ||
      msg.type === 'acp_turn_finished' ||
      msg.type === 'acp_turn_error' ||
      msg.type === 'acp_session_created' ||
      msg.type === 'acp_session_deleted'
    ) {
      loadAcpSessions(false);
      scheduleLiveTasksRefresh();
    }
  }

  function applyAcpDelta(d) {
    const sess = state.acpSessions.find((s) => s.session_id === d.session_id);
    if (!sess) {
      loadAcpSessions();
      return;
    }
    const uType = d.update_type || '';
    const delta = d.delta || '';
    if (uType === 'agent_message_chunk' || uType === 'agent_message') {
      const last = sess.messages[sess.messages.length - 1];
      if (last && last.role === 'assistant') last.text += delta;
      else sess.messages.push({ role: 'assistant', text: delta, timestamp: new Date().toISOString(), tool_name: '', status: '' });
    } else if (uType === 'agent_thought_chunk' || uType === 'agent_thought') {
      const last = sess.messages[sess.messages.length - 1];
      if (last && last.role === 'thought') last.text += delta;
      else sess.messages.push({ role: 'thought', text: delta, timestamp: new Date().toISOString(), tool_name: '', status: '' });
    } else if (uType === 'tool_call' || uType === 'tool_call_update') {
      const tid = d.update?.toolCallId || '';
      const title = d.update?.title || d.update?.name || d.update?.kind || 'tool';
      const status = d.update?.status || 'running';
      const prev = tid ? [...sess.messages].reverse().find((m) => m.role === 'tool' && m.tool_call_id === tid) : null;
      if (prev) {
        if (title && title !== 'tool') prev.text = title;
        prev.status = status;
      } else {
        sess.messages.push({ role: 'tool', text: title, timestamp: new Date().toISOString(), tool_name: d.update?.name || '', status, tool_call_id: tid });
      }
    }
    if (d.session_id === state.activeAcpId && state.tab === 'chat') {
      const nearBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 160;
      renderAcp(nearBottom);
    }
  }

  // ── Data Loaders ──────────────────────────────────────────────────────────
  let infoInFlight = null;
  async function loadInfo() {
    if (infoInFlight) return infoInFlight;
    infoInFlight = (async () => {
      try {
        const data = await api('/api/info');
        state.info = data;
        state.machineName = data.machine_name;
        state.bedsideMode = !!data.bedside_mode;
        state.hookPolicy = data.hook_policy || {};
        state.acpStatus = data.acp || {};
        state.screenStatus = data.screen || state.screenStatus;
        state.usageSummary = data.usage || state.usageSummary;
        const hostLabel = data.network?.tailscale_serve_active ? 'Tailscale HTTPS' : (data.network?.lan_ip || 'LAN');
        const bat = data.system?.battery_pct;
        const batStr = bat !== null && bat !== undefined ? ` · Bat ${bat}%${data.system?.ac_online ? ' AC' : ''}` : '';
        $('machine-subtitle').textContent = `${hostLabel}${batStr}`;
        renderModeUI();
        renderScreenBadge();
        renderUsageBadge();
        renderServerInfo();
        renderSystemTelemetry();
      } finally {
        infoInFlight = null;
      }
    })();
    return infoInFlight;
  }

  let inboxInFlight = null;
  async function loadInbox() {
    if (inboxInFlight) return inboxInFlight;
    inboxInFlight = (async () => {
      try {
        const data = await api('/api/inbox');
        state.inbox = data.items || [];
        renderInbox();
      } finally {
        inboxInFlight = null;
      }
    })();
    return inboxInFlight;
  }

  let liveTasksTimer = null;
  let liveTasksInFlight = null;
  function scheduleLiveTasksRefresh() {
    if (liveTasksTimer) return;
    liveTasksTimer = setTimeout(() => {
      liveTasksTimer = null;
      loadLiveTasks().catch(() => {});
    }, 1100);
  }

  async function loadLiveTasks() {
    if (liveTasksInFlight) return liveTasksInFlight;
    liveTasksInFlight = (async () => {
      try {
        const data = await api('/api/tasks/live');
        state.liveTasks = data.tasks || [];
        renderLiveTasks();
      } catch {
        // ignore transiently
      } finally {
        liveTasksInFlight = null;
      }
    })();
    return liveTasksInFlight;
  }

  function renderLiveTasks() {
    const box = $('inbox-live-tasks');
    if (!box) return;
    const tasks = state.liveTasks || [];
    const sig = JSON.stringify({ c: state.liveTasksCollapsed, t: tasks });
    if (sig === state.lastLiveTasksSig && box.childElementCount > 0) return;
    state.lastLiveTasksSig = sig;
    const runningCount = tasks.filter((t) => t.is_running).length;
    const totalDone = tasks.reduce((acc, t) => acc + (t.step_done || 0), 0);
    const totalQueued = tasks.reduce((acc, t) => acc + (t.step_queued || 0), 0);
    const totalSteps = tasks.reduce((acc, t) => acc + (t.step_total || 0), 0);

    box.innerHTML = '';
    const head = document.createElement('div');
    head.className = `live-tasks-head${tasks.length === 0 || state.liveTasksCollapsed ? ' idle' : ''}`;

    const dotHtml =
      runningCount > 0
        ? '<span class="live-dot"></span>'
        : tasks.length > 0
          ? '<span class="status-dot" style="background:var(--amber)"></span>'
          : '<span class="status-dot" style="background:var(--text-3)"></span>';

    const headPills = [];
    if (totalSteps > 0) {
      const doneCls = totalDone === totalSteps ? 'tag-ok' : 'tag-muted';
      headPills.push(`<span class="tag ${doneCls} num">✓ ${totalDone}/${totalSteps}</span>`);
    }
    if (totalQueued > 0) {
      headPills.push(`<span class="tag tag-warn num">${totalQueued} în queue</span>`);
    } else if (runningCount > 0 && totalSteps === 0) {
      headPills.push(`<span class="tag tag-ok">${runningCount} live</span>`);
    } else if (tasks.length === 0) {
      headPills.push('<span class="row-sub" style="margin:0;font-size:12px">Niciun task activ acum</span>');
    }

    head.innerHTML = `
      <div class="live-tasks-title">${dotHtml}<span>Taskuri curente</span></div>
      <div style="display:flex;align-items:center;gap:6px">${headPills.join('')}</div>
    `;
    if (tasks.length > 0) {
      head.style.cursor = 'pointer';
      head.onclick = () => {
        state.liveTasksCollapsed = !state.liveTasksCollapsed;
        renderLiveTasks();
      };
    }
    box.appendChild(head);

    if (tasks.length === 0 || state.liveTasksCollapsed) return;

    tasks.forEach((t) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'live-task-row';
      row.style.alignItems = 'flex-start';

      const badges = [];
      const showLiveOverStale = t.is_running && t.stale_completed_steps;
      if (t.step_total > 0 && !showLiveOverStale) {
        const cls = t.all_done ? 'tag-ok' : t.is_running ? 'tag-ok' : 'tag-warn';
        badges.push(`<span class="tag ${cls} num">✓ ${t.step_done}/${t.step_total}</span>`);
      } else {
        badges.push(t.is_running ? '<span class="tag tag-ok">LIVE</span>' : '<span class="tag tag-warn">ÎN CURS</span>');
      }
      if (t.step_queued > 0) {
        badges.push(`<span class="tag tag-muted num">${t.step_queued} în queue</span>`);
      } else if (t.all_done && !t.is_running) {
        badges.push('<span class="tag tag-ok">Gata</span>');
      } else if (t.is_running && t.step_total > 0 && !showLiveOverStale) {
        badges.push('<span class="tag tag-ok">LIVE</span>');
      }

      const pct = t.progress_percent;
      const barHtml =
        t.step_total > 0 && !showLiveOverStale
          ? `<div class="bar-row" style="margin-top:8px"><div class="thin-bar"><div class="thin-bar-fill ${pct >= 100 ? 'complete' : ''}" style="width:${pct ?? 0}%"></div></div><span class="bar-pct num">${pct ?? 0}%</span></div>`
          : '';

      let bodyHtml = '';
      if (t.steps && t.steps.length > 0 && !showLiveOverStale) {
        const itemsHtml = t.steps
          .slice(0, 8)
          .map((st) => {
            const ic = st.status === 'done' ? SVG.checkDone : st.status === 'in_progress' ? SVG.checkProg : SVG.checkPend;
            const cls = st.status === 'done' ? 'done' : st.status === 'in_progress' ? 'in_progress' : 'pending';
            return `<div class="live-step-item ${cls}">${ic}<span>${esc(st.title)}</span></div>`;
          })
          .join('');
        bodyHtml = `<div class="live-steps-list">${itemsHtml}</div>`;
        if (t.detail) {
          bodyHtml += `<div class="live-task-sub" style="margin-top:5px">${esc(t.detail)}</div>`;
        }
      } else {
        const subText = t.detail || (t.title && t.title !== t.current_action ? t.title : '');
        bodyHtml = `
          <div class="live-task-step">${esc(t.current_action || t.title)}</div>
          ${subText ? `<div class="live-task-sub">${esc(subText)}</div>` : ''}
        `;
      }

      row.innerHTML = `
        <div class="row-copy">
          <div class="live-task-meta">
            <span class="live-task-proj">${esc(t.project_name || 'workspace')}</span>
            ${badges.join('')}
            ${t.updated_at ? `<span class="proj-time">${relTime(t.updated_at)}</span>` : ''}
          </div>
          ${bodyHtml}
          ${barHtml}
        </div>
        <div class="row-right" style="margin-top:2px">${SVG.chevron}</div>
      `;
      row.onclick = async () => {
        if (t.kind === 'acp') {
          state.activeAcpId = t.session_id;
          setChatSubTab('live');
          switchTab('chat');
        } else {
          openSessionDetail(t.session_id);
        }
      };
      box.appendChild(row);
    });
  }

  let projectsInFlight = null;
  async function loadProjectsAndSessions() {
    if (projectsInFlight) return projectsInFlight;
    projectsInFlight = (async () => {
      try {
        const [pRes, sRes] = await Promise.all([api('/api/projects'), api('/api/sessions')]);
        state.projects = pRes.projects || [];
        state.sessions = sRes.sessions || [];
        renderProjects();
        renderSessions();
        populateAcpProjectSelect();
      } finally {
        projectsInFlight = null;
      }
    })();
    return projectsInFlight;
  }

  let activityInFlight = null;
  async function loadActivity() {
    if (activityInFlight) return activityInFlight;
    activityInFlight = (async () => {
      try {
        const data = await api('/api/activity');
        state.activities = data.events || [];
        renderActivity();
        renderInboxNotifications();
      } finally {
        activityInFlight = null;
      }
    })();
    return activityInFlight;
  }

  let catalogInFlight = null;
  async function loadAcpCatalog() {
    if (state.acpCatalog && (state.acpCatalog.available_models?.length || state.acpCatalog.available_modes?.length)) {
      return state.acpCatalog;
    }
    if (catalogInFlight) return catalogInFlight;
    catalogInFlight = (async () => {
      try {
        const cat = await api('/api/acp/catalog');
        if (cat && (cat.available_models?.length || cat.available_modes?.length)) {
          state.acpCatalog = cat;
        }
        return cat;
      } catch {
        return state.acpCatalog || { available_models: [], available_modes: [] };
      } finally {
        catalogInFlight = null;
      }
    })();
    return catalogInFlight;
  }

  let acpLoadInFlight = null;
  async function loadAcpSessions(sync = false) {
    if (acpLoadInFlight && !sync) return acpLoadInFlight;
    acpLoadInFlight = (async () => {
      try {
        const data = await api(`/api/acp/sessions${sync ? '?sync=true' : ''}`);
        state.acpSessions = data.sessions || [];
        state.acpStatus = data.status || {};
        const withCat = state.acpSessions.find((s) => s.available_models?.length);
        if (withCat) {
          state.acpCatalog = {
            available_models: withCat.available_models || [],
            available_modes: withCat.available_modes || [],
            current_model_id: withCat.current_model_id || '',
            current_mode_id: withCat.current_mode_id || '',
          };
        }
        if (state.activeAcpId && !state.acpSessions.some((s) => s.session_id === state.activeAcpId)) {
          state.activeAcpId = state.acpSessions[0]?.session_id || null;
        } else if (!state.activeAcpId && state.acpSessions.length > 0) {
          state.activeAcpId = state.acpSessions[0].session_id;
        }
        const active = state.acpSessions.find((s) => s.session_id === state.activeAcpId);
        if (active && active.loaded === false && state.loadingAcpId !== active.session_id) {
          loadAcpSessionHistory(active.session_id, active.cwd);
        }
        renderAcp(false);
      } finally {
        acpLoadInFlight = null;
      }
    })();
    return acpLoadInFlight;
  }

  async function loadAcpSessionHistory(sessionId, cwd) {
    state.loadingAcpId = sessionId;
    renderAcp(false);
    try {
      const loaded = await api(`/api/acp/sessions/${encodeURIComponent(sessionId)}/load?cwd=${encodeURIComponent(cwd || '')}`, { method: 'POST' });
      const idx = state.acpSessions.findIndex((s) => s.session_id === sessionId);
      if (idx >= 0) state.acpSessions[idx] = loaded;
    } catch (e) {
      showToast(`Nu s-a putut încărca sesiunea: ${e.message}`);
    } finally {
      state.loadingAcpId = null;
      renderAcp(true);
    }
  }

  // ── Mode UI ───────────────────────────────────────────────────────────────
  function renderModeUI() {
    const pill = $('bedside-pill');
    const lbl = $('bedside-label');
    const chip = $('exec-mode-chip');
    const execMode = state.hookPolicy.execution_mode || 'turbo';

    if (state.bedsideMode) {
      pill.classList.remove('off');
      pill.classList.add('on');
      lbl.textContent = 'Bedside';
      $('bedside-banner').classList.add('hidden');
    } else {
      pill.classList.remove('on');
      pill.classList.add('off');
      lbl.textContent = 'Birou';
      $('bedside-banner').classList.remove('hidden');
    }

    if (chip) {
      chip.textContent = execMode === 'request_review' ? 'Request Review' : 'Turbo';
      chip.classList.toggle('review', execMode === 'request_review');
    }

    $('set-bedside').checked = !!state.bedsideMode;
    $('set-readonly').checked = state.hookPolicy.auto_allow_readonly_commands !== false;
    $('set-stop-hook').checked = state.hookPolicy.stop_hook_enabled !== false;
    $('set-strict').checked = !!state.hookPolicy.strict_mode;

    $('mode-turbo-btn').classList.toggle('active', execMode !== 'request_review');
    $('mode-review-btn').classList.toggle('active', execMode === 'request_review');
    $('exec-mode-hint').textContent =
      execMode === 'request_review'
        ? 'Request Review: cere aprobare pe telefon pentru comenzi și fișiere + notificări.'
        : 'Turbo: doar notificări la finalizarea taskurilor, întrebări și „ce facem după”.';
  }

  async function saveModePatch(patch) {
    try {
      const res = await api('/api/mode', { method: 'POST', body: JSON.stringify(patch) });
      state.bedsideMode = !!res.bedside_mode;
      state.hookPolicy = res.hook_policy || {};
      renderModeUI();
    } catch (err) {
      renderModeUI();
      showToast(err.message);
    }
  }

  // ── Inbox (Requests + All Notifications) ──────────────────────────────────
  function setInboxSubTab(sub) {
    state.inboxSubTab = sub;
    $('inbox-sub-requests')?.classList.toggle('active', sub === 'requests');
    $('inbox-sub-notifs')?.classList.toggle('active', sub === 'notifs');
    $('inbox-requests-pane')?.classList.toggle('hidden', sub !== 'requests');
    $('inbox-notifs-pane')?.classList.toggle('hidden', sub !== 'notifs');
    if (sub === 'notifs') {
      state.unreadNotifs = 0;
      loadActivity().catch(() => {});
      renderInboxNotifications();
    } else {
      renderInbox();
    }
  }

  function renderInboxNotifications() {
    const subBtn = $('inbox-sub-notifs');
    if (subBtn) {
      subBtn.textContent = state.unreadNotifs > 0 ? `Notificări (${state.unreadNotifs})` : 'Notificări';
    }
    const listEl = $('inbox-notifs-list');
    if (!listEl) return;

    const f = state.notifFilter || 'all';
    const filtered = state.activities.filter((ev) => {
      if (f === 'all') return ev.kind !== 'tool_done';
      if (f === 'tasks') return ['progress', 'turn_stopped', 'acp_event', 'session_start', 'project_action', 'project_created'].includes(ev.kind);
      if (f === 'alerts') return ev.kind === 'usage_alert' || ev.level === 'warning' || ev.level === 'error';
      if (f === 'approvals') return ['approval_requested', 'approval_decided', 'mode', 'pair'].includes(ev.kind);
      return true;
    });

    listEl.innerHTML = '';
    if (!filtered.length) {
      listEl.innerHTML = '<div class="list-row"><span class="row-sub">Nicio notificare în această categorie.</span></div>';
      return;
    }

    filtered.slice(0, 60).forEach((ev) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'list-row clickable';
      btn.style.alignItems = 'flex-start';
      const meta = [ev.project_name, relTime(ev.timestamp)].filter(Boolean).join(' · ');
      btn.innerHTML = `
        <span class="act-dot ${esc(ev.level)}"></span>
        <div class="row-copy">
          <div class="row-title" style="font-size:14px">${esc(ev.title)}</div>
          ${ev.detail ? `<div class="row-sub" style="word-break:break-word">${esc(ev.detail.slice(0, 200))}</div>` : ''}
          ${meta ? `<div class="row-sub num" style="margin-top:3px;font-size:11.5px;color:var(--text-3)">${esc(meta)}</div>` : ''}
        </div>
        <div class="row-right" style="margin-top:2px">${SVG.chevron}</div>
      `;
      btn.onclick = async () => {
        if (ev.kind === 'usage_alert') {
          openUsageSheet();
        } else if (ev.conversation_id && state.acpSessions.some((s) => s.session_id === ev.conversation_id)) {
          state.activeAcpId = ev.conversation_id;
          setChatSubTab('live');
          switchTab('chat');
        } else if (ev.kind === 'acp_event' && ev.conversation_id) {
          state.activeAcpId = ev.conversation_id;
          setChatSubTab('live');
          switchTab('chat');
        } else if (ev.conversation_id && ['turn_stopped', 'progress', 'session_start', 'approval_requested'].includes(ev.kind)) {
          openSessionDetail(ev.conversation_id);
        } else if (ev.project_name) {
          openProjectDetail(ev.project_name);
        } else {
          showToast(ev.title);
        }
      };
      listEl.appendChild(btn);
    });
  }

  function renderInbox() {
    const pending = state.inbox.filter((i) => i.status === 'pending');
    const history = state.inbox.filter((i) => i.status !== 'pending');

    const reqBtn = $('inbox-sub-requests');
    if (reqBtn) {
      reqBtn.textContent = pending.length > 0 ? `Cereri (${pending.length})` : 'Cereri';
    }

    const clearAllBtn = $('clear-inbox-all-btn');
    if (clearAllBtn) {
      clearAllBtn.classList.toggle('hidden', state.inbox.length === 0);
    }

    const badge = $('inbox-badge');
    if (pending.length > 0) {
      badge.textContent = pending.length;
      badge.classList.remove('hidden');
    } else {
      badge.classList.add('hidden');
    }

    const pendingEl = $('inbox-pending-list');
    const pendingById = new Map(pending.map((it) => [it.id, it]));

    // Reconcile pending cards IN PLACE by data-item-id so typing in a card NEVER loses focus or wipes drafts!
    const existingCards = new Map();
    pendingEl.querySelectorAll(':scope > .inbox-card[data-item-id]').forEach((node) => {
      const id = node.dataset.itemId;
      if (!pendingById.has(id)) {
        node.remove();
        delete state.inboxDrafts[id];
      } else {
        existingCards.set(id, node);
      }
    });

    if (pending.length === 0) {
      pendingEl.innerHTML = '';
      $('inbox-empty').classList.remove('hidden');
    } else {
      $('inbox-empty').classList.add('hidden');
      pending.forEach((item, idx) => {
        let card = existingCards.get(item.id);
        if (!card) {
          card = buildApprovalCard(item);
          const refNode = pendingEl.children[idx] || null;
          pendingEl.insertBefore(card, refNode);
        }
      });
    }

    const histSec = $('inbox-history-section');
    const histEl = $('inbox-history-list');
    histEl.innerHTML = '';
    if (history.length > 0) {
      histSec.classList.remove('hidden');
      history.slice(0, 15).forEach((item) => {
        const row = document.createElement('div');
        row.className = 'list-row';
        const ok = item.decision === 'allow' || item.decision === 'answer' || item.decision === 'continue';
        const tagCls = ok ? 'tag-ok' : item.status === 'expired' ? 'tag-warn' : 'tag-err';
        const detail = item.answer_text || (item.selected_options?.length ? item.selected_options.join(', ') : item.project_name || item.source);
        row.innerHTML = `
          <div class="row-copy">
            <div class="row-title">${esc(item.title)}</div>
            <div class="row-sub">${esc(detail)} · <span class="num">${relTime(item.decided_at || item.created_at)}</span></div>
          </div>
          <span class="tag ${tagCls}">${esc(item.decision || item.status)}</span>
        `;
        histEl.appendChild(row);
      });
    } else {
      histSec.classList.add('hidden');
    }
  }

  function buildApprovalCard(item) {
    const card = document.createElement('div');
    const riskCls = item.kind !== 'question' && item.risk_level === 'high' ? 'risk-high' : item.kind !== 'question' && item.risk_level === 'medium' ? 'risk-medium' : '';
    card.className = `inbox-card ${riskCls}`;
    card.dataset.itemId = item.id;

    const kindMap = {
      question: 'Întrebare',
      stop_reply: 'Ce facem după',
      acp_permission: 'Permisiune ACP',
      permission: 'Permisiune',
    };
    const kindLabel = kindMap[item.kind] || 'Cerere';
    const metaParts = [kindLabel];
    if (item.project_name) metaParts.push(item.project_name);

    let html = `
      <div class="inbox-meta">
        <div class="inbox-meta-left">
          <span>${esc(metaParts.join(' · '))}</span>
          ${item.kind !== 'question' && item.risk_level !== 'low' ? `<span class="dot-sep">·</span><span class="risk-tag-${esc(item.risk_level)}">${esc(item.risk_level)}</span>` : ''}
        </div>
        <div class="inbox-meta-right">
          <span class="num">${relTime(item.created_at)}</span>
          <button type="button" class="inbox-dismiss" aria-label="Elimină card" title="Elimină">${SVG.x}</button>
        </div>
      </div>
      <div class="inbox-title">${esc(item.title)}</div>
    `;

    if (item.summary) {
      if (item.kind === 'permission' || item.kind === 'acp_permission') {
        html += `<pre class="code-well">${esc(item.summary)}</pre>`;
      } else {
        html += `<div class="inbox-summary">${esc(item.summary)}</div>`;
      }
    }
    card.innerHTML = html;
    card.querySelector('.inbox-dismiss').onclick = () => dismissInboxItem(item.id, card);

    // 1. ACP Permission options
    if (item.kind === 'acp_permission' && item.options?.length) {
      const stack = document.createElement('div');
      stack.className = 'choice-list';
      item.options.forEach((opt) => {
        const isAllow = opt.kind.toLowerCase().includes('allow');
        const btn = document.createElement('button');
        btn.className = `btn ${isAllow ? 'btn-allow' : 'btn-deny'}`;
        btn.textContent = opt.label;
        btn.onclick = () => sendDecision(item.id, { decision: isAllow ? 'allow' : 'deny', option_id: opt.id }, card);
        stack.appendChild(btn);
      });
      card.appendChild(stack);
      return card;
    }

    // 2. Question or Stop Reply
    if (item.kind === 'question' || item.kind === 'stop_reply') {
      const chosen = new Set(state.selectedOptions[item.id] || []);
      if (item.kind === 'question' && item.options?.length) {
        const stack = document.createElement('div');
        stack.className = 'choice-list';
        item.options.forEach((opt) => {
          const btn = document.createElement('button');
          btn.className = `choice-btn ${chosen.has(opt.label) ? 'selected' : ''}`;
          btn.innerHTML = `<span>${esc(opt.label)}</span>${chosen.has(opt.label) ? SVG.check : ''}`;
          btn.onclick = () => {
            if (item.multi_select) {
              if (chosen.has(opt.label)) chosen.delete(opt.label);
              else chosen.add(opt.label);
              state.selectedOptions[item.id] = Array.from(chosen);
              const isSel = chosen.has(opt.label);
              btn.classList.toggle('selected', isSel);
              btn.innerHTML = `<span>${esc(opt.label)}</span>${isSel ? SVG.check : ''}`;
            } else {
              sendDecision(item.id, { decision: 'answer', answer_text: opt.label, selected_options: [opt.label] }, card);
            }
          };
          stack.appendChild(btn);
        });
        card.appendChild(stack);
      }

      if (item.allow_freeform) {
        const inp = document.createElement('textarea');
        inp.className = 'field-input field-textarea';
        inp.rows = 2;
        inp.setAttribute('enterkeyhint', 'enter');
        inp.placeholder = item.kind === 'stop_reply' ? 'Sau scrie instrucțiunea ta…' : 'Sau scrie un răspuns…';
        if (state.inboxDrafts[item.id]) inp.value = state.inboxDrafts[item.id];
        inp.addEventListener('input', () => {
          state.inboxDrafts[item.id] = inp.value;
        });
        wireMultilineTextarea(inp);

        if (item.kind === 'stop_reply') {
          const sugOpts = (item.options || []).filter((o) => o.kind === 'suggestion');
          const suggestions = sugOpts.length
            ? sugOpts.map((o) => ({ label: o.label, prompt: o.description || o.label }))
            : [
                { label: 'Rulează testele și verifică erorile', prompt: 'Rulează testele și repară orice eroare găsită.' },
                { label: 'Continuă următorul pas din plan', prompt: 'Continuă următorul pas din plan.' },
                { label: 'Verifică git diff și statusul', prompt: 'Verifică git diff și statusul proiectului.' },
              ];
          const sugWrap = document.createElement('div');
          sugWrap.className = 'choice-list';
          suggestions.forEach((s) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'followup-btn';
            btn.innerHTML = `<span>${esc(s.label)}</span>${SVG.chevron}`;
            btn.onclick = () => sendDecision(item.id, { decision: 'continue', answer_text: s.prompt }, card);
            sugWrap.appendChild(btn);
          });
          card.appendChild(sugWrap);
        }

        card.appendChild(inp);

        if (item.kind === 'stop_reply') {
          const row = document.createElement('div');
          row.className = 'btn-split';
          const stopBtn = document.createElement('button');
          stopBtn.className = 'btn btn-secondary';
          stopBtn.textContent = 'Pauză';
          stopBtn.onclick = () => sendDecision(item.id, { decision: 'stop' }, card);

          const contBtn = document.createElement('button');
          contBtn.className = 'btn btn-primary';
          contBtn.textContent = 'Continuă';
          contBtn.onclick = () => {
            if (!inp.value.trim()) return showToast('Scrie o instrucțiune');
            sendDecision(item.id, { decision: 'continue', answer_text: inp.value.trim() }, card);
          };
          row.appendChild(stopBtn);
          row.appendChild(contBtn);
          card.appendChild(row);
        } else {
          const sendBtn = document.createElement('button');
          sendBtn.className = 'btn btn-primary btn-block';
          sendBtn.textContent = 'Trimite răspuns';
          sendBtn.onclick = () => {
            const sel = state.selectedOptions[item.id] || [];
            const txt = inp.value.trim();
            if (!txt && sel.length === 0) return showToast('Alege sau scrie un răspuns');
            sendDecision(item.id, { decision: 'answer', answer_text: txt || sel.join(', '), selected_options: sel }, card);
          };
          card.appendChild(sendBtn);
        }
      }
      return card;
    }

    // 3. Tool Permission
    const note = document.createElement('input');
    note.className = 'field-input';
    note.placeholder = 'Notă opțională…';
    if (state.inboxDrafts[item.id]) note.value = state.inboxDrafts[item.id];
    note.addEventListener('input', () => {
      state.inboxDrafts[item.id] = note.value;
    });
    card.appendChild(note);

    const row = document.createElement('div');
    row.className = 'btn-split';
    const denyBtn = document.createElement('button');
    denyBtn.className = 'btn btn-deny';
    denyBtn.textContent = 'Refuză';
    denyBtn.onclick = () => sendDecision(item.id, { decision: 'deny', answer_text: note.value.trim() || null }, card);

    const allowBtn = document.createElement('button');
    allowBtn.className = 'btn btn-allow';
    allowBtn.textContent = 'Permite';
    allowBtn.onclick = () => sendDecision(item.id, { decision: 'allow', answer_text: note.value.trim() || null }, card);

    row.appendChild(denyBtn);
    row.appendChild(allowBtn);
    card.appendChild(row);
    return card;
  }

  async function sendDecision(id, body, cardEl = null) {
    if (state.inFlightDecisions.has(id)) return;
    state.inFlightDecisions.add(id);
    if (cardEl) cardEl.classList.add('submitting');
    try {
      const res = await api(`/api/inbox/${id}/decide`, { method: 'POST', body: JSON.stringify(body) });
      delete state.inboxDrafts[id];
      if (res?.forwarded_acp_session_id) {
        state.activeAcpId = res.forwarded_acp_session_id;
        showToast('Continuat în Chat live');
        await Promise.all([loadInbox(), loadAcpSessions(false)]);
        setChatSubTab('live');
        switchTab('chat');
      } else {
        showToast('Trimis');
        await loadInbox();
      }
    } catch (e) {
      if (cardEl) cardEl.classList.remove('submitting');
      showToast(e.message);
    } finally {
      state.inFlightDecisions.delete(id);
    }
  }

  async function dismissInboxItem(id, cardEl = null) {
    if (state.inFlightDecisions.has(id)) return;
    state.inFlightDecisions.add(id);
    if (cardEl) cardEl.classList.add('submitting');
    try {
      await api(`/api/inbox/${encodeURIComponent(id)}/dismiss`, { method: 'POST' });
      delete state.inboxDrafts[id];
      showToast('Card eliminat');
      await loadInbox();
    } catch (e) {
      if (cardEl) cardEl.classList.remove('submitting');
      showToast(e.message);
    } finally {
      state.inFlightDecisions.delete(id);
    }
  }

  // ── Projects & Sessions (iOS Grouped Inset Lists) ─────────────────────────
  function renderProjects() {
    const el = $('projects-list');
    el.innerHTML = '';
    if (!state.projects.length) {
      el.innerHTML = '<div class="list-row"><span class="row-sub">Niciun proiect găsit.</span></div>';
      return;
    }
    state.projects.forEach((p) => {
      const btn = document.createElement('button');
      btn.className = 'list-row clickable';
      const pct = p.progress_percent;
      btn.innerHTML = `
        <div class="row-copy">
          <div class="proj-top">
            <div class="proj-name-wrap">
              ${p.active_sessions > 0 ? '<span class="live-dot"></span>' : ''}
              <span class="proj-name">${esc(p.name)}</span>
            </div>
            <span class="proj-time">${relTime(p.updated_at)}</span>
          </div>
          ${p.latest_focus ? `<div class="proj-focus">${esc(p.latest_focus)}</div>` : ''}
          <div class="proj-stats">
            ${p.branch ? `<span class="stat-branch">${SVG.branch}${esc(p.branch)}</span>` : ''}
            ${p.dirty_count > 0 ? `<span class="stat-dirty">${p.dirty_count} modificate</span>` : '<span>Curat</span>'}
            ${p.insertions || p.deletions ? `<span class="stat-add">+${p.insertions}</span><span class="stat-del">-${p.deletions}</span>` : ''}
          </div>
          ${pct !== null && pct !== undefined ? `<div class="bar-row"><div class="thin-bar"><div class="thin-bar-fill ${pct >= 100 ? 'complete' : ''}" style="width:${pct}%"></div></div><span class="bar-pct num">${pct}%</span></div>` : ''}
        </div>
        <div class="row-right">${SVG.chevron}</div>
      `;
      btn.onclick = () => openProjectDetail(p.name);
      el.appendChild(btn);
    });
  }

  function renderSessions() {
    ['sessions-list', 'chat-laptop-list'].forEach((listId) => {
      const el = $(listId);
      if (!el) return;
      el.innerHTML = '';
      if (!state.sessions.length) {
        el.innerHTML = '<div class="list-row"><span class="row-sub">Nicio sesiune încă.</span></div>';
        return;
      }
      state.sessions.slice(0, 15).forEach((s) => {
        const btn = document.createElement('button');
        btn.className = 'list-row clickable';
        const meta = [s.project_name || 'workspace'];
        if (s.step_total) meta.push(`${s.step_done}/${s.step_total} pași`);
        if (s.artifact_count) meta.push(`${s.artifact_count} artefacte`);
        meta.push(relTime(s.updated_at));
        btn.innerHTML = `
          <div class="row-copy">
            <div class="proj-name-wrap">
              ${s.is_active ? '<span class="live-dot"></span>' : ''}
              <span class="row-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.title)}</span>
            </div>
            <div class="row-sub num">${esc(meta.join(' · '))}</div>
          </div>
          <div class="row-right">${SVG.chevron}</div>
        `;
        btn.onclick = () => openSessionDetail(s.id);
        el.appendChild(btn);
      });
    });
  }

  // ── Navigation Sheet Stack ────────────────────────────────────────────────
  function pushSheet(title, nodeOrHtml, opts = {}) {
    state.sheetStack.push({ title, content: nodeOrHtml, footer: opts.footer || null, onClose: opts.onClose || null });
    renderTopSheet();
  }

  function popSheet() {
    const removed = state.sheetStack.pop();
    if (removed && typeof removed.onClose === 'function') {
      try { removed.onClose(); } catch {}
    }
    if (state.sheetStack.length === 0) {
      $('detail-sheet').classList.add('hidden');
    } else {
      renderTopSheet();
    }
  }

  function closeAllSheets() {
    while (state.sheetStack.length > 0) {
      const removed = state.sheetStack.pop();
      if (removed && typeof removed.onClose === 'function') {
        try { removed.onClose(); } catch {}
      }
    }
    $('detail-sheet').classList.add('hidden');
  }

  function renderTopSheet() {
    const top = state.sheetStack[state.sheetStack.length - 1];
    if (!top) return;
    $('sheet-title').textContent = top.title;
    const body = $('sheet-body');
    const footer = $('sheet-footer');
    body.className = `sheet-body${top.footer ? ' has-footer' : ''}`;
    body.innerHTML = '';
    if (typeof top.content === 'string') body.innerHTML = top.content;
    else body.appendChild(top.content);
    footer.innerHTML = '';
    if (top.footer) {
      footer.appendChild(top.footer);
      footer.classList.remove('hidden');
    } else {
      footer.classList.add('hidden');
    }
    body.scrollTop = 0;
    $('detail-sheet').classList.remove('hidden');
  }

  function openNewFolderSheet() {
    const wrap = document.createElement('div');
    wrap.innerHTML = `
      <div class="group-label">Folder nou în proiecte</div>
      <div class="inset-group" style="margin-bottom:16px">
        <div class="list-row col">
          <label class="field-label" for="nf-name">Nume folder (ex: app-noua)</label>
          <input id="nf-name" class="field-input" type="text" autocapitalize="none" autocorrect="off" placeholder="nume-proiect" />
          <label class="field-label" for="nf-prompt">Primul task pentru agent (opțional)</label>
          <input id="nf-prompt" class="field-input" style="margin-bottom:0" type="text" placeholder="Ex: Inițializează un proiect FastAPI…" />
        </div>
        <div class="list-row">
          <div class="row-copy"><div class="row-title">Inițializează Git</div><div class="row-sub">Rulează <code>git init</code> automat</div></div>
          <label class="ios-switch"><input type="checkbox" id="nf-git" checked /><span class="ios-slider"></span></label>
        </div>
        <div class="list-row">
          <div class="row-copy"><div class="row-title">Instalează hook-uri Bedside</div><div class="row-sub">Notificări automate pe telefon în acest proiect</div></div>
          <label class="ios-switch"><input type="checkbox" id="nf-hooks" checked /><span class="ios-slider"></span></label>
        </div>
      </div>
      <div class="stack">
        <button id="nf-create-chat" class="btn btn-primary btn-block">Creează și pornește chat</button>
        <button id="nf-create-only" class="btn btn-secondary btn-block">Doar creează folder</button>
      </div>
      <div id="nf-err" class="form-error hidden"></div>
    `;

    async function submit(startSession) {
      const name = wrap.querySelector('#nf-name').value.trim();
      const prompt = wrap.querySelector('#nf-prompt').value.trim();
      const initGit = wrap.querySelector('#nf-git').checked;
      const installHooks = wrap.querySelector('#nf-hooks').checked;
      const errEl = wrap.querySelector('#nf-err');
      const b1 = wrap.querySelector('#nf-create-chat');
      const b2 = wrap.querySelector('#nf-create-only');
      errEl.classList.add('hidden');

      if (!name) {
        errEl.textContent = 'Introdu un nume pentru folder.';
        errEl.classList.remove('hidden');
        return;
      }
      b1.disabled = true;
      b2.disabled = true;
      b1.textContent = startSession ? 'Se creează și se pornește…' : 'Creează și pornește chat';
      b2.textContent = !startSession ? 'Se creează…' : 'Doar creează folder';

      try {
        const res = await api('/api/projects', {
          method: 'POST',
          body: JSON.stringify({
            name,
            init_git: initGit,
            install_hooks: installHooks,
            start_session: startSession,
            initial_prompt: prompt,
          }),
        });
        await loadProjectsAndSessions();
        closeAllSheets();
        if (res.acp_session) {
          state.activeAcpId = res.acp_session.session_id;
          await loadAcpSessions(false);
          setChatSubTab('live');
          switchTab('chat');
          showToast(`Proiect „${name}” pornit`);
        } else {
          showToast(`Folder „${name}” creat`);
        }
      } catch (e) {
        errEl.textContent = e.message;
        errEl.classList.remove('hidden');
        b1.disabled = false;
        b2.disabled = false;
        b1.textContent = 'Creează și pornește chat';
        b2.textContent = 'Doar creează folder';
      }
    }

    wrap.querySelector('#nf-create-chat').onclick = () => submit(true);
    wrap.querySelector('#nf-create-only').onclick = () => submit(false);
    pushSheet('Folder nou', wrap);
  }

  function openNewSessionSheet(preselectPath = '') {
    const wrap = document.createElement('div');
    const opts = state.projects
      .map((p) => `<option value="${esc(p.path)}" ${p.path === preselectPath ? 'selected' : ''}>${esc(p.name)}</option>`)
      .join('');
    wrap.innerHTML = `
      <div class="group-label">Sesiune nouă de lucru</div>
      <div class="inset-group" style="margin-bottom:16px">
        <div class="list-row col">
          <label class="field-label" for="ns-proj">Proiect / Folder</label>
          <select id="ns-proj" class="ios-select">${opts}</select>
          <div id="ns-prefs-wrap" class="acp-controls hidden" style="margin-top:2px;margin-bottom:10px">
            <select id="ns-model" class="mini-select" aria-label="Model"></select>
            <select id="ns-mode" class="mini-select" aria-label="Mod"></select>
          </div>
          <label class="field-label" for="ns-prompt">Primul mesaj (opțional)</label>
          <input id="ns-prompt" class="field-input" style="margin-bottom:0" type="text" placeholder="Ex: Adaugă un test nou pentru API…" />
        </div>
      </div>
      <div class="stack">
        <button id="ns-start" class="btn btn-primary btn-block">Pornește sesiune</button>
        <button id="ns-folder" class="btn btn-secondary btn-block">+ Creează folder nou</button>
      </div>
      <div id="ns-err" class="form-error hidden"></div>
    `;

    loadAcpCatalog().then((cat) => {
      const models = cat?.available_models || [];
      const modes = cat?.available_modes || [];
      if (!models.length && !modes.length) return;
      const pWrap = wrap.querySelector('#ns-prefs-wrap');
      const mSel = wrap.querySelector('#ns-model');
      const modeSel = wrap.querySelector('#ns-mode');
      pWrap.classList.remove('hidden');
      syncSelectOptions(mSel, models, cat.current_model_id || models[0]?.id || '');
      syncSelectOptions(modeSel, modes, cat.current_mode_id || modes[0]?.id || '');
    });

    wrap.querySelector('#ns-folder').onclick = () => openNewFolderSheet();
    wrap.querySelector('#ns-start').onclick = async () => {
      const cwd = wrap.querySelector('#ns-proj').value;
      const prompt = wrap.querySelector('#ns-prompt').value.trim();
      const modelId = wrap.querySelector('#ns-model')?.value || '';
      const modeId = wrap.querySelector('#ns-mode')?.value || '';
      const btn = wrap.querySelector('#ns-start');
      const errEl = wrap.querySelector('#ns-err');
      errEl.classList.add('hidden');
      if (!cwd) return;
      btn.disabled = true;
      btn.textContent = 'Se pornește sesiunea…';
      try {
        await createAcpSession(cwd, prompt, modelId, modeId);
        closeAllSheets();
        setChatSubTab('live');
        switchTab('chat');
      } catch (e) {
        errEl.textContent = e.message;
        errEl.classList.remove('hidden');
        btn.disabled = false;
        btn.textContent = 'Pornește sesiune';
      }
    };
    pushSheet('Sesiune nouă', wrap);
  }

  async function openProjectDetail(name) {
    pushSheet(name, '<div class="empty-view"><div class="empty-sub">Se încarcă…</div></div>');
    let detail;
    try {
      detail = await api(`/api/projects/${encodeURIComponent(name)}`);
    } catch (err) {
      state.sheetStack[state.sheetStack.length - 1] = {
        title: name,
        content: `<div class="empty-view"><div class="empty-sub">${esc(err.message)}</div></div>`,
      };
      renderTopSheet();
      return;
    }
    const wrap = document.createElement('div');

    const topAction = document.createElement('button');
    topAction.className = 'btn btn-primary btn-block';
    topAction.style.marginBottom = '14px';
    topAction.textContent = `Sesiune nouă în ${detail.name}`;
    topAction.onclick = () => openNewSessionSheet(detail.path);
    wrap.appendChild(topAction);

    const seg = document.createElement('div');
    seg.className = 'ios-segmented four';
    seg.style.marginBottom = '16px';
    seg.innerHTML = `
      <button type="button" class="seg-opt active" data-sub="overview">Progres</button>
      <button type="button" class="seg-opt" data-sub="diff">Diff (${detail.changes.length})</button>
      <button type="button" class="seg-opt" data-sub="files">Fișiere</button>
      <button type="button" class="seg-opt" data-sub="tools">Unelte</button>
    `;
    const pane = document.createElement('div');
    let currentBrowseDir = '';
    let searchTimer = null;

    function buildFilesPaneShell() {
      pane.innerHTML = '';
      const searchWrap = document.createElement('div');
      searchWrap.className = 'search-bar-wrap';
      searchWrap.innerHTML = `
        <span class="search-ic">${SVG.search}</span>
        <input id="proj-file-search" type="search" autocapitalize="none" autocorrect="off" placeholder="Caută fișiere sau cod în ${esc(detail.name)}…" />
        <button type="button" id="proj-search-clear" class="search-clear-btn hidden" aria-label="Șterge căutare">${SVG.x}</button>
      `;
      const resultsBox = document.createElement('div');
      resultsBox.id = 'proj-files-results';
      pane.appendChild(searchWrap);
      pane.appendChild(resultsBox);

      const inp = searchWrap.querySelector('#proj-file-search');
      const clr = searchWrap.querySelector('#proj-search-clear');

      async function runSearch(q) {
        const query = q.trim();
        clr.classList.toggle('hidden', !query);
        if (!query) {
          loadDirInto(currentBrowseDir, resultsBox);
          return;
        }
        resultsBox.innerHTML = '<div class="empty-view"><div class="empty-sub">Se caută…</div></div>';
        try {
          const res = await api(`/api/projects/${encodeURIComponent(detail.name)}/search?q=${encodeURIComponent(query)}`);
          resultsBox.innerHTML = '';
          const files = res.files || [];
          const matches = res.matches || [];
          if (!files.length && !matches.length) {
            resultsBox.innerHTML = '<div class="inset-group"><div class="list-row"><span class="row-sub">Niciun rezultat.</span></div></div>';
            return;
          }
          if (files.length) {
            const fl = document.createElement('div');
            fl.className = 'group-label';
            fl.textContent = `Fișiere (${files.length})`;
            const fg = document.createElement('div');
            fg.className = 'inset-group';
            fg.style.marginBottom = '16px';
            files.forEach((relPath) => {
              const b = document.createElement('button');
              b.className = 'list-row clickable';
              b.innerHTML = `
                <div style="display:flex;align-items:center;gap:10px;min-width:0">
                  ${SVG.file}
                  <div class="row-copy"><div class="row-title mono" style="font-size:13px;word-break:break-all">${esc(relPath)}</div></div>
                </div>
                <div class="row-right">${SVG.chevron}</div>
              `;
              b.onclick = () => openCodeFileSheet(detail.name, relPath, 0);
              fg.appendChild(b);
            });
            resultsBox.appendChild(fl);
            resultsBox.appendChild(fg);
          }
          if (matches.length) {
            const ml = document.createElement('div');
            ml.className = 'group-label';
            ml.textContent = `Cod găsit (${matches.length})`;
            const mg = document.createElement('div');
            mg.className = 'inset-group';
            matches.forEach((m) => {
              const b = document.createElement('button');
              b.className = 'list-row clickable';
              b.innerHTML = `
                <div class="row-copy">
                  <div class="row-title mono" style="font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(m.path)}<span style="color:var(--amber)">:${m.line}</span></div>
                  <div class="search-snippet">${esc(m.text)}</div>
                </div>
                <div class="row-right">${SVG.chevron}</div>
              `;
              b.onclick = () => openCodeFileSheet(detail.name, m.path, m.line);
              mg.appendChild(b);
            });
            resultsBox.appendChild(ml);
            resultsBox.appendChild(mg);
          }
        } catch (err) {
          resultsBox.innerHTML = `<div class="inset-group"><div class="list-row"><span class="row-sub">${esc(err.message)}</span></div></div>`;
        }
      }

      inp.oninput = () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => runSearch(inp.value), 250);
      };
      inp.onkeydown = (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          clearTimeout(searchTimer);
          runSearch(inp.value);
        }
      };
      clr.onclick = () => {
        inp.value = '';
        clr.classList.add('hidden');
        loadDirInto(currentBrowseDir, resultsBox);
        inp.focus();
      };

      loadDirInto(currentBrowseDir, resultsBox);
    }

    async function loadDirInto(relDir, targetEl) {
      currentBrowseDir = relDir;
      targetEl.innerHTML = '<div class="empty-view"><div class="empty-sub">Se încarcă fișierele…</div></div>';
      try {
        const res = await api(`/api/projects/${encodeURIComponent(detail.name)}/files?dir=${encodeURIComponent(relDir)}`);
        targetEl.innerHTML = '';
        const lbl = document.createElement('div');
        lbl.className = 'group-label';
        lbl.textContent = res.dir ? `${detail.name}/${res.dir}` : detail.name;
        const grp = document.createElement('div');
        grp.className = 'inset-group';

        if (res.dir) {
          const parent = res.dir.includes('/') ? res.dir.slice(0, res.dir.lastIndexOf('/')) : '';
          const up = document.createElement('button');
          up.className = 'list-row clickable';
          up.innerHTML = `<div class="row-title">← ..</div>`;
          up.onclick = () => loadDirInto(parent, targetEl);
          grp.appendChild(up);
        }

        if (!res.entries.length) {
          grp.innerHTML += '<div class="list-row"><span class="row-sub">Folder gol.</span></div>';
        } else {
          res.entries.forEach((e) => {
            const b = document.createElement('button');
            b.className = 'list-row clickable';
            const sizeStr = e.is_dir ? 'folder' : `${Math.max(1, Math.round(e.size_bytes / 1024))} KB`;
            b.innerHTML = `
              <div style="display:flex;align-items:center;gap:10px;min-width:0">
                ${e.is_dir ? SVG.folder : SVG.file}
                <div class="row-copy">
                  <div class="row-title mono" style="font-size:13.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.name)}</div>
                  <div class="row-sub num">${sizeStr}</div>
                </div>
              </div>
              <div class="row-right">${SVG.chevron}</div>
            `;
            b.onclick = () => (e.is_dir ? loadDirInto(e.path, targetEl) : openCodeFileSheet(detail.name, e.path, 0));
            grp.appendChild(b);
          });
        }
        targetEl.appendChild(lbl);
        targetEl.appendChild(grp);
      } catch (err) {
        targetEl.innerHTML = `<div class="inset-group"><div class="list-row"><span class="row-sub">${esc(err.message)}</span></div></div>`;
      }
    }

    function renderFilesBrowser(relDir) {
      currentBrowseDir = relDir;
      buildFilesPaneShell();
    }

    function renderToolsPane() {
      pane.innerHTML = `
        <div class="group-label">Acțiuni rapide</div>
        <div class="inset-group" style="margin-bottom:16px">
          <div class="list-row col">
            <div class="btn-split" style="margin-bottom:8px">
              <button type="button" id="act-tests" class="btn btn-primary btn-sm">Rulează teste</button>
              <button type="button" id="act-pull" class="btn btn-secondary btn-sm">Git Pull</button>
            </div>
            <div class="btn-split">
              <button type="button" id="act-push" class="btn btn-secondary btn-sm">Git Push</button>
              <button type="button" id="act-status" class="btn btn-secondary btn-sm">Git Status</button>
            </div>
          </div>
          <div class="list-row col">
            <label class="field-label" for="git-commit-msg">Git Commit rapid (stage all)</label>
            <input id="git-commit-msg" class="field-input" type="text" placeholder="Mesaj commit…" />
            <button type="button" id="act-commit" class="btn btn-secondary btn-sm btn-block">Commit modificări</button>
          </div>
        </div>

        <div class="group-label">Consolă rapidă (${esc(detail.name)})</div>
        <div class="inset-group">
          <div class="list-row col">
            <form id="quick-exec-form" style="display:flex;gap:8px;width:100%">
              <input id="quick-exec-cmd" class="field-input mono" style="margin:0;font-size:13.5px" type="text" autocapitalize="none" autocorrect="off" placeholder="ex: ls -la, python3 main.py" />
              <button type="submit" class="btn btn-primary btn-sm" style="height:42px;flex-shrink:0">Run</button>
            </form>
            <div id="tool-output-wrap"></div>
          </div>
        </div>
      `;

      const outWrap = pane.querySelector('#tool-output-wrap');
      function showResult(res) {
        const tag = res.ok ? '<span class="tag tag-ok">OK</span>' : `<span class="tag tag-err">EXIT ${res.exit_code}</span>`;
        outWrap.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;margin-top:12px">
            <code class="small muted">${esc(res.command || '')}</code>
            <div style="display:flex;align-items:center;gap:6px">${tag}<span class="proj-time">${res.duration_ms}ms</span></div>
          </div>
          <pre class="shell-out">${esc(res.output || '(fără output)')}</pre>
        `;
      }

      async function runAct(action, message = '') {
        outWrap.innerHTML = '<div class="row-sub" style="margin-top:10px">Se execută…</div>';
        try {
          const res = await api(`/api/projects/${encodeURIComponent(detail.name)}/action`, {
            method: 'POST',
            body: JSON.stringify({ action, message }),
          });
          showResult(res);
          loadProjectsAndSessions();
        } catch (err) {
          showToast(err.message);
        }
      }

      async function runCmd(cmd) {
        if (!cmd.trim()) return;
        outWrap.innerHTML = '<div class="row-sub" style="margin-top:10px">Se execută…</div>';
        try {
          const res = await api(`/api/projects/${encodeURIComponent(detail.name)}/exec`, {
            method: 'POST',
            body: JSON.stringify({ command: cmd.trim(), timeout_s: 30 }),
          });
          showResult(res);
        } catch (err) {
          showToast(err.message);
        }
      }

      pane.querySelector('#act-tests').onclick = () => runAct('run_tests');
      pane.querySelector('#act-pull').onclick = () => runAct('git_pull');
      pane.querySelector('#act-push').onclick = () => runAct('git_push');
      pane.querySelector('#act-status').onclick = () => runCmd('git status -sb');
      pane.querySelector('#act-commit').onclick = () => {
        const msg = pane.querySelector('#git-commit-msg').value.trim();
        if (!msg) return showToast('Scrie un mesaj de commit');
        runAct('git_commit', msg);
      };
      pane.querySelector('#quick-exec-form').onsubmit = (e) => {
        e.preventDefault();
        runCmd(pane.querySelector('#quick-exec-cmd').value);
      };
    }

    function renderSub(sub) {
      seg.querySelectorAll('.seg-opt').forEach((b) => b.classList.toggle('active', b.dataset.sub === sub));
      pane.innerHTML = '';

      if (sub === 'overview') {
        if (detail.steps?.length) {
          const lbl = document.createElement('div');
          lbl.className = 'group-label';
          lbl.textContent = `Checklist · ${detail.progress_percent ?? 0}%`;
          const grp = document.createElement('div');
          grp.className = 'inset-group';
          grp.style.marginBottom = '20px';
          detail.steps.forEach((st) => {
            const ic = st.status === 'done' ? SVG.checkDone : st.status === 'in_progress' ? SVG.checkProg : SVG.checkPend;
            const r = document.createElement('div');
            r.className = 'list-row';
            r.innerHTML = `<div style="display:flex;align-items:center;gap:10px">${ic}<span class="row-title" style="font-size:14px">${esc(st.title)}</span></div>`;
            grp.appendChild(r);
          });
          pane.appendChild(lbl);
          pane.appendChild(grp);
        }

        const slbl = document.createElement('div');
        slbl.className = 'group-label';
        slbl.textContent = 'Sesiuni Antigravity';
        const sgrp = document.createElement('div');
        sgrp.className = 'inset-group';
        sgrp.style.marginBottom = '20px';
        if (!detail.sessions?.length) {
          sgrp.innerHTML = '<div class="list-row"><span class="row-sub">Nicio sesiune asociată.</span></div>';
        } else {
          detail.sessions.forEach((s) => {
            const b = document.createElement('button');
            b.className = 'list-row clickable';
            b.innerHTML = `
              <div class="row-copy">
                <div class="row-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.title)}</div>
                <div class="row-sub">${esc(s.focus || s.last_message_preview || '—')} · ${relTime(s.updated_at)}</div>
              </div>
              <div class="row-right">${SVG.chevron}</div>
            `;
            b.onclick = () => openSessionDetail(s.id);
            sgrp.appendChild(b);
          });
        }
        pane.appendChild(slbl);
        pane.appendChild(sgrp);

        if (detail.recent_commits?.length) {
          const clbl = document.createElement('div');
          clbl.className = 'group-label';
          clbl.textContent = 'Commit-uri recente';
          const cgrp = document.createElement('div');
          cgrp.className = 'inset-group';
          detail.recent_commits.slice(0, 6).forEach((c) => {
            const r = document.createElement('div');
            r.className = 'list-row';
            r.innerHTML = `
              <div class="row-copy">
                <div class="row-title">${esc(c.subject)}</div>
                <div class="row-sub"><span class="mono">${esc(c.short_sha)}</span> · ${esc(c.author)} · ${esc(c.relative_time)}</div>
              </div>
            `;
            cgrp.appendChild(r);
          });
          pane.appendChild(clbl);
          pane.appendChild(cgrp);
        }
      } else if (sub === 'diff') {
        if (!detail.changes.length) {
          pane.innerHTML = '<div class="inset-group"><div class="list-row"><span class="row-sub">Working tree curat.</span></div></div>';
          return;
        }
        const flbl = document.createElement('div');
        flbl.className = 'group-label';
        flbl.textContent = 'Apasă un fișier pentru diff';
        const fgrp = document.createElement('div');
        fgrp.className = 'inset-group';

        const allBtn = document.createElement('button');
        allBtn.className = 'list-row clickable';
        allBtn.innerHTML = `
          <div class="row-copy"><div class="row-title">Tot diff-ul proiectului</div><div class="row-sub num">+${detail.insertions} / -${detail.deletions}</div></div>
          <div class="row-right">${SVG.chevron}</div>
        `;
        allBtn.onclick = () => openDiffSheet(detail.name, null);
        fgrp.appendChild(allBtn);

        detail.changes.slice(0, 60).forEach((c) => {
          const b = document.createElement('button');
          b.className = 'list-row clickable';
          b.innerHTML = `
            <div class="row-copy">
              <div class="row-title mono" style="font-size:13px;word-break:break-all">${esc(c.path)}</div>
              <div class="row-sub num"><span class="stat-dirty">${esc(c.status)}</span> <span class="stat-add">+${c.insertions}</span> <span class="stat-del">-${c.deletions}</span></div>
            </div>
            <div class="row-right">${SVG.chevron}</div>
          `;
          b.onclick = () => openDiffSheet(detail.name, c.path);
          fgrp.appendChild(b);
        });
        pane.appendChild(flbl);
        pane.appendChild(fgrp);
      } else if (sub === 'files') {
        renderFilesBrowser(currentBrowseDir);
      } else {
        renderToolsPane();
      }
    }

    seg.querySelectorAll('.seg-opt').forEach((b) => (b.onclick = () => renderSub(b.dataset.sub)));
    wrap.appendChild(seg);
    wrap.appendChild(pane);
    renderSub('overview');
    state.sheetStack[state.sheetStack.length - 1] = { title: detail.name, content: wrap };
    renderTopSheet();
  }

  async function openCodeFileSheet(projectName, relPath, highlightLine = 0) {
    const title = relPath.split('/').pop();
    pushSheet(title, '<div class="empty-view"><div class="empty-sub">Se încarcă…</div></div>');
    try {
      const f = await api(`/api/projects/${encodeURIComponent(projectName)}/file?path=${encodeURIComponent(relPath)}`);
      if (f.is_binary) {
        state.sheetStack[state.sheetStack.length - 1] = {
          title,
          content: '<div class="empty-view"><div class="empty-title">Fișier binar</div><div class="empty-sub">Nu poate fi afișat ca text.</div></div>',
        };
        renderTopSheet();
        return;
      }

      const wrap = document.createElement('div');
      const header = document.createElement('div');
      header.className = 'code-header-bar';
      header.innerHTML = `<span class="row-sub mono" style="margin:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(relPath)}${highlightLine ? `:${highlightLine}` : ''}</span>`;
      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'btn btn-secondary btn-sm';
      copyBtn.textContent = 'Copiază';
      copyBtn.onclick = () => copyText(f.content, 'Fișier copiat');
      header.appendChild(copyBtn);
      wrap.appendChild(header);

      if (f.is_markdown && !highlightLine) {
        const md = document.createElement('div');
        md.className = 'md-body';
        md.innerHTML = renderMarkdown(f.content);
        wrap.appendChild(md);
      } else {
        const allLines = f.content.split('\n');
        const maxLines = Math.max(800, highlightLine > 0 ? highlightLine + 80 : 800);
        const lines = allLines.slice(0, maxLines);
        if (f.truncated || allLines.length > maxLines) {
          const note = document.createElement('div');
          note.className = 'row-sub';
          note.style.marginBottom = '8px';
          note.textContent = `Afișate primele ${lines.length} linii.`;
          wrap.appendChild(note);
        }
        const reader = document.createElement('div');
        reader.className = 'code-reader';
        reader.innerHTML = lines
          .map((ln, idx) => {
            const lnNo = idx + 1;
            const hl = highlightLine > 0 && lnNo === highlightLine ? ' highlight' : '';
            return `<div class="code-row${hl}"${hl ? ' id="code-hl-row"' : ''}><span class="code-ln">${lnNo}</span><span class="code-txt">${esc(ln)}</span></div>`;
          })
          .join('');
        wrap.appendChild(reader);
      }

      state.sheetStack[state.sheetStack.length - 1] = { title, content: wrap };
      renderTopSheet();
      if (highlightLine > 0) {
        const hlRow = document.getElementById('code-hl-row');
        if (hlRow) hlRow.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
    } catch (err) {
      state.sheetStack[state.sheetStack.length - 1] = {
        title,
        content: `<div class="empty-view"><div class="empty-sub">${esc(err.message)}</div></div>`,
      };
      renderTopSheet();
    }
  }

  async function openDiffSheet(projectName, filePath) {
    const title = filePath ? filePath.split('/').pop() : `${projectName} diff`;
    pushSheet(title, '<div class="empty-view"><div class="empty-sub">Se încarcă diff…</div></div>');
    try {
      const q = filePath ? `?file=${encodeURIComponent(filePath)}` : '';
      const res = await api(`/api/projects/${encodeURIComponent(projectName)}/diff${q}`);
      const content = res.diff ? formatDiff(res.diff) : '<div class="empty-view"><div class="empty-sub">Nicio modificare textuală.</div></div>';
      state.sheetStack[state.sheetStack.length - 1] = { title, content };
    } catch (err) {
      state.sheetStack[state.sheetStack.length - 1] = { title, content: `<div class="empty-view"><div class="empty-sub">${esc(err.message)}</div></div>` };
    }
    renderTopSheet();
  }

  function formatDiff(diffText) {
    const lines = diffText.split('\n').slice(0, 700).map((ln) => {
      if (ln.startsWith('+') && !ln.startsWith('+++')) return `<span class="diff-ln diff-add">${esc(ln)}</span>`;
      if (ln.startsWith('-') && !ln.startsWith('---')) return `<span class="diff-ln diff-del">${esc(ln)}</span>`;
      if (ln.startsWith('@@') || ln.startsWith('diff --git')) return `<span class="diff-ln diff-hunk">${esc(ln)}</span>`;
      return `<span class="diff-ln">${esc(ln)}</span>`;
    }).join('');
    return `<div class="diff-box">${lines}</div>`;
  }

  async function openSessionDetail(sessionId, { replace = false } = {}) {
    if (!replace) {
      pushSheet('Sesiune', '<div class="empty-view"><div class="empty-sub">Se încarcă…</div></div>');
    }
    let detail;
    try {
      detail = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
    } catch (err) {
      state.sheetStack[state.sheetStack.length - 1] = {
        title: 'Sesiune',
        content: `<div class="empty-view"><div class="empty-sub">${esc(err.message)}</div></div>`,
      };
      renderTopSheet();
      return;
    }
    const wrap = document.createElement('div');

    // Status bar showing how replies connect to this laptop conversation
    const banner = document.createElement('div');
    banner.className = 'session-banner';
    if (detail.has_pending_stop_reply) {
      banner.innerHTML = '<span>Sesiunea așteaptă pe laptop — mesajul tău continuă direct conversația live.</span>';
    } else if (detail.linked_acp_session_id) {
      banner.innerHTML = '<span>Conectată la chat live.</span><button id="open-linked-chat" class="btn btn-secondary btn-sm">Deschide Chat</button>';
      banner.querySelector('#open-linked-chat').onclick = async () => {
        state.activeAcpId = detail.linked_acp_session_id;
        closeAllSheets();
        await loadAcpSessions(true);
        setChatSubTab('live');
        switchTab('chat');
      };
    } else {
      banner.innerHTML = '<span>Scrie mai jos ca să continui această conversație de pe laptop din telefon.</span>';
    }
    wrap.appendChild(banner);

    if (detail.artifacts?.length) {
      const lbl = document.createElement('div');
      lbl.className = 'group-label';
      lbl.textContent = 'Artefacte';
      const grp = document.createElement('div');
      grp.className = 'inset-group';
      grp.style.marginBottom = '18px';
      detail.artifacts.forEach((a) => {
        const btn = document.createElement('button');
        btn.className = 'list-row clickable';
        btn.innerHTML = `
          <div style="display:flex;align-items:center;gap:10px;min-width:0">
            ${SVG.file}
            <div class="row-copy">
              <div class="row-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.name)}</div>
              <div class="row-sub num">${Math.max(1, Math.round(a.size_bytes / 1024))} KB</div>
            </div>
          </div>
          <div class="row-right">${SVG.chevron}</div>
        `;
        btn.onclick = async () => {
          if (a.is_image) {
            pushSheet(a.name, `<img src="/api/sessions/${encodeURIComponent(sessionId)}/artifacts/${encodeURIComponent(a.name)}?token=${encodeURIComponent(state.token)}" style="width:100%;border-radius:12px;border:0.5px solid var(--hairline)" />`);
          } else {
            try {
              const txt = await api(`/api/sessions/${encodeURIComponent(sessionId)}/artifacts/${encodeURIComponent(a.name)}`);
              const rendered = a.is_markdown ? `<div class="md-body">${renderMarkdown(txt)}</div>` : `<pre class="code-well" style="max-height:none">${esc(txt)}</pre>`;
              pushSheet(a.name, rendered);
            } catch (err) {
              showToast(err.message);
            }
          }
        };
        grp.appendChild(btn);
      });
      wrap.appendChild(lbl);
      wrap.appendChild(grp);
    }

    const feed = document.createElement('div');
    feed.className = 'chat-stream';
    feed.style.paddingBottom = '16px';
    detail.messages.forEach((m) => {
      if (m.role === 'user') {
        const b = document.createElement('div');
        b.className = 'msg msg-user';
        b.textContent = m.text;
        feed.appendChild(b);
      } else {
        if (m.tool_calls?.length) {
          const toolText = m.tool_calls.map((t) => t.name).join(', ');
          feed.appendChild(buildToolFold(toolText, 'done'));
        }
        if (m.text) {
          feed.appendChild(buildAssistantBubble(m.text));
        }
      }
    });
    wrap.appendChild(feed);

    // Universal Bottom Composer Dock: Quick Prompts + Model/Mode + Text Input
    const footerWrap = document.createElement('div');
    footerWrap.className = 'sheet-footer-stack';

    const quickTray = document.createElement('div');
    quickTray.className = 'quick-tray hidden';
    footerWrap.appendChild(quickTray);

    let selectedModelId = detail.current_model_id || '';
    let selectedModeId = detail.current_mode_id || '';

    if ((detail.available_models && detail.available_models.length) || (detail.available_modes && detail.available_modes.length)) {
      const ctrlBar = document.createElement('div');
      ctrlBar.className = 'acp-controls sheet-controls';

      const mSel = document.createElement('select');
      mSel.id = 'sheet-session-model';
      mSel.className = 'mini-select';
      mSel.dataset.sessionId = sessionId;
      mSel.setAttribute('aria-label', 'Model Antigravity');
      syncSelectOptions(mSel, detail.available_models || [], selectedModelId);

      const modeSel = document.createElement('select');
      modeSel.id = 'sheet-session-mode';
      modeSel.className = 'mini-select';
      modeSel.dataset.sessionId = sessionId;
      modeSel.setAttribute('aria-label', 'Mod sesiune');
      syncSelectOptions(modeSel, detail.available_modes || [], selectedModeId);

      mSel.onchange = async (e) => {
        const prev = selectedModelId;
        const nextVal = e.target.value;
        mSel.disabled = true;
        try {
          const res = await api(`/api/sessions/${encodeURIComponent(sessionId)}/model`, {
            method: 'POST',
            body: JSON.stringify({ model_id: nextVal }),
          });
          selectedModelId = res.current_model_id || nextVal;
          if (res.acp_session) {
            const idx = state.acpSessions.findIndex((s) => s.session_id === res.acp_session.session_id);
            if (idx >= 0) state.acpSessions[idx] = res.acp_session;
          }
          showToast(res.applied_live ? 'Model schimbat live' : 'Model setat · se aplică la următorul mesaj');
        } catch (err) {
          mSel.value = prev;
          showToast(err.message);
        } finally {
          mSel.disabled = false;
        }
      };

      modeSel.onchange = async (e) => {
        const prev = selectedModeId;
        const nextVal = e.target.value;
        modeSel.disabled = true;
        try {
          const res = await api(`/api/sessions/${encodeURIComponent(sessionId)}/mode`, {
            method: 'POST',
            body: JSON.stringify({ mode_id: nextVal }),
          });
          selectedModeId = res.current_mode_id || nextVal;
          if (res.acp_session) {
            const idx = state.acpSessions.findIndex((s) => s.session_id === res.acp_session.session_id);
            if (idx >= 0) state.acpSessions[idx] = res.acp_session;
          }
          showToast(res.applied_live ? 'Mod schimbat live' : 'Mod setat · se aplică la următorul mesaj');
        } catch (err) {
          modeSel.value = prev;
          showToast(err.message);
        } finally {
          modeSel.disabled = false;
        }
      };

      ctrlBar.appendChild(mSel);
      ctrlBar.appendChild(modeSel);
      footerWrap.appendChild(ctrlBar);
    }

    const composer = document.createElement('form');
    composer.className = 'composer-bar';
    composer.innerHTML = `
      <button type="button" class="composer-aux" aria-label="Prompt-uri rapide" title="Prompt-uri rapide">${SVG.plus}</button>
      <textarea rows="1" enterkeyhint="enter" placeholder="Trimite un mesaj în această sesiune…" autocomplete="off"></textarea>
      <button type="submit" class="composer-send" aria-label="Trimite">
        <svg class="ic ic-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/></svg>
      </button>
    `;
    const sheetAuxBtn = composer.querySelector('.composer-aux');
    const sheetInput = composer.querySelector('textarea');
    wireQuickTray(sheetAuxBtn, quickTray, sheetInput);

    async function submitSheetMessage(overrideText = null) {
      const inp = sheetInput;
      const btn = composer.querySelector('.composer-send');
      const txt = (overrideText !== null ? overrideText : inp.value).trim();
      if (!txt) return;
      quickTray.classList.add('hidden');
      sheetAuxBtn.classList.remove('open');
      inp.disabled = true;
      btn.disabled = true;
      try {
        const res = await api(`/api/sessions/${encodeURIComponent(sessionId)}/reply`, {
          method: 'POST',
          body: JSON.stringify({ text: txt, model_id: selectedModelId, mode_id: selectedModeId }),
        });
        inp.value = '';
        resizeComposerTextarea(inp);
        if (res.mode === 'desktop_hook') {
          showToast('Trimis în sesiunea de pe laptop');
          openSessionDetail(sessionId, { replace: true });
        } else if (res.acp_session_id) {
          state.activeAcpId = res.acp_session_id;
          closeAllSheets();
          await loadAcpSessions(false);
          setChatSubTab('live');
          switchTab('chat');
          showToast('Sesiune deschisă în Chat live');
        }
      } catch (err) {
        showToast(err.message);
        inp.disabled = false;
        btn.disabled = false;
      }
    }

    wireMultilineTextarea(sheetInput, () => submitSheetMessage());
    composer.onsubmit = (e) => {
      e.preventDefault();
      submitSheetMessage();
    };
    footerWrap.appendChild(composer);

    // Append contextual project-continuation suggestions right under the transcript
    // If this laptop session is linked to a live ACP chat, resolve from the live ACP chat so Inbox & Chat match 100%!
    const linkedId = detail.linked_acp_session_id || '';
    const lastAssist = linkedId
      ? ''
      : [...(detail.messages || [])].reverse().find((m) => m.role === 'assistant' && m.text)?.text || '';
    const sugHolder = document.createElement('div');
    wrap.appendChild(sugHolder);
    fetchAndRenderSuggestions(
      sugHolder,
      {
        project: detail.project_name || '',
        sessionId: linkedId || sessionId,
        lastText: lastAssist,
        cacheKey: `sheet:${linkedId || sessionId}:${Date.now()}`,
      },
      (promptText) => submitSheetMessage(promptText)
    );

    state.sheetStack[state.sheetStack.length - 1] = {
      title: detail.project_name || detail.title,
      content: wrap,
      footer: footerWrap,
    };
    renderTopSheet();
    const sb = $('sheet-body');
    sb.scrollTop = sb.scrollHeight;
  }

  // ── ACP Chat ──────────────────────────────────────────────────────────────
  function populateAcpProjectSelect() {
    const sel = $('acp-project-select');
    const prev = sel.value;
    sel.innerHTML = '';
    state.projects.forEach((p) => {
      const opt = document.createElement('option');
      opt.value = p.path;
      opt.textContent = p.name;
      sel.appendChild(opt);
    });
    if (prev) sel.value = prev;
  }

  function updateChatScrollButton() {
    const btn = $('chat-scroll-bottom');
    if (!btn) return;
    const dockVisible =
      state.tab === 'chat' &&
      state.chatSubTab === 'live' &&
      !$('acp-composer-dock').classList.contains('hidden');
    if (!dockVisible) {
      btn.classList.add('hidden');
      return;
    }
    const distFromBottom = document.documentElement.scrollHeight - (window.innerHeight + window.scrollY);
    btn.classList.toggle('hidden', distFromBottom < 220);
  }

  function setChatSubTab(sub) {
    state.chatSubTab = sub;
    $('chat-sub-live').classList.toggle('active', sub === 'live');
    $('chat-sub-laptop').classList.toggle('active', sub === 'laptop');
    $('chat-live-pane').classList.toggle('hidden', sub !== 'live');
    $('chat-laptop-pane').classList.toggle('hidden', sub !== 'laptop');
    if (sub === 'laptop') {
      $('acp-composer-dock').classList.add('hidden');
      updateChatScrollButton();
      loadProjectsAndSessions();
    } else {
      renderAcp(false);
    }
  }

  function renderAcp(scrollBottom = false) {
    $('acp-auth-banner').classList.toggle('hidden', !state.acpStatus?.auth_required);
    if (state.chatSubTab !== 'live') {
      $('acp-composer-dock').classList.add('hidden');
      updateChatScrollButton();
      return;
    }

    const bar = $('acp-session-bar');
    bar.innerHTML = '';
    state.acpSessions.forEach((s) => {
      const tab = document.createElement('div');
      tab.className = `sess-tab ${s.session_id === state.activeAcpId ? 'active' : ''}`;
      const label = document.createElement('span');
      label.textContent = s.title || s.project_name;
      label.onclick = () => {
        state.activeAcpId = s.session_id;
        if (s.loaded === false && state.loadingAcpId !== s.session_id) {
          loadAcpSessionHistory(s.session_id, s.cwd);
        } else {
          renderAcp(true);
        }
      };
      const closeBtn = document.createElement('button');
      closeBtn.className = 'sess-close';
      closeBtn.innerHTML = SVG.x;
      closeBtn.setAttribute('aria-label', 'Închide sesiune');
      closeBtn.onclick = async (e) => {
        e.stopPropagation();
        try {
          await api(`/api/acp/sessions/${encodeURIComponent(s.session_id)}`, { method: 'DELETE' });
          await loadAcpSessions();
        } catch (err) {
          showToast(err.message);
        }
      };
      if (s.running) {
        const dot = document.createElement('span');
        dot.className = 'live-dot';
        tab.appendChild(dot);
      }
      tab.appendChild(label);
      tab.appendChild(closeBtn);
      bar.appendChild(tab);
    });

    const active = state.acpSessions.find((s) => s.session_id === state.activeAcpId);
    const feed = $('acp-messages');

    // Preserve any <details> nodes the user explicitly opened before re-rendering
    const openDetailsKeys = new Set();
    feed.querySelectorAll('details[data-msg-idx]').forEach((d) => {
      if (d.open) openDetailsKeys.add(d.dataset.msgIdx);
    });
    feed.innerHTML = '';

    if (!active) {
      $('acp-empty').classList.remove('hidden');
      $('acp-composer-dock').classList.add('hidden');
      $('acp-controls-bar').classList.add('hidden');
      updateChatScrollButton();
      return;
    }

    $('acp-empty').classList.add('hidden');
    $('acp-composer-dock').classList.remove('hidden');
    $('acp-stop-btn').classList.toggle('hidden', !active.running);

    // Populate universal bottom model & mode controls right above the text input
    const ctrlBar = $('acp-controls-bar');
    const mSel = $('acp-model-select');
    const modeSel = $('acp-mode-select');
    const availModels =
      active.available_models && active.available_models.length
        ? active.available_models
        : state.acpCatalog?.available_models || [];
    const availModes =
      active.available_modes && active.available_modes.length
        ? active.available_modes
        : state.acpCatalog?.available_modes || [];

    if (availModels.length || availModes.length) {
      ctrlBar.classList.remove('hidden');
      syncSelectOptions(mSel, availModels, active.current_model_id || state.acpCatalog?.current_model_id || '');
      syncSelectOptions(modeSel, availModes, active.current_mode_id || state.acpCatalog?.current_mode_id || '');
    } else {
      ctrlBar.classList.add('hidden');
      loadAcpCatalog().then((cat) => {
        if (cat && (cat.available_models?.length || cat.available_modes?.length)) {
          renderAcp(false);
        }
      });
    }

    if (state.loadingAcpId === active.session_id) {
      feed.innerHTML = '<div class="empty-view"><div class="empty-sub">Se încarcă istoricul sesiunii…</div></div>';
      updateChatScrollButton();
      return;
    }

    if (!active.messages.length && !active.running) {
      const ready = document.createElement('div');
      ready.className = 'empty-view';
      ready.innerHTML = `
        <div class="empty-title">${esc(active.project_name || active.title)}</div>
        <div class="empty-sub">Sesiunea este pregătită. Scrie mai jos ce vrei să lucrăm.</div>
      `;
      feed.appendChild(ready);
    }

    active.messages.forEach((m, idx) => {
      const key = `${active.session_id}:${idx}`;
      if (m.role === 'thought') {
        const det = document.createElement('details');
        det.className = 'msg-thought';
        det.dataset.msgIdx = key;
        if (openDetailsKeys.has(key)) det.open = true;
        det.innerHTML = `<summary>Raționament</summary><pre>${esc(m.text)}</pre>`;
        feed.appendChild(det);
      } else if (m.role === 'tool') {
        const det = buildToolFold(m.text, m.status);
        det.dataset.msgIdx = key;
        if (openDetailsKeys.has(key)) det.open = true;
        feed.appendChild(det);
      } else if (m.role === 'user') {
        const div = document.createElement('div');
        div.className = 'msg msg-user';
        div.textContent = m.text;
        feed.appendChild(div);
      } else {
        feed.appendChild(buildAssistantBubble(m.text));
      }
    });

    if (active.running) {
      const wait = document.createElement('div');
      wait.className = 'row-sub';
      wait.style.padding = '4px 6px';
      wait.textContent = 'Se generează…';
      feed.appendChild(wait);
    } else if (active.messages.length > 0) {
      const lastAssist = [...active.messages].reverse().find((m) => m.role === 'assistant' && m.text)?.text || '';
      const sugHolder = document.createElement('div');
      feed.appendChild(sugHolder);
      fetchAndRenderSuggestions(
        sugHolder,
        {
          project: active.project_name || '',
          sessionId: active.session_id,
          lastText: lastAssist,
          cacheKey: `acp:${active.session_id}:${active.messages.length}:${lastAssist.length}`,
        },
        (promptText) => sendAcpPromptText(promptText)
      );
    }

    if (scrollBottom) {
      window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
    }
    updateChatScrollButton();
  }

  function renderSuggestionsInto(container, list, onPick) {
    if (!container || !list || !list.length) return;
    container.innerHTML = '';
    const box = document.createElement('div');
    box.className = 'followup-wrap';
    box.innerHTML = '<div class="followup-label">Continuă proiectul</div>';
    const stack = document.createElement('div');
    stack.className = 'followup-list';
    list.slice(0, 3).forEach((s) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'followup-btn';
      btn.innerHTML = `<span>${esc(s.label)}</span>${SVG.chevron}`;
      btn.onclick = () => {
        stack.querySelectorAll('button').forEach((b) => (b.disabled = true));
        onPick(s.prompt || s.label);
      };
      stack.appendChild(btn);
    });
    box.appendChild(stack);
    container.appendChild(box);
  }

  const suggestionsInFlight = {};
  async function fetchAndRenderSuggestions(container, { project, sessionId, lastText, cacheKey }, onPick) {
    const cached = state.suggestionsCache[cacheKey];
    if (cached) {
      renderSuggestionsInto(container, cached, onPick);
      return;
    }
    try {
      let req = suggestionsInFlight[cacheKey];
      if (!req) {
        req = api('/api/suggestions', {
          method: 'POST',
          body: JSON.stringify({
            project: project || '',
            session_id: sessionId || '',
            last_text: (lastText || '').slice(-2500),
          }),
        })
          .then((res) => {
            const list = res.suggestions || [];
            state.suggestionsCache[cacheKey] = list;
            return list;
          })
          .finally(() => {
            delete suggestionsInFlight[cacheKey];
          });
        suggestionsInFlight[cacheKey] = req;
      }
      const list = await req;
      if (container.isConnected) {
        renderSuggestionsInto(container, list, onPick);
      }
    } catch {
      // ignore gracefully
    }
  }

  async function sendAcpPromptText(rawText) {
    if (state.sendingAcpPrompt) return;
    const inp = $('acp-input');
    const sendBtn = $('acp-send-btn');
    const txt = String(rawText || '').trim();
    if (!txt || !state.activeAcpId) return;
    $('acp-quick-tray')?.classList.add('hidden');
    $('acp-quick-btn')?.classList.remove('open');
    state.sendingAcpPrompt = true;
    const wasFromInput = inp && inp.value.trim() === txt;
    if (wasFromInput) {
      inp.value = '';
      resizeComposerTextarea(inp);
    }
    if (sendBtn) sendBtn.disabled = true;
    try {
      await api(`/api/acp/sessions/${encodeURIComponent(state.activeAcpId)}/prompt`, {
        method: 'POST',
        body: JSON.stringify({ text: txt }),
      });
      await loadAcpSessions();
      window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
    } catch (err) {
      if (wasFromInput && inp) {
        inp.value = txt;
        resizeComposerTextarea(inp);
      }
      showToast(err.message);
    } finally {
      state.sendingAcpPrompt = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  async function createAcpSession(explicitCwd = '', explicitPrompt = '', modelId = '', modeId = '') {
    if (state.creatingAcp) return;
    const cwd = explicitCwd || $('acp-project-select').value || state.projects[0]?.path;
    const prompt = explicitPrompt || ($('acp-initial-prompt') ? $('acp-initial-prompt').value.trim() : '');
    if (!cwd) return showToast('Niciun proiect disponibil');

    state.creatingAcp = true;
    const btn = $('start-acp-session-btn');
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Se pornește sesiunea…';
    }
    try {
      const s = await api('/api/acp/sessions', {
        method: 'POST',
        body: JSON.stringify({
          cwd,
          initial_prompt: prompt,
          model_id: modelId || '',
          mode_id: modeId || '',
        }),
      });
      if ($('acp-initial-prompt')) $('acp-initial-prompt').value = '';
      state.activeAcpId = s.session_id;
      await loadAcpSessions(false);
      showToast(`Sesiune pornită · ${s.project_name}`);
    } catch (e) {
      showToast(e.message);
      await loadAcpSessions(false);
      throw e;
    } finally {
      state.creatingAcp = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = 'Pornește sesiune';
      }
    }
  }

  // ── AI Usage & Quota Window ───────────────────────────────────────────────
  function renderUsageBadge() {
    const btn = $('open-usage-btn');
    const sub = $('settings-usage-sub');
    const s = state.usageSummary;
    const lvl = s?.level || 'ok';
    const acked = state.usageAckLevel && state.usageAckLevel === lvl;
    if (btn) {
      btn.classList.toggle('warn', !acked && lvl === 'warning');
      btn.classList.toggle('crit', !acked && lvl === 'critical');
    }
    if (sub) {
      if (s && s.loaded && s.min_5h_pct !== null && s.min_5h_pct !== undefined) {
        const burn = s.high_burn ? ' · Consum rapid!' : '';
        sub.textContent = `Min 5h: ${Math.round(s.min_5h_pct)}% · Săpt: ${Math.round(s.min_weekly_pct ?? 100)}%${burn}`;
      } else {
        sub.textContent = 'Vezi cota rămasă per model și alertele de consum';
      }
    }
  }

  function buildUsageSparkline(points, level) {
    if (!points || points.length < 2) return '';
    const w = 260;
    const h = 24;
    const stroke = level === 'critical' ? 'var(--red)' : level === 'warning' ? 'var(--amber)' : 'var(--green)';
    const coords = points.map((pt, i) => {
      const x = (i / Math.max(1, points.length - 1)) * w;
      const y = h - 3 - (Math.max(0, Math.min(100, pt.pct)) / 100) * (h - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    return `<svg class="usage-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><polyline fill="none" stroke="${stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" points="${coords.join(' ')}" /></svg>`;
  }

  function formatResetLocal(iso) {
    if (!iso) return '';
    try {
      const d = new Date(iso);
      const hh = String(d.getHours()).padStart(2, '0');
      const mm = String(d.getMinutes()).padStart(2, '0');
      return `${hh}:${mm}`;
    } catch {
      return '';
    }
  }

  async function openUsageSheet() {
    const wrap = document.createElement('div');
    wrap.innerHTML = '<div class="empty-view"><div class="empty-sub">Se citesc limitele AI (5h &amp; săptămână)…</div></div>';

    function renderData(data) {
      if (data.summary) {
        state.usageSummary = data.summary;
        if (data.summary.level && data.summary.level !== 'ok') {
          state.usageAckLevel = data.summary.level;
          localStorage.setItem('agy_usage_ack', data.summary.level);
        }
        renderUsageBadge();
      }
      wrap.innerHTML = '';

      const head = document.createElement('div');
      head.className = 'usage-head-bar';
      head.innerHTML = `
        <span class="row-sub" style="margin:0">Actualizat ${data.updated_at ? relTime(data.updated_at) : 'acum'}${data.stale ? ' (cache)' : ''}</span>
        <button type="button" id="usage-refresh-btn" class="btn btn-secondary btn-sm">Reîmprospătează</button>
      `;
      head.querySelector('#usage-refresh-btn').onclick = () => fetchUsage(true);
      wrap.appendChild(head);

      if (data.error) {
        const errBar = document.createElement('div');
        errBar.className = 'notice-bar warn';
        errBar.innerHTML = `<div class="notice-copy"><div class="notice-title">Nu s-a putut actualiza cota</div><div class="notice-sub">${esc(data.error)}</div></div>`;
        wrap.appendChild(errBar);
      }

      const highBuckets = [];
      (data.groups || []).forEach((g) => {
        (g.buckets || []).forEach((b) => {
          if (b.is_high_burn || b.level === 'critical') highBuckets.push(b);
        });
      });

      if (highBuckets.length) {
        const warn = document.createElement('div');
        warn.className = 'notice-bar warn';
        const lines = highBuckets.map((b) => {
          const drop = b.drop_30m_pct > 0 ? ` (-${b.drop_30m_pct}% / 30m)` : '';
          return `${b.group_name} (${b.window_label}): ${b.remaining_pct}% rămas${drop}`;
        });
        warn.innerHTML = `
          <div class="notice-copy">
            <div class="notice-title">${highBuckets.some((b) => b.is_high_burn) ? 'Consum ridicat detectat' : 'Cotă critică'}</div>
            <div class="notice-sub">${esc(lines.join(' · '))}</div>
          </div>
        `;
        wrap.appendChild(warn);
      }

      // Per-group 5h & Weekly quota cards
      (data.groups || []).forEach((g) => {
        const card = document.createElement('div');
        card.className = 'usage-group-card';
        const modelsTxt = g.models?.length ? g.models.join(', ') : g.description;
        let html = `
          <div class="usage-group-title">${esc(g.name)}</div>
          ${modelsTxt ? `<div class="usage-group-models">${esc(modelsTxt)}</div>` : ''}
        `;

        (g.buckets || []).forEach((b) => {
          const lvl = b.level || 'ok';
          const resetParts = [];
          if (b.reset_in_label) {
            const hhmm = formatResetLocal(b.reset_time);
            resetParts.push(`Reset în ${b.reset_in_label}${hhmm && b.window === '5h' ? ` (${hhmm})` : ''}`);
          } else if (b.remaining_pct >= 99.5) {
            resetParts.push('Plin (nefolosit)');
          }
          const burnParts = [];
          if (b.drop_30m_pct > 0) burnParts.push(`-${b.drop_30m_pct}% / 30m`);
          if (b.eta_empty_label) burnParts.push(`ETA ~${b.eta_empty_label}`);
          const spikeTag = b.is_high_burn ? '<span class="tag tag-err">Consum rapid</span>' : '';

          html += `
            <div class="usage-bucket">
              <div class="usage-bucket-top">
                <div class="usage-bucket-label">
                  <span>${esc(b.window === '5h' ? 'Limită 5 ore' : b.window === 'weekly' ? 'Limită săptămânală' : b.name)}</span>
                  ${spikeTag}
                </div>
                <span class="usage-pct ${lvl}">${b.remaining_pct}%</span>
              </div>
              <div class="usage-bar">
                <div class="usage-bar-fill ${lvl}" style="width:${Math.max(0, Math.min(100, b.remaining_pct))}%"></div>
              </div>
              <div class="usage-bucket-meta">
                <span>${esc(resetParts.join(' · ') || '—')}</span>
                <span class="num">${esc(burnParts.join(' · '))}</span>
              </div>
              ${buildUsageSparkline(b.history, lvl)}
            </div>
          `;
        });

        card.innerHTML = html;
        wrap.appendChild(card);
      });

      // Local per-model activity breakdown (last 5h & 7d)
      const actLbl = document.createElement('div');
      actLbl.className = 'group-label';
      actLbl.style.marginTop = '16px';
      actLbl.textContent = 'Activitate per model (ultimele 5h / 7 zile)';
      const actGrp = document.createElement('div');
      actGrp.className = 'inset-group';
      if (!data.model_activity?.length) {
        actGrp.innerHTML = '<div class="list-row"><span class="row-sub">Nicio activitate locală în ultimele 7 zile.</span></div>';
      } else {
        data.model_activity.slice(0, 12).forEach((m) => {
          const row = document.createElement('div');
          row.className = 'list-row';
          row.innerHTML = `
            <div class="row-copy">
              <div class="row-title" style="font-size:14px">${esc(m.name)}</div>
              <div class="row-sub num">5h: ${m.turns_5h} pași (${m.tools_5h} tool-uri) · 7z: ${m.turns_7d} pași</div>
            </div>
            <div class="usage-model-pills">
              ${m.turns_5h > 0 ? `<span class="tag ${m.turns_5h >= 40 ? 'tag-warn' : 'tag-muted'}">${m.turns_5h} / 5h</span>` : `<span class="tag tag-muted">${m.turns_7d} / 7z</span>`}
            </div>
          `;
          actGrp.appendChild(row);
        });
      }
      wrap.appendChild(actLbl);
      wrap.appendChild(actGrp);

      // High consumption alerts timeline
      const alLbl = document.createElement('div');
      alLbl.className = 'group-label';
      alLbl.style.marginTop = '18px';
      alLbl.textContent = 'Vârfuri de consum & Alerte';
      const alGrp = document.createElement('div');
      alGrp.className = 'inset-group';
      if (!data.alerts?.length) {
        alGrp.innerHTML = '<div class="list-row"><span class="row-sub">Nicio alertă recentă. Vei primi notificare automată când consumul crește brusc (≥10%/30m pe 5h, ≥5% pe săptămână) sau scade sub 20%.</span></div>';
      } else {
        data.alerts.slice(0, 15).forEach((al) => {
          const row = document.createElement('div');
          row.className = 'list-row';
          row.style.alignItems = 'flex-start';
          row.innerHTML = `
            <span class="act-dot ${al.severity === 'critical' ? 'error' : 'warning'}"></span>
            <div class="row-copy">
              <div class="row-title" style="font-size:14px">${esc(al.title)}</div>
              <div class="row-sub">${esc(al.detail)}</div>
            </div>
            <span class="proj-time">${relTime(al.created_at)}</span>
          `;
          alGrp.appendChild(row);
        });
      }
      wrap.appendChild(alLbl);
      wrap.appendChild(alGrp);
    }

    let usageInFlight = null;
    async function fetchUsage(refresh = false) {
      if (!refresh && usageInFlight) return usageInFlight;
      const btn = wrap.querySelector('#usage-refresh-btn');
      if (btn) {
        btn.disabled = true;
        btn.textContent = 'Se verifică…';
      }
      const p = (async () => {
        try {
          const data = await api(`/api/usage${refresh ? '?refresh=true' : ''}`);
          renderData(data);
          if (refresh) showToast('Usage actualizat');
        } catch (err) {
          wrap.innerHTML = `<div class="empty-view"><div class="empty-sub">${esc(err.message)}</div></div>`;
        } finally {
          if (usageInFlight === p) usageInFlight = null;
        }
      })();
      usageInFlight = p;
      return p;
    }

    state.usageSheetUpdater = () => fetchUsage(false);
    pushSheet('AI Usage', wrap, {
      onClose: () => {
        state.usageSheetUpdater = null;
      },
    });
    await fetchUsage(false);
  }

  // ── Live Laptop Screen View ───────────────────────────────────────────────
  function renderScreenBadge() {
    const btn = $('open-screen-btn');
    const sub = $('settings-screen-sub');
    const st = state.screenStatus;
    const live = st && st.state === 'streaming';
    if (btn) btn.classList.toggle('streaming', !!live);
    if (sub) {
      if (live) sub.textContent = `Activ · ${st.width || st.target_width}px · ${st.fps} fps`;
      else if (st && st.state === 'awaiting_consent') sub.textContent = 'Așteaptă confirmare pe laptop…';
      else sub.textContent = st?.has_restore_token ? 'Gata de conectare instantă' : 'Vezi ecranul live în timp real';
    }
  }

  async function openScreenViewSheet() {
    const PRESETS = {
      eco: { label: 'Eco', fps: 2, width: 960, quality: 65 },
      normal: { label: 'Normal', fps: 4, width: 1280, quality: 72 },
      hd: { label: 'HD', fps: 6, width: 1600, quality: 82 },
    };
    let activePreset = 'normal';
    let zoomed = false;
    let streamImgEl = null;
    let lastStreamSignature = '';

    const wrap = document.createElement('div');
    wrap.innerHTML = `
      <div class="screen-status-bar">
        <div class="screen-status-left">
          <span id="sv-dot" class="status-dot offline"></span>
          <span id="sv-status-txt">Se verifică…</span>
        </div>
        <span id="sv-meta" class="num"></span>
      </div>

      <div id="sv-viewport" class="screen-viewport"></div>

      <div class="ios-segmented three" id="sv-presets">
        <button type="button" class="seg-opt" data-p="eco">Eco · 2fps</button>
        <button type="button" class="seg-opt active" data-p="normal">Normal · 4fps</button>
        <button type="button" class="seg-opt" data-p="hd">HD · 6fps</button>
      </div>

      <div class="screen-controls-grid">
        <button type="button" id="sv-toggle-btn" class="btn btn-primary btn-sm">Pornește Live View</button>
        <button type="button" id="sv-zoom-btn" class="btn btn-secondary btn-sm">Zoom 2×</button>
        <button type="button" id="sv-picker-btn" class="btn btn-secondary btn-sm">Schimbă ecranul</button>
        <button type="button" id="sv-snap-btn" class="btn btn-secondary btn-sm">Reîncarcă frame</button>
      </div>
      <div id="sv-note" class="row-sub" style="margin-top:12px;text-align:center"></div>
    `;

    const dotEl = wrap.querySelector('#sv-dot');
    const statusTxt = wrap.querySelector('#sv-status-txt');
    const metaEl = wrap.querySelector('#sv-meta');
    const viewport = wrap.querySelector('#sv-viewport');
    const toggleBtn = wrap.querySelector('#sv-toggle-btn');
    const zoomBtn = wrap.querySelector('#sv-zoom-btn');
    const pickerBtn = wrap.querySelector('#sv-picker-btn');
    const snapBtn = wrap.querySelector('#sv-snap-btn');
    const noteEl = wrap.querySelector('#sv-note');

    function detachStream() {
      if (streamImgEl) {
        streamImgEl.src = '';
        streamImgEl = null;
      }
      lastStreamSignature = '';
    }

    function attachStream(forceReload = false) {
      const sig = `${activePreset}-${state.screenStatus?.fps}-${state.screenStatus?.width}`;
      if (!forceReload && streamImgEl && lastStreamSignature === sig) return;
      detachStream();
      viewport.innerHTML = '';
      const img = document.createElement('img');
      img.className = 'screen-img';
      img.alt = 'Laptop screen live view';
      img.src = `/api/screen/stream?token=${encodeURIComponent(state.token)}&t=${Date.now()}`;
      img.onclick = () => toggleZoom();
      img.onerror = () => {
        if (state.screenStatus?.state === 'streaming') {
          img.src = `/api/screen/frame.jpg?token=${encodeURIComponent(state.token)}&t=${Date.now()}`;
        }
      };
      viewport.appendChild(img);
      streamImgEl = img;
      lastStreamSignature = sig;
    }

    function toggleZoom() {
      zoomed = !zoomed;
      viewport.classList.toggle('zoomed', zoomed);
      zoomBtn.textContent = zoomed ? 'Potrivește (Fit)' : 'Zoom 2×';
    }

    function renderState(st) {
      if (!st) return;
      state.screenStatus = st;
      renderScreenBadge();
      const s = st.state || 'idle';

      if (s === 'streaming') {
        dotEl.className = 'status-dot online';
        statusTxt.textContent = 'Live';
        metaEl.textContent = `${st.width || st.target_width}${st.height ? `×${st.height}` : 'px'} · ${st.fps} fps`;
        toggleBtn.textContent = 'Oprește';
        toggleBtn.className = 'btn btn-danger-subtle btn-sm';
        noteEl.textContent = 'Apasă pe imagine pentru zoom 2× și derulare pe cod.';
        attachStream(false);
      } else if (s === 'awaiting_consent' || s === 'starting') {
        detachStream();
        dotEl.className = 'status-dot';
        dotEl.style.background = 'var(--amber)';
        statusTxt.textContent = s === 'awaiting_consent' ? 'Așteaptă accept pe laptop…' : 'Se pornește…';
        metaEl.textContent = '';
        toggleBtn.textContent = 'Anulează';
        toggleBtn.className = 'btn btn-secondary btn-sm';
        viewport.innerHTML = `
          <div class="screen-placeholder">
            <span class="live-dot" style="width:10px;height:10px;background:var(--amber)"></span>
            <div class="empty-title" style="font-size:15px">Confirmă pe laptop</div>
            <div class="empty-sub">${st.has_restore_token ? 'Se reconectează automat la ecran…' : 'Apasă „Share” în dialogul GNOME de pe laptop o singură dată — data viitoare pornește automat.'}</div>
          </div>
        `;
        noteEl.textContent = '';
      } else if (s === 'error') {
        detachStream();
        dotEl.className = 'status-dot offline';
        dotEl.style.background = '';
        statusTxt.textContent = 'Oprit';
        metaEl.textContent = '';
        toggleBtn.textContent = 'Reîncearcă';
        toggleBtn.className = 'btn btn-primary btn-sm';
        viewport.innerHTML = `
          <div class="screen-placeholder">
            <div class="empty-title" style="font-size:15px">Nu s-a putut porni</div>
            <div class="empty-sub">${esc(st.error || 'Eroare necunoscută')}</div>
          </div>
        `;
        noteEl.textContent = '';
      } else {
        detachStream();
        dotEl.className = 'status-dot offline';
        dotEl.style.background = '';
        statusTxt.textContent = 'Oprit';
        metaEl.textContent = st.has_restore_token ? 'Token salvat' : '';
        toggleBtn.textContent = 'Pornește Live View';
        toggleBtn.className = 'btn btn-primary btn-sm';
        viewport.innerHTML = `
          <div class="screen-placeholder">
            <svg class="empty-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>
            <div class="empty-title" style="font-size:15px">Ecran laptop Live View</div>
            <div class="empty-sub">${st.has_restore_token ? 'Apasă „Pornește Live View” pentru stream instant peste Tailscale.' : 'Prima dată necesită accept „Share” pe laptop; apoi se reconectează automat fără prompt.'}</div>
          </div>
        `;
        noteEl.textContent = 'Captura se oprește automat după 45s de inactivitate ca să economisească bateria.';
      }
    }

    let screenStarting = false;
    async function startWithPreset(forcePicker = false) {
      if (screenStarting) return;
      screenStarting = true;
      const p = PRESETS[activePreset] || PRESETS.normal;
      toggleBtn.disabled = true;
      try {
        const st = await api('/api/screen/start', {
          method: 'POST',
          body: JSON.stringify({ fps: p.fps, width: p.width, quality: p.quality, force_picker: forcePicker }),
        });
        renderState(st);
      } catch (err) {
        showToast(err.message);
      } finally {
        screenStarting = false;
        toggleBtn.disabled = false;
      }
    }

    toggleBtn.onclick = async () => {
      const cur = state.screenStatus?.state;
      if (cur === 'streaming' || cur === 'awaiting_consent' || cur === 'starting') {
        detachStream();
        try {
          const st = await api('/api/screen/stop', { method: 'POST' });
          renderState(st);
          showToast('Live View oprit');
        } catch (err) {
          showToast(err.message);
        }
      } else {
        await startWithPreset(false);
      }
    };

    zoomBtn.onclick = toggleZoom;
    pickerBtn.onclick = () => startWithPreset(true);
    snapBtn.onclick = () => {
      if (state.screenStatus?.state === 'streaming') {
        attachStream(true);
        showToast('Stream reîncărcat');
      } else {
        startWithPreset(false);
      }
    };

    wrap.querySelectorAll('#sv-presets .seg-opt').forEach((btn) => {
      btn.onclick = () => {
        activePreset = btn.dataset.p;
        wrap.querySelectorAll('#sv-presets .seg-opt').forEach((b) => b.classList.toggle('active', b.dataset.p === activePreset));
        if (state.screenStatus?.state === 'streaming') {
          startWithPreset(false);
        }
      };
    });

    state.screenSheetUpdater = (st) => renderState(st);
    pushSheet('Ecran Laptop', wrap, {
      onClose: () => {
        detachStream();
        state.screenSheetUpdater = null;
      },
    });

    try {
      const st = await api('/api/screen/status');
      renderState(st);
      // If a restore token is already saved and not running yet, start seamlessly!
      if (st.available && st.state === 'idle' && st.has_restore_token) {
        startWithPreset(false);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  // ── Activity & Server Info ────────────────────────────────────────────────
  function renderActivity() {
    const el = $('activity-list');
    el.innerHTML = '';
    if (!state.activities.length) {
      el.innerHTML = '<div class="list-row"><span class="row-sub">Niciun eveniment încă.</span></div>';
      return;
    }
    state.activities.slice(0, 30).forEach((ev) => {
      const row = document.createElement('div');
      row.className = 'list-row';
      row.style.alignItems = 'flex-start';
      row.innerHTML = `
        <span class="act-dot ${esc(ev.level)}"></span>
        <div class="row-copy">
          <div class="row-title" style="font-size:14px">${esc(ev.title)}</div>
          ${ev.detail ? `<div class="row-sub" style="word-break:break-word">${esc(ev.detail.slice(0, 160))}</div>` : ''}
        </div>
        <span class="proj-time">${relTime(ev.timestamp)}</span>
      `;
      el.appendChild(row);
    });
  }

  function renderSystemTelemetry() {
    const el = $('system-telemetry-box');
    const s = state.info?.system;
    if (!el || !s) return;
    const upH = Math.floor((s.uptime_s || 0) / 3600);
    const upM = Math.floor(((s.uptime_s || 0) % 3600) / 60);
    const cells = [
      {
        label: 'Baterie',
        val: s.battery_pct !== null && s.battery_pct !== undefined ? `${s.battery_pct}%` : 'AC',
        sub: s.ac_online ? `${s.battery_status || 'Încărcare'} · Priză` : (s.battery_status || 'Pe baterie'),
        pct: s.battery_pct ?? 100,
        ok: (s.battery_pct ?? 100) > 25,
      },
      {
        label: 'CPU',
        val: `${s.cpu_pct}%`,
        sub: `${s.cpu_cores} nuclee${s.temp_c ? ` · ${s.temp_c}°C` : ''}`,
        pct: s.cpu_pct,
        ok: s.cpu_pct < 85,
      },
      {
        label: 'RAM',
        val: `${s.mem_used_gb} GB`,
        sub: `din ${s.mem_total_gb} GB (${s.mem_pct}%)`,
        pct: s.mem_pct,
        ok: s.mem_pct < 85,
      },
      {
        label: 'Disk',
        val: `${s.disk_free_gb} GB`,
        sub: `liber · up ${upH}h ${upM}m`,
        pct: s.disk_pct,
        ok: s.disk_pct < 90,
      },
    ];
    if (s.gpu) {
      const gpuPct = parseInt(String(s.gpu).split('%')[0], 10) || 0;
      cells.push({
        label: 'GPU',
        val: `${gpuPct}%`,
        sub: s.gpu.replace(/^\d+%\s*·\s*/, ''),
        pct: gpuPct,
        ok: gpuPct < 90,
        wide: true,
      });
    }
    let html = cells
      .map(
        (c) => `
      <div class="tele-cell"${c.wide ? ' style="grid-column:1 / -1"' : ''}>
        <div class="tele-label">${esc(c.label)}</div>
        <div class="tele-val">${esc(c.val)}</div>
        <div class="tele-sub">${esc(c.sub)}</div>
        <div class="thin-bar" style="margin-top:8px"><div class="thin-bar-fill ${c.ok ? 'complete' : ''}" style="width:${Math.min(100, c.pct)}%"></div></div>
      </div>`
      )
      .join('');

    if (s.listening_ports?.length) {
      const pills = s.listening_ports
        .map((p) => `<span class="port-pill">:${esc(p.port)} ${esc(p.process || 'srv')}</span>`)
        .join('');
      html += `
        <div class="tele-cell" style="grid-column:1 / -1">
          <div class="tele-label">Porturi active</div>
          <div class="ports-row">${pills}</div>
        </div>`;
    }
    el.innerHTML = html;
    renderLaptopControlLabels(s);
  }

  function renderLaptopControlLabels(sys) {
    const muteBtn = $('sys-mute-btn');
    const sub = $('laptop-ctrl-sub');
    if (!sys) return;
    if (muteBtn) {
      if (sys.volume_muted) muteBtn.textContent = 'Mut';
      else if (sys.volume_pct !== null && sys.volume_pct !== undefined) muteBtn.textContent = `${sys.volume_pct}%`;
      else muteBtn.textContent = 'Mute';
    }
    if (sub && sys.volume_pct !== null && sys.volume_pct !== undefined) {
      sub.textContent = `Volum: ${sys.volume_muted ? 'Oprit (Mute)' : `${sys.volume_pct}%`} · Restart, Lock & Sleep`;
    }
  }

  let sleepConfirmTimer = null;
  let sleepArmed = false;

  async function triggerSystemAction(action, btnEl = null) {
    if (action === 'sleep' && !sleepArmed) {
      sleepArmed = true;
      if (btnEl) btnEl.textContent = 'Sigur?';
      showToast('Apasă din nou Sleep pentru confirmare');
      clearTimeout(sleepConfirmTimer);
      sleepConfirmTimer = setTimeout(() => {
        sleepArmed = false;
        if (btnEl) btnEl.textContent = 'Sleep';
      }, 4500);
      return;
    }
    if (action === 'sleep') {
      sleepArmed = false;
      clearTimeout(sleepConfirmTimer);
      if (btnEl) btnEl.textContent = 'Sleep';
    }

    if (btnEl) btnEl.disabled = true;
    const origText = btnEl ? btnEl.textContent : '';
    if (action === 'restart_bridge' && btnEl) btnEl.textContent = 'Se repornește…';

    try {
      const res = await api('/api/system/action', {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      showToast(res.message || 'Executat');
      if (res.volume_pct !== undefined || res.volume_muted !== undefined) {
        if (state.info?.system) {
          state.info.system.volume_pct = res.volume_pct;
          state.info.system.volume_muted = res.volume_muted;
          renderLaptopControlLabels(state.info.system);
        }
      }
      if (action === 'restart_bridge') {
        // Wait briefly for systemd restart (~0.6s), poll /api/health, then reload clean PWA
        setTimeout(async () => {
          for (let i = 0; i < 18; i++) {
            await new Promise((r) => setTimeout(r, 450));
            try {
              const h = await fetch('/api/health', { cache: 'no-store' });
              if (h.ok) {
                showToast('Bridge repornit! Reîncărcare…');
                setTimeout(() => location.reload(), 350);
                return;
              }
            } catch {}
          }
          if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = origText;
          }
        }, 900);
        return;
      }
    } catch (err) {
      showToast(err.message);
    } finally {
      if (action !== 'restart_bridge' && btnEl) {
        btnEl.disabled = false;
      }
    }
  }

  function renderServerInfo() {
    if (!state.info) return;
    const rows = [
      ['Host', state.info.machine_name],
      ['Tailscale', state.info.network?.tailscale_https_url || state.info.network?.tailscale_url || 'Neactiv'],
      ['LAN', state.info.network?.lan_url || '—'],
      ['Cod', state.info.pairing?.code || '—'],
      ['Clienți / Push', `${state.info.ws_clients ?? 0} WS · ${state.info.push_subscriptions ?? 0} Push`],
    ];
    $('server-info-box').innerHTML = rows
      .map(([k, v]) => `<div class="list-row"><span class="row-sub" style="margin:0">${esc(k)}</span><span class="kv-val">${esc(v)}</span></div>`)
      .join('');
  }

  // ── Push Notifications ────────────────────────────────────────────────────
  function urlBase64ToUint8Array(base64String) {
    const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
    const raw = atob(base64);
    return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
  }

  async function enablePush() {
    const st = $('push-status');
    const isHttps = location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1';
    if (!isHttps) {
      st.textContent = 'Web Push pe iOS cere conexiune HTTPS (deschide linkul Tailscale).';
      return;
    }
    const isStandalone = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) {
      st.textContent = isStandalone
        ? 'PushManager indisponibil (necesită iOS 16.4+).'
        : 'Adaugă pagina pe Home Screen (Share → Add to Home Screen), apoi deschide iconița.';
      return;
    }
    try {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') {
        st.textContent = 'Permisiune notificări refuzată.';
        return;
      }
      const reg = await navigator.serviceWorker.ready;
      const { publicKey } = await api('/api/push/vapid-public-key');
      const sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(publicKey),
      });
      const json = sub.toJSON();
      await api('/api/push/subscribe', {
        method: 'POST',
        body: JSON.stringify({ endpoint: json.endpoint, keys: json.keys, device_label: 'iPhone PWA' }),
      });
      st.textContent = 'Notificări Push activate.';
      showToast('Push activat');
      loadInfo();
    } catch (e) {
      st.textContent = `Eroare Push: ${e.message}`;
    }
  }

  // ── Navigation & Events ───────────────────────────────────────────────────
  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${tab}`));
    document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    if (tab === 'inbox') {
      loadInbox();
      loadLiveTasks();
    }
    if (tab === 'projects') loadProjectsAndSessions();
    if (tab === 'chat') {
      loadAcpSessions(true);
      loadProjectsAndSessions();
    }
    if (tab === 'settings') {
      loadInfo();
      loadActivity();
    }
    updateChatScrollButton();
  }

  function wireEvents() {
    $('pair-submit-btn').onclick = () => exchangePairCode($('pair-code-input').value);
    $('pair-code-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') exchangePairCode($('pair-code-input').value);
    });

    document.querySelectorAll('.tab-btn').forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));
    $('bedside-pill').onclick = () => saveModePatch({ bedside_mode: !state.bedsideMode });
    $('open-usage-btn').onclick = openUsageSheet;
    $('settings-usage-btn').onclick = openUsageSheet;
    $('open-screen-btn').onclick = openScreenViewSheet;
    $('settings-screen-btn').onclick = openScreenViewSheet;
    $('enable-bedside-inline').onclick = () => saveModePatch({ bedside_mode: true });
    $('set-bedside').onchange = (e) => saveModePatch({ bedside_mode: e.target.checked });
    $('mode-turbo-btn').onclick = () => saveModePatch({ execution_mode: 'turbo' }).then(() => showToast('Mod Turbo'));
    $('mode-review-btn').onclick = () => saveModePatch({ execution_mode: 'request_review' }).then(() => showToast('Mod Request Review'));
    $('set-readonly').onchange = (e) => saveModePatch({ auto_allow_readonly_commands: e.target.checked });
    $('set-stop-hook').onchange = (e) => saveModePatch({ stop_hook_enabled: e.target.checked });
    $('set-strict').onchange = (e) => saveModePatch({ strict_mode: e.target.checked });

    $('refresh-inbox-btn').onclick = () => Promise.all([loadInbox(), loadActivity(), loadLiveTasks()]).then(() => showToast('Actualizat'));
    $('inbox-sub-requests').onclick = () => setInboxSubTab('requests');
    $('inbox-sub-notifs').onclick = () => setInboxSubTab('notifs');
    $('notif-filter-chips').querySelectorAll('.quick-chip').forEach((chip) => {
      chip.onclick = () => {
        state.notifFilter = chip.dataset.nf || 'all';
        $('notif-filter-chips').querySelectorAll('.quick-chip').forEach((c) => c.classList.toggle('active', c === chip));
        renderInboxNotifications();
      };
    });
    $('clear-notifs-btn').onclick = async () => {
      try {
        await api('/api/activity/clear', { method: 'POST' });
        state.activities = [];
        state.unreadNotifs = 0;
        renderActivity();
        renderInboxNotifications();
        showToast('Notificări curățate');
      } catch (err) {
        showToast(err.message);
      }
    };
    $('clear-inbox-all-btn').onclick = async () => {
      const btn = $('clear-inbox-all-btn');
      btn.disabled = true;
      try {
        const res = await api('/api/inbox/clear-all', { method: 'POST' });
        await loadInbox();
        showToast(res.cleared > 0 ? `Inbox curățat (${res.cleared})` : 'Inbox deja gol');
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    };
    $('refresh-projects-btn').onclick = () => loadProjectsAndSessions().then(() => showToast('Actualizat')).catch((err) => showToast(err.message));
    $('new-folder-btn').onclick = openNewFolderSheet;
    $('chat-new-folder-btn').onclick = openNewFolderSheet;
    $('simulate-btn').onclick = () => api('/api/inbox/simulate', { method: 'POST' }).then(loadInbox).catch((err) => showToast(err.message));
    $('clear-history-btn').onclick = () => api('/api/inbox/clear-history', { method: 'POST' }).then(() => { loadInbox(); showToast('Istoric curățat'); }).catch((err) => showToast(err.message));
    $('sheet-back-btn').onclick = popSheet;

    wireQuickTray($('acp-quick-btn'), $('acp-quick-tray'), $('acp-input'));
    wireMultilineTextarea($('acp-input'), () => sendAcpPromptText($('acp-input').value));
    $('chat-scroll-bottom').onclick = () => window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
    window.addEventListener('scroll', updateChatScrollButton, { passive: true });

    $('start-acp-session-btn').onclick = () => createAcpSession().catch(() => {});
    $('new-acp-btn').onclick = () => openNewSessionSheet();
    $('chat-sub-live').onclick = () => setChatSubTab('live');
    $('chat-sub-laptop').onclick = () => setChatSubTab('laptop');
    $('acp-stop-btn').onclick = async () => {
      if (!state.activeAcpId) return;
      try {
        await api(`/api/acp/sessions/${encodeURIComponent(state.activeAcpId)}/cancel`, { method: 'POST' });
        showToast('Oprit');
        loadAcpSessions(false);
      } catch (err) {
        showToast(err.message);
      }
    };
    $('acp-model-select').onchange = async (e) => {
      if (!state.activeAcpId) return;
      const sel = e.target;
      const active = state.acpSessions.find((s) => s.session_id === state.activeAcpId);
      const prev = active?.current_model_id || '';
      sel.disabled = true;
      try {
        const updated = await api(`/api/acp/sessions/${encodeURIComponent(state.activeAcpId)}/model`, {
          method: 'POST',
          body: JSON.stringify({ model_id: sel.value }),
        });
        const idx = state.acpSessions.findIndex((s) => s.session_id === state.activeAcpId);
        if (idx >= 0) state.acpSessions[idx] = updated;
        showToast('Model schimbat live');
      } catch (err) {
        if (prev) sel.value = prev;
        showToast(err.message);
      } finally {
        sel.disabled = false;
      }
    };
    $('acp-mode-select').onchange = async (e) => {
      if (!state.activeAcpId) return;
      const sel = e.target;
      const active = state.acpSessions.find((s) => s.session_id === state.activeAcpId);
      const prev = active?.current_mode_id || '';
      sel.disabled = true;
      try {
        const updated = await api(`/api/acp/sessions/${encodeURIComponent(state.activeAcpId)}/mode`, {
          method: 'POST',
          body: JSON.stringify({ mode_id: sel.value }),
        });
        const idx = state.acpSessions.findIndex((s) => s.session_id === state.activeAcpId);
        if (idx >= 0) state.acpSessions[idx] = updated;
        showToast('Mod schimbat live');
      } catch (err) {
        if (prev) sel.value = prev;
        showToast(err.message);
      } finally {
        sel.disabled = false;
      }
    };
    $('acp-composer').onsubmit = (e) => {
      e.preventDefault();
      sendAcpPromptText($('acp-input').value);
    };

    $('enable-push-btn').onclick = enablePush;
    $('sys-restart-btn').onclick = () => triggerSystemAction('restart_bridge', $('sys-restart-btn'));
    $('sys-lock-btn').onclick = () => triggerSystemAction('lock_screen', $('sys-lock-btn'));
    $('sys-vol-down').onclick = () => triggerSystemAction('volume_down', $('sys-vol-down'));
    $('sys-mute-btn').onclick = () => triggerSystemAction('mute_toggle', $('sys-mute-btn'));
    $('sys-vol-up').onclick = () => triggerSystemAction('volume_up', $('sys-vol-up'));
    $('sys-sleep-btn').onclick = () => triggerSystemAction('sleep', $('sys-sleep-btn'));
    $('test-push-btn').onclick = async () => {
      try {
        const res = await api('/api/push/test', { method: 'POST' });
        showToast(res.sent > 0 ? `Trimis (${res.sent})` : 'Nicio subscripție activă');
      } catch (err) {
        showToast(err.message);
      }
    };
    $('reset-push-btn').onclick = async () => {
      try {
        await api('/api/push/subscriptions', { method: 'DELETE' });
        showToast('Subscripții curățate — apasă Activează Push');
        loadInfo();
      } catch (err) {
        showToast(err.message);
      }
    };
    $('rotate-code-btn').onclick = async () => {
      try {
        const res = await api('/api/pair/rotate', { method: 'POST' });
        showToast(`Cod nou: ${res.code}`);
        loadInfo();
      } catch (err) {
        showToast(err.message);
      }
    };
    $('logout-btn').onclick = () => logout(true);
  }

  async function bootApp() {
    $('pair-screen').classList.add('hidden');
    $('app-shell').classList.remove('hidden');
    try {
      await Promise.all([loadInfo(), loadInbox(), loadLiveTasks(), loadProjectsAndSessions(), loadActivity(), loadAcpSessions()]);
      connectWS();
      if (location.hash === '#projects') switchTab('projects');
      else if (location.hash === '#chat') switchTab('chat');
      else if (location.hash === '#settings') switchTab('settings');
      else if (location.hash === '#usage') openUsageSheet();
    } catch {
      // handled by 401
    }
  }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  wireEvents();

  setInterval(() => {
    if (!state.token || document.visibilityState !== 'visible' || state.sheetStack.length > 0) return;
    const activeEl = document.activeElement;
    const isTypingInInbox = activeEl && $('inbox-pending-list')?.contains(activeEl);
    if (state.tab === 'projects') {
      loadProjectsAndSessions().catch(() => {});
    } else if (state.tab === 'inbox') {
      if (!isTypingInInbox) loadInbox().catch(() => {});
      loadLiveTasks().catch(() => {});
    }
  }, 15000);

  const params = new URLSearchParams(location.search);
  const pairParam = params.get('pair');
  if (pairParam) {
    exchangePairCode(pairParam);
  } else if (state.token) {
    bootApp();
  } else {
    $('pair-screen').classList.remove('hidden');
  }
})();
