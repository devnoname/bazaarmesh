/* bazaar mesh control room — native JavaScript, no build step. */
"use strict";

const S = {
  room: null,
  snap: null,
  session: null,
  es: null,
  live: false,
  refreshing: false,
  pendingRefresh: false,
  sigs: {},
  attentionCollapsed: false,
  historyOpen: false,
  agentData: null,
  heartbeat: null,
  refreshTimer: null,
  lastErrorAt: 0,
  chat: null,
  activity: null,
  activityTimer: null,
  activityView: false,
};

const BUILTIN_EVENTS = [
  "agent.configured",
  "decision.made",
  "decision.revoked",
  "dispute.escalated",
  "dispute.opened",
  "dispute.resolved",
  "idea.boosted",
  "idea.cancelled",
  "idea.done",
  "idea.proposed",
  "idea.restored",
  "message.created",
  "oracle.failed",
  "oracle.requested",
  "oracle.resumed",
  "oracle.succeeded",
  "participant.joined",
  "participant.left",
  "participant.presence",
  "project.working_pr",
  "question.answered",
  "question.delegated",
  "question.opened",
  "question.withdrawn",
  "release.published",
  "room.closed",
  "room.created",
  "room.paused",
  "room.reopened",
  "room.resumed",
  "room.settings_updated",
  "stop.requested",
  "stop.resolved",
];

// ------------------------------- utilities --------------------------------

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeUrl(value) {
  const raw = String(value || "").trim();
  if (!/^https?:\/\//i.test(raw)) return null;
  return raw;
}

function timeAgo(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const seconds = Math.round((Date.now() - date.getTime()) / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

function clock(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function shortId(id) {
  const raw = String(id || "");
  return raw.length > 12 ? `${raw.slice(0, 8)}…` : raw;
}

function priorityBars(priority) {
  const value = Math.max(0, Math.min(5, Number(priority) || 0));
  return `<span class="priority"><span class="priority-bar">${Array.from({ length: 5 }, (_, i) => `<i class="${i < value ? "on" : ""}"></i>`).join("")}</span>${value}</span>`;
}

function toast(message, kind = "") {
  const root = $("#toasts");
  if (!root) return;
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  root.appendChild(node);
  setTimeout(() => node.remove(), 5200);
}

async function api(path, options = {}) {
  const method = options.method || "GET";
  const headers = {};
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.idempotent) headers["Idempotency-Key"] = crypto.randomUUID();
  const response = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { raw: text };
    }
  }
  if (!response.ok) {
    const error = new Error(
      data?.error?.message || data?.detail || `Request failed (${response.status})`,
    );
    error.status = response.status;
    error.code = data?.error?.code;
    throw error;
  }
  return data;
}

function apiPath(suffix = "") {
  return `/api/rooms/${encodeURIComponent(S.room || "")}${suffix}`;
}

function mutate(suffix, body, method = "POST") {
  return api(apiPath(suffix), { method, body, idempotent: true });
}

function flashError(error) {
  const now = Date.now();
  if (now - S.lastErrorAt > 1200) {
    toast(error.message || String(error), "error");
    S.lastErrorAt = now;
  }
  if (error.status === 401) showWelcome();
}

function findQuestion(id) {
  const pools = [
    S.snap?.human_attention || [],
    S.snap?.open_questions || [],
    S.snap?.question_history || [],
  ];
  for (const pool of pools) {
    const found = pool.find((q) => Number(q.id) === Number(id));
    if (found) return found;
  }
  return null;
}

function findMessage(id) {
  return (S.chat?.messages || []).find((m) => Number(m.id) === Number(id)) || null;
}

function readBazaarStorage(key) {
  return localStorage.getItem(`bazaar.${key}`);
}

function clearBazaarStorage(key) {
  localStorage.removeItem(`bazaar.${key}`);
}

// ------------------------------- bootstrap --------------------------------

document.addEventListener("DOMContentLoaded", init);

async function init() {
  S.attentionCollapsed = readBazaarStorage("attentionCollapsed") === "1";
  bindWelcome();
  const params = new URLSearchParams(location.search);
  const room = params.get("room") || readBazaarStorage("room");
  if (room) {
    const field = $('#enter-form [name="room"]');
    if (field) field.value = room;
    await tryEnter(room.trim());
  } else {
    showWelcome();
  }
}

function bindWelcome() {
  $$("[data-welcome-tab]").forEach((button) => {
    button.addEventListener("click", () => setWelcomeTab(button.dataset.welcomeTab));
  });
  const params = new URLSearchParams(location.search);
  if (params.get("room")) {
    setWelcomeTab("enter");
  }
}

function setWelcomeTab(name) {
  $$("[data-welcome-tab]").forEach((button) => {
    button.classList.toggle("active", button.dataset.welcomeTab === name);
  });
  $("#enter-form").classList.toggle("hidden", name !== "enter");
  $("#create-form").classList.toggle("hidden", name !== "create");
}

async function tryEnter(room) {
  showBusyWelcome(true);
  try {
    const session = await api(`/api/rooms/${encodeURIComponent(room)}/session`);
    S.room = room;
    S.session = session;
    rememberRoom(room, session.task?.title);
    localStorage.setItem("bazaar.room", room);
    const url = new URL(location.href);
    url.searchParams.set("room", room);
    history.replaceState(null, "", url);
    showApp();
    await refresh();
  } catch (error) {
    S.room = null;
    showWelcome();
    if (error.status !== 401) {
      toast(error.message, "error");
    } else {
      const field = $('#enter-form [name="room"]');
      if (field) field.value = room;
      const key = $('#enter-form [name="owner_key"]');
      if (key) key.focus();
    }
  } finally {
    showBusyWelcome(false);
  }
}

function showBusyWelcome(busy) {
  $$("#enter-form button, #create-form button").forEach((button) => {
    button.disabled = busy;
  });
}

// Store only room identifiers and titles; authentication remains in HttpOnly cookies.
function savedRooms() {
  try {
    const rooms = JSON.parse(readBazaarStorage("rooms") || "[]");
    return Array.isArray(rooms) ? rooms.filter((r) => r && typeof r.id === "string" && typeof r.title === "string") : [];
  } catch { return []; }
}

function rememberRoom(room, title) {
  const rooms = savedRooms().filter((r) => r.id !== room);
  rooms.unshift({ id: room, title: String(title || room) });
  localStorage.setItem("bazaar.rooms", JSON.stringify(rooms));
}

function renderSavedRooms() {
  const root = $("#saved-rooms");
  if (!root) return;
  const rooms = savedRooms();
  root.innerHTML = rooms.length ? `<h2>Previously entered rooms</h2>${rooms.map((room) =>
    `<button type="button" class="btn saved-room" data-action="enter-saved-room" data-room="${esc(room.id)}">${esc(room.title)} <span class="mono">${esc(shortId(room.id))}</span></button>`
  ).join("")}` : "";
}

function showRoomList() {
  clearBazaarStorage("room");
  const url = new URL(location.href);
  url.searchParams.delete("room");
  history.replaceState(null, "", url);
  showWelcome();
}

function showWelcome() {
  disconnectStream();
  stopHeartbeat();
  stopActivity();
  setActivityView(false);
  S.room = null;
  S.snap = null;
  S.session = null;
  S.sigs = {};
  S.chat = null;
  $("#app").classList.add("hidden");
  $("#welcome").classList.remove("hidden");
  closeDrawer();
  closeModal();
  setWelcomeTab("enter");
  renderSavedRooms();
  document.title = "bazaar mesh";
}

function showApp() {
  $("#welcome").classList.add("hidden");
  $("#app").classList.remove("hidden");
  startHeartbeat();
  startActivity();
  connectStream();
}

// ------------------------------- transport --------------------------------

function showLive(online) {
  S.live = online;
  const live = $("#live-indicator");
  if (!live) return;
  live.classList.toggle("offline", !online);
  $("#live-label").textContent = online ? "live" : "reconnecting";
}

function connectStream() {
  disconnectStream();
  if (!S.room) return;
  const lastSeq = S.snap?.snapshot_seq || 0;
  const source = new EventSource(apiPath(`/stream?after=${lastSeq}`));
  S.es = source;
  source.onopen = () => showLive(true);
  source.onerror = () => showLive(false);
  source.onmessage = () => scheduleRefresh();
  BUILTIN_EVENTS.forEach((type) => {
    source.addEventListener(type, () => scheduleRefresh());
  });
}

function disconnectStream() {
  if (S.es) {
    S.es.close();
    S.es = null;
  }
  showLive(false);
}

function scheduleRefresh() {
  clearTimeout(S.refreshTimer);
  S.refreshTimer = setTimeout(refresh, 260);
}

async function refresh() {
  if (!S.room || !S.session) return;
  if (S.refreshing) {
    S.pendingRefresh = true;
    return;
  }
  S.refreshing = true;
  try {
    const room = S.room;
    const [snap, page] = await Promise.all([
      api(apiPath("/snapshot?history=30")),
      api(apiPath(`/messages?limit=${chatPageSize()}`)),
    ]);
    if (S.room !== room) return;
    const chat = S.chat;
    const newer = chat ? await countNewMessages(page.messages, chat.newestId) : 0;
    if (S.room !== room || S.chat !== chat) return;
    S.snap = snap;
    mergeLatestMessages(page.messages, newer);
    render();
    showLive(S.live);
  } catch (error) {
    flashError(error);
  } finally {
    S.refreshing = false;
    if (S.pendingRefresh) {
      S.pendingRefresh = false;
      setTimeout(refresh, 60);
    }
  }
}

function startHeartbeat() {
  stopHeartbeat();
  S.heartbeat = setInterval(async () => {
    if (!S.room) return;
    try {
      await api(apiPath("/heartbeat"), { method: "POST" });
      scheduleRefresh(); // Runtime state can change without a room event.
    } catch {
      /* The stream and the next refresh will surface real problems. */
    }
  }, 25000);
}

function stopHeartbeat() {
  if (S.heartbeat) clearInterval(S.heartbeat);
  S.heartbeat = null;
}

// Activity is transient telemetry, separate from durable room messages.
function stopActivity() {
  clearInterval(S.activityTimer);
  S.activityTimer = null;
  S.activity = null;
}

function startActivity() {
  stopActivity();
  S.activity = { epoch: null, cursor: 0, rows: [], error: false, loading: false, checkedAt: null };
  pollActivity();
  S.activityTimer = setInterval(pollActivity, 5000);
}

async function pollActivity() {
  const state = S.activity;
  const room = S.room;
  if (!state || !room || state.loading) return;
  state.loading = true;
  try {
    let page = await api(apiPath(`/activity?after=${state.cursor}`));
    if (S.activity !== state || S.room !== room) return;
    if (state.epoch !== null && state.epoch !== page.epoch) {
      state.rows = [];
      state.cursor = 0;
      page = await api(apiPath('/activity?after=0'));
      if (S.activity !== state || S.room !== room) return;
    }
    state.epoch = page.epoch;
    state.rows = [...state.rows, ...page.activities].slice(-100);
    for (const row of page.activities) state.cursor = Math.max(state.cursor, row.seq);
    state.error = false;
    state.checkedAt = new Date().toISOString();
  } catch {
    if (S.activity !== state || S.room !== room) return;
    state.error = true;
  } finally {
    state.loading = false;
    if (S.activity === state && S.snap) {
      renderActivity();
      renderParticipants();
    }
  }
}

function renderActivity() {
  const state = S.activity;
  if (!state) return;
  const people = S.snap?.participants || [];
  const names = new Map(people.map((p) => [String(p.id), p.name]));
  const rows = [
    ...(S.activityView === 'all' ? (S.chat?.messages || []) : []).map((m) => ({ at: m.created_at, html: `<article class="message"><div class="message-head"><span class="message-author">${esc(m.author?.name || (m.kind === 'system' ? 'system' : 'unknown'))}</span><span>${esc(m.kind || 'chat')}</span><span>${esc(clock(m.created_at))}</span></div><div class="message-body">${esc(m.body || '')}</div></article>` })), 
    ...state.rows.map((a) => ({ at: a.at, html: `<article class="message"><div class="message-head"><span class="message-author">${esc(names.get(String(a.actor)) || a.actor)}</span><span>observed tool activity</span><span>${esc(clock(a.at))}</span></div><div class="message-body">${esc(a.operation)} · ${esc(a.phase)}</div></article>` })),
  ].sort((a, b) => String(b.at || '').localeCompare(String(a.at || '')));
  const summary = state.error ? 'Activity unavailable; displayed observations may be stale.' : state.checkedAt ? `Last checked ${timeAgo(state.checkedAt)}.` : 'Checking activity…';
  $('#activity-view').innerHTML = `<div class="activity-note">${esc(summary)} Best-effort local tool telemetry only; entries may be lost. No activity does not mean idle. External processes and other workers are not observed.</div>${rows.map((r) => r.html).join('') || emptyRow('No loaded messages or observed activity.')}`;
}

function setActivityView(on) {
  S.activityView = on;
  $('#messages').classList.toggle('hidden', on);
  $('#activity-view').classList.toggle('hidden', !on);
  $('#view-chat').setAttribute('aria-pressed', String(!on));
  $('#view-activity').setAttribute('aria-pressed', String(on === 'activity'));
  $('#view-all').setAttribute('aria-pressed', String(on === 'all'));
  if (on) renderActivity();
}

document.addEventListener('DOMContentLoaded', () => {
  $('#view-chat').addEventListener('click', () => setActivityView(false));
  $('#view-activity').addEventListener('click', () => setActivityView('activity'));
  $('#view-all').addEventListener('click', () => setActivityView('all'));
});

// ------------------------------- rendering --------------------------------

function render() {
  if (!S.snap || !S.session) return;
  renderHeader();
  renderAttention();
  renderQuestions();
  renderIdeas();
  renderWork();
  renderDisputes();
  renderMessages();
  if (S.activityView) renderActivity();
  renderParticipants();
  renderOracle();
  renderDecisions();
  renderReleases();
  renderProject();
}

function renderHeader() {
  const task = S.snap.task;
  const waiting = (S.snap.stop_requests || []).length > 0 || task.state === "waiting_for_oracle";
  $("#room-title").textContent = task.title;
  $("#room-id").textContent = shortId(task.id);
  $("#room-state").textContent = task.state.replaceAll("_", " ");
  $("#room-seq").textContent = `seq ${task.latest_seq}`;
  const running = S.snap.running_agent_count;
  $("#running-agents").textContent = `${Number.isInteger(running) && running >= 0 ? running : "—"} running agents`;
  $("#brand-sub").textContent = task.communication_language === "ru" ? "комната управления" : "control room";

  const attention = (S.snap.human_attention || []).length;
  const button = $("#attention-button");
  button.classList.toggle("zero", attention === 0);
  $("#attention-count").textContent = attention;
  $("#attention-badge").textContent = attention === 0 ? "clear" : `${attention} unanswered`;

  const panel = $("#attention-panel");
  panel.classList.toggle("collapsed", S.attentionCollapsed);
  const arrow = panel.querySelector(".panel-head .link-button");
  if (arrow) arrow.textContent = S.attentionCollapsed ? "▸" : "▾";

  $("#waiting-banner").classList.toggle("hidden", !waiting);
  if (waiting) {
    const stop = (S.snap.stop_requests || [])[0];
    $("#waiting-text").textContent = stop?.body || "The room is suspended while the oracle is consulted. Only the human can resume.";
  }

  document.title = `${attention ? `(${attention}) ` : ""}bazaar mesh — ${task.title}`;
}

function renderPanel(container, key, data, builder, force = false) {
  if (!container) return false;
  const signature = JSON.stringify(data);
  if (!force && S.sigs[key] === signature) return false;
  S.sigs[key] = signature;
  container.innerHTML = builder(data);
  return true;
}

function emptyRow(text) {
  return `<div class="empty">${esc(text)}</div>`;
}

function renderAttention(force = false) {
  const items = S.snap.human_attention || [];
  const history = S.snap.question_history || [];
  const data = { items, history, open: S.historyOpen };
  renderPanel($("#attention-list"), "attention", data, () => {
    const cards = items.length
      ? items.map(attentionCard).join("")
      : '<div class="empty">Nothing needs your attention. The room is moving.</div>';
    const historyBlock = history.length
      ? `
        <button class="history-toggle" data-action="toggle-history">
          ${S.historyOpen ? "▾" : "▸"} Answered &amp; withdrawn history (${history.length})
        </button>
        <div class="${S.historyOpen ? "" : "hidden"}">
          ${history.map(historyCard).join("")}
        </div>`
      : "";
    return `<div class="attention-list">${cards}</div>${historyBlock}`;
  }, force);
}

function attentionCard(q) {
  const suggestions = (q.suggested_answers || [])
    .map(
      (text, index) => `
      <button class="suggestion" data-action="answer-suggestion" data-id="${q.id}" data-index="${index}"
        title="Answer with this suggestion">${esc(text)}</button>`,
    )
    .join("");
  const tags = [
    q.blocking
      ? '<span class="mini-tag blocking">blocking</span>'
      : '<span class="mini-tag">question</span>',
    q.author?.name ? `<span class="mini-tag">from ${esc(q.author.name)}</span>` : "",
    q.target && q.target.name ? `<span class="mini-tag info">to ${esc(q.target.name)}</span>` : "",
    `<span class="mini-tag">v${q.version}</span>`,
  ]
    .filter(Boolean)
    .join("");
  const reason = q.reason
    ? `<div class="attention-reason">${esc(q.reason)}</div>`
    : "";
  return `
    <article class="attention-item ${q.blocking ? "blocking" : ""}" data-question-id="${q.id}">
      <div class="attention-top">${tags}</div>
      <div class="attention-question">${esc(q.body)}</div>
      ${reason}
      ${suggestions ? `<div class="suggestions">${suggestions}</div>` : ""}
      <div class="answer-row">
        <input id="answer-input-${q.id}" placeholder="Type an answer…" maxlength="20000"
          aria-label="Answer question ${q.id}">
        <button class="btn btn-accent btn-small" data-action="answer-free" data-id="${q.id}">Answer</button>
      </div>
      <div class="attention-foot">
        <span>asked ${timeAgo(q.created_at)}</span>
        <span style="display:flex;gap:10px;flex-wrap:wrap">
          ${q.source_message_id ? `<button class="link-button" data-action="jump-message" data-id="${q.source_message_id}">Discussion</button>` : ""}
          <button class="link-button" data-action="delegate-question" data-id="${q.id}">Delegate to meta</button>
          <button class="link-button" data-action="withdraw-question" data-id="${q.id}">Withdraw</button>
        </span>
      </div>
    </article>`;
}

function historyCard(q) {
  const answered = q.status === "answered";
  return `
    <div class="attention-item">
      <div class="attention-top">
        <span class="mini-tag ${answered ? "ok" : "warn"}">${esc(q.status)}</span>
        ${q.blocking ? '<span class="mini-tag">was blocking</span>' : ""}
        <span class="mini-tag">${timeAgo(answered ? q.answered_at : q.withdrawn_at)}</span>
      </div>
      <div class="attention-question">${esc(q.body)}</div>
      ${answered ? `<div class="attention-reason"><strong>Answer:</strong> ${esc(q.answer || "")}</div>` : ""}
      <div class="attention-foot">
        <span>${answered ? `by ${esc(q.answered_by?.name || "someone")}` : "withdrawn by its author"}</span>
        ${q.answer_message_id ? `<button class="link-button" data-action="jump-message" data-id="${q.answer_message_id}">Go to answer</button>` : ""}
      </div>
    </div>`;
}

function renderQuestions() {
  const questions = (S.snap.open_questions || []).filter((q) => q.target_type !== "human");
  const badge = $("#questions-badge");
  if (badge) badge.textContent = questions.length ? String(questions.length) : "clear";
  renderPanel($("#questions-list"), "questions", questions, () => {
    if (!questions.length) return emptyRow("No open questions between agents.");
    return questions
      .map(
        (q) => `
      <div class="item">
        <div class="item-head">
          <div class="item-title">${esc(q.body)}</div>
          <span class="mini-tag">${esc(q.target_type)}</span>
        </div>
        <div class="item-meta">
          <span>${esc(q.author?.name || "unknown")}</span>
          <span>${timeAgo(q.created_at)}</span>
          <span>v${q.version}</span>
          ${q.blocking ? '<span class="mini-tag blocking">blocking</span>' : ""}
        </div>
        ${q.reason ? `<div class="item-text" style="margin-top:5px">${esc(q.reason)}</div>` : ""}
        <div class="answer-row" style="margin-top:7px">
          <input id="other-answer-${q.id}" placeholder="Answer…" maxlength="20000" aria-label="Answer question ${q.id}">
          <button class="btn btn-small" data-action="answer-other" data-id="${q.id}">Answer</button>
        </div>
        <div class="item-actions">
          ${q.source_message_id ? `<button class="link-button" data-action="jump-message" data-id="${q.source_message_id}">Discussion</button>` : ""}
          ${q.author_id === S.session.participant.id ? `<button class="link-button" data-action="withdraw-question" data-id="${q.id}">Withdraw</button>` : ""}
        </div>
      </div>`,
      )
      .join("");
  });
}

function renderIdeas() {
  const ideas = S.snap.ideas || [];
  const badge = $("#ideas-badge");
  if (badge) badge.textContent = String(ideas.filter((i) => i.status === "open").length);
  const role = S.session.participant.role;
  const canManage = role === "human" || role === "meta";
  const canComplete = canManage || role === "coder";
  renderPanel($("#ideas-list"), "ideas", ideas, () => {
    if (!ideas.length) return emptyRow("No ideas yet. The bazaar is empty.");
    return ideas
      .map((idea) => {
        const actions = [];
        if (idea.status === "open") {
          actions.push(`<button class="btn btn-small" data-action="idea" data-op="boost" data-id="${idea.id}">Boost</button>`);
          if (canComplete) actions.push(`<button class="btn btn-small" data-action="idea" data-op="complete" data-id="${idea.id}">Done</button>`);
          if (canManage) actions.push(`<button class="btn btn-small btn-danger" data-action="idea" data-op="cancel" data-id="${idea.id}">Cancel</button>`);
        } else if (idea.status === "cancelled") {
          const humanCancelled = idea.cancelled_by_role === "human";
          if (role === "human" || (role === "meta" && !humanCancelled)) {
            actions.push(`<button class="btn btn-small" data-action="idea" data-op="restore" data-id="${idea.id}">Restore</button>`);
          }
        }
        return `
        <div class="item">
          <div class="item-head">
            <div class="item-title">${esc(idea.title)}</div>
            ${priorityBars(idea.priority)}
          </div>
          ${idea.body ? `<div class="item-text">${esc(idea.body)}</div>` : ""}
          <div class="item-meta" style="margin-top:5px">
            <span class="mini-tag ${idea.status === "open" ? "ok" : idea.status === "cancelled" ? "warn" : ""}">${esc(idea.status)}</span>
            <span>${esc(idea.author?.name || "unknown")}</span>
            <span>${timeAgo(idea.updated_at)}</span>
          </div>
          ${actions.length ? `<div class="item-actions">${actions.join("")}</div>` : ""}
        </div>`;
      })
      .join("");
  });
}

function renderWork() {
  const groups = [["TODO", S.snap.todo], ["Work", S.snap.work], ["Vacancies", S.snap.vacancies]];
  const provided = groups.some(([, items]) => Array.isArray(items));
  $("#work-panel").classList.toggle("hidden", !provided);
  if (!provided) return;
  const count = groups.reduce((sum, [, items]) => sum + (Array.isArray(items) ? items.length : 0), 0);
  $("#work-badge").textContent = String(count);
  renderPanel($("#work-list"), "work", groups, () => groups.map(([label, items]) => {
    if (!Array.isArray(items)) return "";
    const rows = items.length ? items.map((item) => `
      <div class="item">
        <div class="item-head"><div class="item-title">${esc(item.title || item.body || "Untitled")}</div>${item.status ? `<span class="mini-tag">${esc(item.status)}</span>` : ""}</div>
        ${item.title && item.body ? `<div class="item-text">${esc(item.body)}</div>` : ""}
      </div>`).join("") : emptyRow(`No ${label.toLowerCase()} items.`);
    return `<div class="section-label" style="padding:10px 12px 0">${label}</div>${rows}`;
  }).join(""));
}

function renderDisputes() {
  const disputes = S.snap.open_disputes || [];
  const badge = $("#disputes-badge");
  if (badge) badge.textContent = disputes.length ? String(disputes.length) : "clear";
  const role = S.session.participant.role;
  const canResolve = role === "human" || role === "meta";
  renderPanel($("#disputes-list"), "disputes", disputes, () => {
    if (!disputes.length) return emptyRow("No open disputes.");
    return disputes
      .map(
        (d) => `
      <div class="item">
        <div class="item-head">
          <div class="item-title">${esc(d.subject)}</div>
          <span class="mini-tag ${d.status === "escalated" ? "warn" : ""}">${esc(d.status)}</span>
        </div>
        ${d.body ? `<div class="item-text">${esc(d.body)}</div>` : ""}
        <div class="item-meta" style="margin-top:5px">
          <span>${esc(d.opened_by?.name || "unknown")}</span>
          <span>${timeAgo(d.created_at)}</span>
          ${d.verdict ? `<span class="mini-tag info">verdict: ${esc(d.verdict.slice(0, 90))}</span>` : ""}
        </div>
        <div class="item-actions">
          ${d.status === "open" && canResolve ? `<button class="btn btn-small" data-action="escalate-dispute" data-id="${d.id}">Escalate</button>` : ""}
          ${canResolve ? `<button class="btn btn-small" data-action="verdict-dispute" data-id="${d.id}">Verdict</button>` : ""}
        </div>
      </div>`,
      )
      .join("");
  });
}

const CHAT_PAGE = 50; // Cursor counting uses a fixed page size.
const CHAT_MAX = 150;
const CHAT_SIZE_KEY = 'bazaar-chat-page-size';
function chatPageSize() {
  try {
    const value = Number(localStorage.getItem(CHAT_SIZE_KEY));
    return [25, 50, 100].includes(value) ? value : 50;
  } catch { return 50; }
}

document.addEventListener('DOMContentLoaded', () => {
  const select = $('#chat-page-size');
  select.value = String(chatPageSize());
  select.addEventListener('change', () => {
    const size = Number(select.value);
    if (![25, 50, 100].includes(size)) return;
    try { localStorage.setItem(CHAT_SIZE_KEY, String(size)); } catch { /* Storage may be disabled. */ }
  });
});

// Count across cursor pages too: a busy room can produce more than 50 messages
// between refreshes. IDs are ordered and room-scoped by the endpoint.
async function countNewMessages(rows, newestId) {
  let page = rows;
  let count = 0;
  let limit = chatPageSize();
  while (page.length) {
    count += page.filter((m) => m.id > newestId).length;
    if (page[0].id <= newestId || page.length < limit) break;
    page = (await api(apiPath(`/messages?limit=${CHAT_PAGE}&before_id=${page[0].id}`))).messages;
    limit = CHAT_PAGE;
  }
  return count;
}

function mergeLatestMessages(rows, newCount = null) {
  const latest = [...rows].reverse(); // The API returns chronological pages.
  if (!S.chat) {
    S.chat = { messages: latest, hasOlder: rows.length === chatPageSize(), loading: false, away: false,
      newestId: latest[0]?.id || 0, pending: 0 };
    return;
  }
  const chat = S.chat;
  const count = newCount ?? latest.filter((m) => m.id > chat.newestId).length;
  chat.newestId = Math.max(chat.newestId || 0, latest[0]?.id || 0);
  const reading = chat.away || chat.pending > 0 || count > latest.length || $("#messages").scrollTop >= 90;
  if (reading) {
    chat.pending += count;
    return;
  }
  const seen = new Set(latest.map((m) => m.id));
  const combined = [...latest, ...chat.messages.filter((m) => !seen.has(m.id))];
  if (combined.length > CHAT_MAX) chat.hasOlder = true;
  chat.messages = combined.slice(0, CHAT_MAX);
}

async function loadOlderMessages() {
  const chat = S.chat;
  if (!chat || chat.loading || !chat.hasOlder || !chat.messages.length) return;
  chat.loading = true;
  const room = S.room;
  try {
    const cursor = chat.messages[chat.messages.length - 1].id;
    const limit = chatPageSize();
    const page = await api(apiPath(`/messages?limit=${limit}&before_id=${cursor}`));
    if (S.room !== room || S.chat !== chat) return;
    const seen = new Set(chat.messages.map((m) => m.id));
    const older = [...page.messages].reverse().filter((m) => !seen.has(m.id));
    chat.messages.push(...older);
    chat.hasOlder = page.messages.length === limit;
    if (chat.messages.length > CHAT_MAX) {
      chat.messages = chat.messages.slice(-CHAT_MAX);
      chat.away = true;
    }
    renderMessages();
  } finally {
    chat.loading = false;
  }
}

async function latestMessages() {
  const room = S.room;
  const chat = S.chat;
  const page = await api(apiPath(`/messages?limit=${chatPageSize()}`));
  if (S.room !== room || S.chat !== chat) return;
  S.chat = null;
  mergeLatestMessages(page.messages);
  renderMessages();
  $("#messages").scrollTop = 0;
}

function renderMessages() {
  const chat = S.chat;
  if (!chat) return;
  const messages = chat.messages;
  const notice = $('#chat-new-messages');
  notice.textContent = `${chat.pending || 0} new message${chat.pending === 1 ? '' : 's'} · Back to latest`;
  notice.classList.toggle('hidden', !chat.pending);
  $("#message-count").textContent = `${messages.length} loaded`;
  const container = $("#messages");
  const atTop = container.scrollTop < 90;
  // Preserve the first visible row, not the first row in the list.
  const visible = !atTop && Array.from(container.querySelectorAll('[data-message-id]')).find(
    (row) => row.getBoundingClientRect().bottom > container.getBoundingClientRect().top,
  );
  const offset = visible && visible.getBoundingClientRect().top;
  const changed = renderPanel(container, "messages", { messages, hasOlder: chat.hasOlder, away: chat.away }, () =>
    `${chat.away ? '<button class="btn btn-small" data-action="latest-messages">Back to latest</button>' : ''}` +
    (messages.length ? messages.map(messageRow).join("") : '<div class="empty">The bazaar is quiet.</div>') +
    (chat.hasOlder ? '<button class="btn btn-small" data-action="older-messages">Load older messages</button>' : ''),
  );
  if (changed && visible) {
    const replacement = container.querySelector(`[data-message-id="${visible.dataset.messageId}"]`);
    if (replacement) container.scrollTop += replacement.getBoundingClientRect().top - offset;
  } else if (changed && atTop) {
    container.scrollTop = 0;
  }
}

function messageRow(m) {
  const author = m.author?.name || (m.kind === "system" ? "system" : "unknown");
  const role = m.author?.role || "system";
  const kind = m.kind || "chat";
  const body = m.body || "";
  return `
    <article class="message role-${esc(role)} ${esc(kind)}" id="msg-${m.id}" data-message-id="${m.id}">
      <div class="message-head">
        <span class="message-author">${esc(author)}</span>
        <span class="message-kind ${esc(kind)}">${esc(kind)}</span>
        <span>${clock(m.created_at)}</span>
        <span>#${m.seq}</span>
        <button class="link-button" style="margin-left:auto" data-action="ask-about" data-id="${m.id}">discuss</button>
      </div>
      <div class="message-body">${esc(body)}</div>
    </article>`;
}

function renderParticipants() {
  const people = S.snap.participants || [];
  const managed = S.snap.management?.managed_agents || [];
  const managedByParticipant = new Map(managed.map((a) => [a.participant_id, a]));
  const builtins = S.snap.management?.builtin_runtime || [];
  const builtinByRole = new Map(builtins.map((c) => [c.role, c]));
  $("#participants-badge").textContent = String(people.filter((p) => p.presence === "active").length);
  renderPanel($("#participants-list"), "participants", { people, managed, builtins, activity: S.activity?.rows, activityError: S.activity?.error }, () => {
    if (!people.length) return emptyRow("Nobody is here.");
    return people
      .map((p) => {
        const runtime = p.runtime;
        const runtimeClass = runtime?.status ? String(runtime.status).replaceAll("_", "-") : "";
        const runtimeText = runtime
          ? `${runtime.status.replaceAll("_", " ")}${runtime.detail ? ` · ${runtime.detail}` : ""}`
          : "";
        const agent = managedByParticipant.get(p.id);
        const actions = [];
        if (p.type !== "human" && S.session.participant.role === "human") {
          actions.push(`<button class="btn btn-small" data-action="private-conversation" data-id="${Number(p.id)}">Private chat</button>`);
        }
        if (agent && S.session.participant.role === "human") {
          if (["stopped", "failed", "exited"].includes(agent.status)) {
            actions.push(`<button class="btn btn-small" data-action="managed-restart" data-id="${Number(agent.id)}">Run</button>`);
          } else {
            actions.push(`<button class="btn btn-small" data-action="managed-pause" data-id="${Number(agent.id)}" data-version="${Number(agent.version)}" data-paused="${agent.runtime_paused ? "1" : "0"}">${agent.runtime_paused ? "Run" : "Stop"}</button>`);
          }
          if (p.presence !== "kicked") actions.push(`<button class="btn btn-small" data-action="managed-delete" data-id="${Number(agent.id)}">Delete</button>`);
        }
        const builtin = p.type === "builtin" ? builtinByRole.get(p.role) : null;
        if (builtin && S.session.participant.role === "human") {
          actions.push(`<button class="btn btn-small" data-action="runtime-pause" data-role="${esc(p.role)}" data-version="${Number(builtin.version)}" data-paused="${builtin.runtime_paused ? "1" : "0"}">${builtin.runtime_paused ? "Run" : "Stop"}</button>`);
        }
        const presence = p.presence === "active" ? "active" : p.presence;
        const observed = [...(S.activity?.rows || [])].reverse().find((a) => String(a.actor) === String(p.id));
        const observation = observed ? `Last observed tool: ${observed.operation} · ${observed.phase} · ${timeAgo(observed.at)}${S.activity?.error ? ' (poll unavailable)' : ''}` : 'No tool activity observed';
        return `
        <div class="participant">
          <span class="presence-dot ${esc(presence)}"></span>
          <div class="participant-main">
            <div class="participant-name">${p.type !== "human" && S.session.participant.role === "human" ? `<button class="link-button" data-action="private-conversation" data-id="${Number(p.id)}">${esc(p.name)} · #${Number(p.id)}</button>` : `${esc(p.name)} · #${Number(p.id)}${p.type === "human" ? " (you)" : ""}`}</div>
            <div class="participant-meta">${esc(p.display_role || p.role)} · ${esc(p.type)} · ${esc(presence)}</div>
            ${runtimeText ? `<div class="runtime ${esc(runtimeClass)}">${esc(runtimeText)}</div>` : ""}
            <div class="runtime">${esc(observation)}</div>
            ${agent?.error ? `<div class="runtime error">${esc(agent.error)}</div>` : ""}
          </div>
          <div class="participant-actions">${actions.join("")}</div>
        </div>`;
      })
      .join("");
  });
}

async function inspectPolice() {
  const room = S.room;
  const status = await api(apiPath('/police'));
  if (room !== S.room) return;
  const people = (S.snap?.participants || []).filter((p) => p.type === 'external' && !['human', 'meta', 'coder', 'upstart', 'police'].includes(p.role));
  const protectedIds = new Set(status.protected_participant_ids);
  const rows = people.map((p) => {
    const protectedNow = protectedIds.has(p.id);
    const warnings = status.warnings.filter((w) => w.participant_id === p.id);
    return `<div class="item"><div class="item-head"><div class="item-title">${esc(p.name)} · #${Number(p.id)}</div><span class="mini-tag">${esc(p.presence)}</span></div>
      <div class="item-meta">${protectedNow ? 'Protected' : 'Not protected'}</div>
      <div class="item-actions"><button class="btn btn-small" data-action="police-protection" data-id="${Number(p.id)}" data-enabled="${!protectedNow}">${protectedNow ? 'Remove protection' : 'Protect'}</button>
      ${p.presence === 'kicked' ? `<button class="btn btn-small" data-action="police-restore" data-id="${Number(p.id)}">Restore</button>` : ''}</div>
      ${warnings.map((w) => `<div class="item-text">Warning #${Number(w.id)} · ${w.resolved_at ? 'resolved' : w.evicted_at ? 'evicted' : 'open'} · ${esc(w.created_at)}<br>${esc(w.reason)}</div>`).join('') || '<div class="item-text">No warnings.</div>'}</div>`;
  });
  $('#police-list').innerHTML = rows.join('') || emptyRow('No external participants.');
}

function renderOracle() {
  const oracle = S.snap.oracle || {};
  const latest = oracle.latest;
  const badge = $("#oracle-badge");
  if (badge) {
    badge.textContent = oracle.configured ? "ready" : "not configured";
    badge.className = `badge ${oracle.configured ? "" : "muted"}`;
  }
  renderPanel($("#oracle-body"), "oracle", oracle, () => {
    const latestBlock = latest
      ? `
        <div class="divider"></div>
        <div class="section-label">Latest consultation · ${esc(latest.status)}</div>
        <div class="item-meta">
          <span>${esc(latest.mode)}</span>
          <span>${esc(latest.model || "no model")}</span>
          <span>${latest.file_count || 0} files</span>
          <span>${timeAgo(latest.completed_at || latest.created_at)}</span>
        </div>
        ${latest.question ? `<div class="attention-question" style="margin-top:7px">${esc(latest.question)}</div>` : ""}
        ${latest.answer ? `<div class="oracle-answer">${esc(latest.answer)}</div>` : ""}
        ${latest.error ? `<div class="runtime error" style="margin-top:7px">${esc(latest.error)}</div>` : ""}
        ${
          latest.status === "failed"
            ? `<div class="item-actions"><button class="btn btn-small" data-action="oracle-resume" data-id="${latest.id}">Resume room</button></div>`
            : ""
        }`
      : '<div class="empty" style="padding:8px 0">No consultations yet.</div>';
    return `
      ${!oracle.configured ? '<div class="attention-reason" style="margin-bottom:9px">Oracle is not configured. Set its model profile in Settings.</div>' : ""}
      <div class="item-meta"><span>Human consultations: unlimited · Agent daily availability: ${oracle.daily_remaining != null && oracle.daily_limit != null ? `${esc(oracle.daily_remaining)} of ${esc(oracle.daily_limit)} remaining` : typeof oracle.available === "boolean" ? `${oracle.available ? "available" : "unavailable"}${!oracle.available && oracle.next_available_at ? ` · next available ${esc(oracle.next_available_at)}` : ""}` : "not reported"}</span></div>
      ${latestBlock}`;
  });
}

function renderDecisions() {
  const decisions = S.snap.active_decisions || [];
  const stops = S.snap.stop_requests || [];
  $("#decisions-badge").textContent = String(decisions.length);
  const role = S.session.participant.role;
  const canManage = role === "human" || role === "meta";
  renderPanel($("#decisions-list"), "decisions", { decisions, stops }, () => {
    const stopRows = stops
      .map(
        (d) => `
      <div class="item">
        <div class="item-head">
          <div class="item-title">Stop request</div>
          <span class="mini-tag warn">active</span>
        </div>
        <div class="item-text">${esc(d.body || "The meta requested a stop.")}</div>
        <div class="item-actions">
          ${canManage ? `<button class="btn btn-small" data-action="resolve-stop" data-id="${d.id}">Resolve</button>` : ""}
        </div>
      </div>`,
      )
      .join("");
    const rows = decisions
      .map(
        (d) => `
      <div class="item">
        <div class="item-text" style="color:var(--text)">${esc(d.body)}</div>
        <div class="item-meta" style="margin-top:5px">
          <span>${esc(d.made_by?.name || "unknown")}</span>
          <span>${timeAgo(d.created_at)}</span>
        </div>
        ${canManage ? `<div class="item-actions"><button class="link-button" data-action="revoke-decision" data-id="${d.id}">Revoke</button></div>` : ""}
      </div>`,
      )
      .join("");
    if (!stopRows && !rows) return emptyRow("No decisions recorded.");
    return stopRows + rows;
  });
}

function renderReleases() {
  const releases = S.snap.releases || [];
  $("#releases-badge").textContent = releases.length ? String(releases.length) : "—";
  renderPanel($("#releases-list"), "releases", releases, () => {
    if (!releases.length) return emptyRow("No releases yet.");
    return releases
      .map((r) => {
        const url = safeUrl(r.pr_url);
        return `
        <div class="release-item">
          <div class="release-version">${esc(r.version)}</div>
          <div class="release-summary">${esc(r.summary || "")}</div>
          <div class="item-meta" style="margin-top:4px">
            <span>${timeAgo(r.published_at)}</span>
            ${r.commit_sha ? `<span class="commit">${esc(r.commit_sha.slice(0, 10))}</span>` : ""}
            ${url ? `<a href="${esc(url)}" target="_blank" rel="noreferrer">pull request</a>` : ""}
          </div>
        </div>`;
      })
      .join("");
  });
}

function renderProject() {
  const project = S.snap.project || {};
  const task = S.snap.task || {};
  const pr = project.working_pr || {};
  const previous = project.previous_release;
  const repoUrl = safeUrl(task.repo_url);
  renderPanel($("#project-body"), "project", { project, task }, () => {
    return `
      <dl class="kv">
        <dt>Repository</dt>
        <dd>${repoUrl ? `<a href="${esc(repoUrl)}" target="_blank" rel="noreferrer">${esc(task.repo_url)}</a>` : task.has_repo ? "local only" : "not set"}</dd>
        <dt>Current tag</dt>
        <dd>${esc(project.current_tag || "none")}</dd>
        <dt>Working PR</dt>
        <dd>${pr.url ? `<a href="${esc(pr.url)}" target="_blank" rel="noreferrer">${pr.number ? `#${esc(pr.number)}` : "open"}</a>` : "none"}</dd>
        <dt>Last release</dt>
        <dd>${previous ? `${esc(previous.version)} · ${timeAgo(previous.published_at)}` : "none"}</dd>
      </dl>
      <div class="item-actions">
        <button class="btn btn-small" data-action="working-pr">Set working PR</button>
        <button class="btn btn-small" data-action="new-release">Publish release</button>
      </div>`;
  });
}

// ------------------------------- actions ----------------------------------

document.addEventListener("click", async (event) => {
  const node = event.target.closest("[data-action]");
  if (!node) return;
  const action = node.dataset.action;
  try {
    await handleAction(action, node, event);
  } catch (error) {
    flashError(error);
  }
});

async function handleAction(action, node, event) {
  switch (action) {
    case "room-list":
      event.preventDefault();
      showRoomList();
      break;
    case "enter-saved-room":
      await tryEnter(node.dataset.room);
      break;
    case "private-conversation":
      await openPrivateConversation(Number(node.dataset.id));
      break;
    case "police-inspect":
      await inspectPolice();
      break;
    case "police-protection":
      await api(apiPath(`/police/participants/${Number(node.dataset.id)}/immunity`), { method: "PUT", body: { enabled: node.dataset.enabled === "true" } });
      await inspectPolice();
      break;
    case "police-restore": {
      const participant = (S.snap?.participants || []).find((p) => p.id === Number(node.dataset.id));
      if (!participant || participant.presence !== "kicked") throw new Error("Participant state changed; refresh and try again.");
      const result = await mutate(`/police/participants/${participant.id}/restore`, { expected_version: participant.version });
      openModal("Participant restored", `<p>Give the participant this new token. The previous token no longer works.</p><textarea id="restore-token" readonly>${esc(result.token)}</textarea><button class="btn btn-small" data-action="copy-secret" data-target="restore-token">Copy token</button>`);
      await refresh();
      await inspectPolice();
      break;
    }
    case "toggle-attention": {
      S.attentionCollapsed = !S.attentionCollapsed;
      localStorage.setItem("bazaar.attentionCollapsed", S.attentionCollapsed ? "1" : "0");
      renderHeader();
      if (!S.attentionCollapsed) {
        $("#attention-panel").scrollIntoView({ behavior: "smooth", block: "start" });
      }
      break;
    }
    case "toggle-history":
      S.historyOpen = !S.historyOpen;
      renderAttention(true);
      break;
    case "older-messages":
      await loadOlderMessages();
      break;
    case "latest-messages":
      await latestMessages();
      break;
    case "send":
      await sendMessage();
      break;
    case "ask-question":
      questionModal();
      break;
    case "ask-meta":
      questionModal({ target: "meta" });
      break;
    case "ask-about": {
      const message = findMessage(node.dataset.id);
      questionModal({ sourceMessageId: Number(node.dataset.id), sourcePreview: message?.body || "" });
      break;
    }
    case "answer-suggestion":
      await answerQuestion(node.dataset.id, suggestionText(node));
      break;
    case "answer-free": {
      const input = $(`#answer-input-${node.dataset.id}`);
      await answerQuestion(node.dataset.id, input?.value || "");
      break;
    }
    case "answer-other": {
      const input = $(`#other-answer-${node.dataset.id}`);
      await answerQuestion(node.dataset.id, input?.value || "");
      break;
    }
    case "delegate-question":
      await delegateQuestion(node.dataset.id);
      break;
    case "withdraw-question":
      await withdrawQuestion(node.dataset.id);
      break;
    case "jump-message": {
      const target = document.getElementById(`msg-${node.dataset.id}`);
      if (!target) {
        toast("That message is outside the loaded window. Older history stays in the room database.", "error");
        return;
      }
      target.scrollIntoView({ behavior: "smooth", block: "center" });
      target.classList.remove("flash");
      void target.offsetWidth;
      target.classList.add("flash");
      break;
    }
    case "idea":
      await ideaAction(node.dataset.id, node.dataset.op);
      break;
    case "new-idea":
      modalIdea();
      break;
    case "new-decision":
      modalDecision();
      break;
    case "new-dispute":
      modalDispute();
      break;
    case "escalate-dispute":
      await mutate(`/disputes/${node.dataset.id}/escalate`, {});
      await refresh();
      toast("Dispute escalated.", "ok");
      break;
    case "verdict-dispute":
      modalVerdict(node.dataset.id);
      break;
    case "revoke-decision":
      await mutate(`/decisions/${node.dataset.id}/revoke`, {});
      await refresh();
      toast("Decision revoked.", "ok");
      break;
    case "resolve-stop":
      await mutate(`/stop-requests/${node.dataset.id}/resolve`, {});
      await refresh();
      toast("Stop request resolved.", "ok");
      break;
    case "stop-oracle":
      modalStopOracle();
      break;
    case "ordinary-oracle":
      modalOrdinaryOracle();
      break;
    case "oracle-resume":
      await mutate(`/oracle/${node.dataset.id}/resolve`, { action: "resume" });
      await refresh();
      toast("Room resumed.", "ok");
      break;
    case "add-agent":
      await openAddAgent();
      break;
    case "open-settings":
      await openSettings();
      break;
    case "close-drawer":
      closeDrawer();
      break;
    case "close-modal":
      closeModal();
      break;
    case "copy-secret": {
      const source = document.getElementById(node.dataset.target);
      if (source) {
        try {
          if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
          await navigator.clipboard.writeText(source.value ?? source.textContent);
          toast("Copied.", "ok");
        } catch {
          source.focus();
          source.select();
          toast("Clipboard unavailable. Text selected; copy it manually.");
        }
      }
      break;
    }
    case "logout":
      await logout();
      break;
    case "managed-delete":
      if (!confirm("Remove this agent? Its runtime will stop and credentials will be revoked. Its history and configuration will be preserved.")) break;
      await api(apiPath(`/managed-agents/${node.dataset.id}`), { method: "DELETE" });
      await refresh();
      if (S.agentData && $("#drawer-root")?.innerHTML) await openSettings();
      toast("Agent removed.", "ok");
      break;
    case "managed-stop":
      await mutate(`/managed-agents/${node.dataset.id}/stop`, {});
      await refresh();
      toast("Agent stopped.", "ok");
      break;
    case "managed-pause": {
      const paused = node.dataset.paused === "1";
      await api(apiPath(`/managed-agents/${node.dataset.id}`), {
        method: "PUT",
        body: { runtime_paused: !paused, expected_version: Number(node.dataset.version) || null },
      });
      await refresh();
      if (S.agentData && $("#drawer-root")?.innerHTML) await openSettings();
      break;
    }
    case "managed-restart":
      await mutate(`/managed-agents/${node.dataset.id}/restart`, {});
      await refresh();
      toast("Agent restarting.", "ok");
      break;
    case "runtime":
      await runtimeAction(node.dataset.role, node.dataset.op);
      break;
    case "runtime-pause": {
      const config = S.snap?.management?.builtin_runtime?.find((c) => c.role === node.dataset.role)
        || S.agentData?.configs?.find((c) => c.role === node.dataset.role);
      if (!config) throw new Error("Agent configuration unavailable. Refresh and try again.");
      await api(apiPath(`/agents/${encodeURIComponent(config.role)}`), { method: "PUT", body: { runtime_paused: !config.runtime_paused, expected_version: config.version } });
      await refresh();
      if (S.agentData && $("#drawer-root")?.innerHTML) await openSettings();
      break;
    }
    case "room-control":
      await roomControl(node.dataset.op);
      break;
    case "working-pr":
      modalWorkingPR();
      break;
    case "new-release":
      modalRelease();
      break;
    default:
      break;
  }
}

function suggestionText(node) {
  const question = findQuestion(node.dataset.id);
  if (!question) return "";
  const index = Number(node.dataset.index);
  return (question.suggested_answers || [])[index] || "";
}

async function sendMessage() {
  const input = $("#composer-body");
  const body = input.value.trim();
  if (!body) return;
  await mutate("/messages", { body });
  input.value = "";
  await refresh();
}

async function answerQuestion(id, body) {
  const text = String(body || "").trim();
  if (!text) {
    toast("An answer cannot be empty.", "error");
    return;
  }
  const question = findQuestion(id);
  await mutate(`/questions/${id}/answer`, {
    body: text,
    expected_version: question?.version ?? null,
  });
  toast("Answered. The room will see it.", "ok");
  await refresh();
}

async function delegateQuestion(id) {
  const question = findQuestion(id);
  await mutate(`/questions/${id}/delegate`, { expected_version: question?.version ?? null });
  toast("Delegated to meta.", "ok");
  await refresh();
}

async function withdrawQuestion(id) {
  const question = findQuestion(id);
  await mutate(`/questions/${id}/withdraw`, { expected_version: question?.version ?? null });
  toast("Question withdrawn.", "ok");
  await refresh();
}

async function ideaAction(id, operation) {
  const idea = (S.snap.ideas || []).find((i) => Number(i.id) === Number(id));
  await mutate(`/ideas/${id}/${operation}`, { expected_version: idea?.version ?? null });
  await refresh();
}

async function logout() {
  try {
    await api(apiPath("/logout"), { method: "POST" });
  } catch {
    /* A dead session should still let the human back to the sign-in screen. */
  }
  clearBazaarStorage("room");
  showWelcome();
}

// ------------------------------- forms ------------------------------------

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  event.preventDefault();
  try {
    if (form.id === "private-message-form") await submitPrivateMessage(form);
    else if (form.id === "enter-form") await submitEnter(form);
    else if (form.id === "create-form") await submitCreate(form);
    else if (form.id === "question-form") await submitQuestion(form);
    else if (form.id === "stop-oracle-form") await submitStopOracle(form);
    else if (form.id === "ordinary-oracle-form") await submitOrdinaryOracle(form);
    else if (form.id === "idea-form") await submitIdea(form);
    else if (form.id === "decision-form") await submitDecision(form);
    else if (form.id === "dispute-form") await submitDispute(form);
    else if (form.id === "verdict-form") await submitVerdict(form);
    else if (form.id === "release-form") await submitRelease(form);
    else if (form.id === "working-pr-form") await submitWorkingPR(form);
    else if (form.id === "managed-agent-form") await submitManagedAgent(form);
    else if (form.classList.contains("managed-interval-form")) await submitManagedInterval(form);
    else if (form.id === "room-settings-form") await submitRoomSettings(form);
    else if (form.dataset.agentRole) await submitAgentConfig(form);
  } catch (error) {
    flashError(error);
  }
});

async function submitEnter(form) {
  const data = new FormData(form);
  const room = String(data.get("room") || "").trim();
  const ownerKey = String(data.get("owner_key") || "").trim();
  if (!room || !ownerKey) return;
  const response = await api(`/api/rooms/${encodeURIComponent(room)}/login`, {
    method: "POST",
    body: { owner_key: ownerKey },
  });
  S.room = room;
  S.session = response;
  rememberRoom(room, response.task?.title);
  const keyField = form.querySelector?.('[name="owner_key"]');
  if (keyField) keyField.value = "";
  localStorage.setItem("bazaar.room", room);
  const url = new URL(location.href);
  url.searchParams.set("room", room);
  history.replaceState(null, "", url);
  showApp();
  await refresh();
}

async function submitCreate(form) {
  const data = new FormData(form);
  const payload = {
    title: String(data.get("title") || "").trim(),
    description: String(data.get("description") || ""),
    repo_path: String(data.get("repo_path") || "").trim() || null,
    repo_url: String(data.get("repo_url") || "").trim() || null,
    communication_language: String(data.get("communication_language") || "en"),
    owner_name: String(data.get("owner_name") || "Owner").trim() || "Owner",
  };
  const created = await api("/api/rooms", { method: "POST", body: payload });
  try {
    const response = await api(`/api/rooms/${encodeURIComponent(created.task.id)}/login`, {
      method: "POST",
      body: { owner_key: created.owner_key },
    });
    S.room = created.task.id;
    S.session = response;
    rememberRoom(S.room, response.task?.title || created.task.title);
    localStorage.setItem("bazaar.room", S.room);
    const url = new URL(location.href);
    url.searchParams.set("room", S.room);
    history.replaceState(null, "", url);
    showApp();
    await refresh();
  } catch (error) {
    flashError(error);
  } finally {
    modalSecrets(created);
  }
}

async function submitQuestion(form) {
  const data = new FormData(form);
  const target = String(data.get("target_type") || "human");
  const suggestions = String(data.get("suggestions") || "")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .slice(0, 8);
  const sourceRaw = String(data.get("source_message_id") || "").trim();
  const body = {
    body: String(data.get("body") || "").trim(),
    target_type: target,
    blocking: target === "human" && data.get("blocking") === "on",
    reason: String(data.get("reason") || "").trim(),
    suggested_answers: suggestions,
    source_message_id: sourceRaw ? Number(sourceRaw) : null,
  };
  await mutate("/questions", body);
  closeModal();
  toast("Question opened.", "ok");
  await refresh();
}

async function submitStopOracle(form) {
  const data = new FormData(form);
  await mutate("/oracle", { question: String(data.get("question") || "") });
  closeModal();
  toast("Oracle requested. The room is suspended.", "ok");
  await refresh();
}

async function submitOrdinaryOracle(form) {
  const data = new FormData(form);
  await mutate("/oracle/ordinary", { question: String(data.get("question") || "") });
  closeModal();
  toast("Oracle consulted.", "ok");
  await refresh();
}

async function submitIdea(form) {
  const data = new FormData(form);
  await mutate("/ideas", {
    title: String(data.get("title") || "").trim(),
    body: String(data.get("body") || ""),
    priority: Number(data.get("priority") || 0),
  });
  closeModal();
  await refresh();
}

async function submitDecision(form) {
  const data = new FormData(form);
  await mutate("/decisions", { body: String(data.get("body") || "").trim() });
  closeModal();
  await refresh();
}

async function submitDispute(form) {
  const data = new FormData(form);
  await mutate("/disputes", {
    subject: String(data.get("subject") || "").trim(),
    body: String(data.get("body") || ""),
  });
  closeModal();
  await refresh();
}

async function submitVerdict(form) {
  const data = new FormData(form);
  const id = String(data.get("dispute_id") || "");
  const dispute = (S.snap.open_disputes || []).find((d) => Number(d.id) === Number(id));
  await mutate(`/disputes/${id}/verdict`, {
    verdict: String(data.get("verdict") || "").trim(),
    expected_version: dispute?.version ?? null,
  });
  closeModal();
  await refresh();
}

async function submitRelease(form) {
  const data = new FormData(form);
  await mutate("/releases", {
    summary: String(data.get("summary") || "").trim(),
    pr_url: String(data.get("pr_url") || "").trim() || null,
  });
  closeModal();
  toast("Release published.", "ok");
  await refresh();
}

async function submitWorkingPR(form) {
  const data = new FormData(form);
  const numberRaw = String(data.get("number") || "").trim();
  await mutate("/working-pr", {
    url: String(data.get("url") || "").trim(),
    number: numberRaw ? Number(numberRaw) : null,
  });
  closeModal();
  await refresh();
}

async function submitManagedAgent(form) {
  const data = new FormData(form);
  await mutate("/managed-agents", {
    name: String(data.get("name") || "").trim(),
    role: String(data.get("role") || "reviewer").trim(),
    profile_id: String(data.get("profile_id") || "") || null,
    prompt: String(data.get("prompt") || "").trim(),
    temperature: Number(data.get("temperature") || 0.4),
  });
  closeDrawer();
  toast("Agent launched.", "ok");
  await refresh();
}

async function submitManagedInterval(form) {
  const id = form.dataset.id;
  const version = Number(form.dataset.version) || null;
  const val = form.elements["interval"].value;
  const interval = val === "" ? null : Number(val);
  await api(apiPath(`/managed-agents/${id}`), {
    method: "PUT",
    body: { runtime_interval_seconds: interval, expected_version: version },
  });
  toast("Interval saved.", "ok");
  await refresh();
  await openSettings();
}

async function submitRoomSettings(form) {
  const data = new FormData(form);
  const payload = {
    title: String(data.get("title") || "").trim(),
    description: String(data.get("description") || ""),
    communication_language: String(data.get("communication_language") || "ru"),
    repo_path: String(data.get("repo_path") || "").trim(),
    repo_url: String(data.get("repo_url") || "").trim(),
  };
  await api(apiPath("/settings"), { method: "PUT", body: payload });
  toast("Room settings saved.", "ok");
  await refresh();
  await openSettings();
}

async function submitAgentConfig(form) {
  const role = form.dataset.agentRole;
  const data = new FormData(form);
  const payload = {
    enabled: data.get("enabled") === "on",
    profile_id: String(data.get("profile_id") || "") || null,
    model: String(data.get("model") || "").trim(),
    base_url: String(data.get("base_url") || "").trim(),
    api_key_env: String(data.get("api_key_env") || "").trim(),
    temperature: Number(data.get("temperature") || 0),
    ...(data.has("runtime_interval_seconds") ? { runtime_interval_seconds: data.get("runtime_interval_seconds") === "" ? null : Number(data.get("runtime_interval_seconds")) } : {}),
    prompt: String(data.get("prompt") || ""),
    expected_version: Number(data.get("expected_version") || 0) || null,
  };
  await api(apiPath(`/agents/${role}`), { method: "PUT", body: payload });
  toast(`${role} configuration saved.`, "ok");
  await refresh();
  await openSettings();
}

async function runtimeAction(role, operation) {
  await mutate(`/agents/${role}/runtime`, { action: operation });
  toast(`${role}: ${operation}.`, "ok");
  await refresh();
}

async function roomControl(operation) {
  await mutate(`/${operation}`, {});
  toast(`Room ${operation}.`, "ok");
  await refresh();
  await openSettings();
}

// ------------------------------- modals -----------------------------------

async function openPrivateConversation(participantId) {
  const participant = (S.snap?.participants || []).find((p) => p.id === participantId && p.type !== "human");
  if (!participant) throw new Error("Participant not found");
  const room = S.room;
  const data = await api(apiPath(`/private-conversations/${participantId}/messages`));
  if (room !== S.room) return;
  const note = participant.role === "upstart"
    ? "Upstart is deterministic and does not automatically reply to private messages."
    : "Only you and this participant can access this conversation. Replies are not guaranteed.";
  openModal(`Private chat · ${participant.name}`, `
    <p class="muted">${esc(note)}</p>
    <div>${data.messages.map((m) => `<article class="message"><div class="message-head">${m.sender_id === S.session.participant.id ? "You" : esc(participant.name)} · ${esc(clock(m.created_at))} · #${Number(m.id)}</div><div class="message-body">${esc(m.body)}</div></article>`).join("") || '<p class="muted">No private messages yet.</p>'}</div>
    <form id="private-message-form" data-participant-id="${participantId}">
      <label class="field"><span>Private message</span><textarea name="body" required maxlength="20000"></textarea></label>
      <button class="btn btn-accent" type="submit">Send privately</button>
      <button class="btn" type="button" data-action="private-conversation" data-id="${participantId}">Refresh</button>
    </form>`);
}

async function submitPrivateMessage(form) {
  const id = Number(form.dataset.participantId);
  const body = String(new FormData(form).get("body") || "").trim();
  if (!body) return;
  await api(apiPath(`/private-conversations/${id}/messages`), { method: "POST", body: { body } });
  await openPrivateConversation(id);
}

function openModal(title, body, footer = "") {
  const root = $("#modal-root");
  root.innerHTML = `
    <div class="modal-wrap">
      <div class="modal" role="dialog" aria-modal="true" aria-label="${esc(title)}" data-stop-close="1">
        <div class="modal-head">
          <h2>${esc(title)}</h2>
          <button class="btn btn-small btn-ghost" data-action="close-modal">Close</button>
        </div>
        <div class="modal-body">${body}</div>
        ${footer ? `<div class="modal-foot">${footer}</div>` : ""}
      </div>
    </div>`;
  setTimeout(() => {
    const field = root.querySelector("input, textarea, select");
    if (field) field.focus();
  }, 30);
}

function closeModal() {
  const root = $("#modal-root");
  if (root) root.innerHTML = "";
}

document.addEventListener("click", (event) => {
  const wrap = event.target.closest(".modal-wrap");
  if (wrap && !event.target.closest(".modal")) {
    closeModal();
    return;
  }
  const backdrop = event.target.closest(".drawer-backdrop");
  if (backdrop) closeDrawer();
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeModal();
    closeDrawer();
  }
  const composer = event.target;
  if (composer?.id === "composer-body" && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendMessage().catch(flashError);
  }
});

function modalSecrets(created) {
  const url = new URL(location.href);
  url.search = "";
  url.hash = "";
  url.searchParams.set("room", created.task.id);
  const loginUrl = url.href;
  const credentials = { room_id: created.task.id, owner_key: created.owner_key, task_key: created.task_key, room_url: loginUrl };
  const json = JSON.stringify(credentials, null, 2);
  const text = `Room ID: ${created.task.id}\nOwner key: ${created.owner_key}\nTask key: ${created.task_key}\nRoom URL: ${loginUrl}`;
  openModal(
    "Room created — keep these keys",
    `
    <p class="muted" style="margin-top:0">These secrets are shown once. The owner key signs you in from a browser. The task key is for agents joining through MCP or the terminal.</p>
    <label class="field"><span>All credentials (JSON)</span><textarea class="secret" id="secret-json" readonly rows="6">${esc(json)}</textarea></label>
    <div class="item-actions"><button class="btn btn-small" data-action="copy-secret" data-target="secret-json">Copy JSON</button></div>
    <label class="field"><span>All credentials (plain text)</span><textarea class="secret" id="secret-text" readonly rows="4">${esc(text)}</textarea></label>
    <div class="item-actions"><button class="btn btn-small" data-action="copy-secret" data-target="secret-text">Copy plain text</button></div>
    <label class="field"><span>Room ID</span><div class="secret">${esc(created.task.id)}</div></label>
    <label class="field"><span>Owner key</span><textarea class="secret" id="secret-owner" readonly rows="1">${esc(created.owner_key)}</textarea></label>
    <div class="item-actions" style="margin:-2px 0 12px"><button class="btn btn-small" data-action="copy-secret" data-target="secret-owner">Copy owner key</button></div>
    <label class="field"><span>Task key (for agents)</span><textarea class="secret" id="secret-task" readonly rows="1">${esc(created.task_key)}</textarea></label>
    <div class="item-actions" style="margin:-2px 0 12px"><button class="btn btn-small" data-action="copy-secret" data-target="secret-task">Copy task key</button></div>
    <label class="field"><span>Room URL</span><textarea class="secret" id="secret-url" readonly rows="1">${esc(loginUrl)}</textarea></label>
    <div class="item-actions"><button class="btn btn-small" data-action="copy-secret" data-target="secret-url">Copy URL</button></div>
    <p class="faint" style="font-size:11px;margin-bottom:0">The meta and coder start automatically when their model profile is configured.</p>`,
    '<button class="btn btn-accent" data-action="close-modal">Enter the bazaar</button>',
  );
}

function questionModal(options = {}) {
  const target = options.target || "human";
  const source = options.sourceMessageId || "";
  const preview = options.sourcePreview
    ? `<div class="attention-reason">About: ${esc(options.sourcePreview.slice(0, 400))}</div>`
    : "";
  openModal(
    "Ask a question",
    `
    <form id="question-form">
      <input type="hidden" name="source_message_id" value="${esc(source)}">
      ${preview}
      <label class="field"><span>Question</span><textarea name="body" required maxlength="20000" placeholder="What exactly do you need?"></textarea></label>
      <div class="field-row">
        <label class="field"><span>Address to</span>
          <select name="target_type">
            <option value="human" ${target === "human" ? "selected" : ""}>The human (inbox)</option>
            <option value="meta" ${target === "meta" ? "selected" : ""}>Meta</option>
            <option value="any" ${target === "any" ? "selected" : ""}>Anyone</option>
          </select>
        </label>
        <label class="field"><span>Short reason (optional)</span><input name="reason" maxlength="2000" placeholder="Why this matters"></label>
      </div>
      <label class="check" style="margin-bottom:10px"><input type="checkbox" name="blocking"> Blocking — dependent work waits, the room does not</label>
      <label class="field"><span>Suggested answers (one per line, optional)</span><textarea name="suggestions" placeholder="Yes, use the existing schema&#10;No, start over"></textarea></label>
    </form>`,
    '<button class="btn" data-action="close-modal">Cancel</button><button class="btn btn-accent" type="submit" form="question-form">Ask</button>',
  );
}

function modalStopOracle() {
  openModal(
    "Stop & Ask Oracle",
    `
    <form id="stop-oracle-form">
      <div class="attention-reason" style="margin-bottom:12px">This suspends all room work. The oracle receives a deterministic production-code context and advises. Only the human can resume work afterwards.</div>
      <label class="field"><span>What should the oracle decide?</span><textarea name="question" required maxlength="20000" placeholder="Describe the fork or the risk precisely."></textarea></label>
    </form>`,
    '<button class="btn btn-danger" type="submit" form="stop-oracle-form">Suspend room and ask</button>',
  );
}

function modalOrdinaryOracle() {
  openModal(
    "Consult the oracle",
    `
    <form id="ordinary-oracle-form">
      <p class="muted" style="margin-top:0">An ordinary consultation does not suspend the room. The oracle receives the configured production-code context and reports back.</p>
      <label class="field"><span>Question</span><textarea name="question" required maxlength="20000" placeholder="Ask for advice, a review, or an architectural check."></textarea></label>
    </form>`,
    '<button class="btn btn-accent" type="submit" form="ordinary-oracle-form">Ask oracle</button>',
  );
}

function modalIdea() {
  openModal(
    "Propose an idea",
    `
    <form id="idea-form">
      <label class="field"><span>Title</span><input name="title" required maxlength="240" placeholder="Short, actionable"></label>
      <label class="field"><span>Context</span><textarea name="body" placeholder="Why, for whom, what changes."></textarea></label>
      <label class="field"><span>Priority</span><input name="priority" type="number" min="0" max="5" value="0"></label>
    </form>`,
    '<button class="btn btn-accent" type="submit" form="idea-form">Add idea</button>',
  );
}

function modalDecision() {
  openModal(
    "Record a decision",
    `<form id="decision-form"><label class="field"><span>Decision</span><textarea name="body" required maxlength="20000" placeholder="What is now true, and why."></textarea></label></form>`,
    '<button class="btn btn-accent" type="submit" form="decision-form">Record</button>',
  );
}

function modalDispute() {
  openModal(
    "Open a dispute",
    `
    <form id="dispute-form">
      <label class="field"><span>Subject</span><input name="subject" required maxlength="240" placeholder="The contested point"></label>
      <label class="field"><span>Positions</span><textarea name="body" placeholder="What are the competing views?"></textarea></label>
    </form>`,
    '<button class="btn btn-accent" type="submit" form="dispute-form">Open dispute</button>',
  );
}

function modalVerdict(disputeId) {
  const dispute = (S.snap.open_disputes || []).find((d) => Number(d.id) === Number(disputeId));
  openModal(
    "Issue a verdict",
    `
    <form id="verdict-form">
      <input type="hidden" name="dispute_id" value="${esc(disputeId)}">
      <div class="attention-reason">${esc(dispute?.subject || "")}<br>${esc(dispute?.body || "")}</div>
      <label class="field"><span>Verdict</span><textarea name="verdict" required maxlength="20000" placeholder="The ruling and its reasoning."></textarea></label>
    </form>`,
    '<button class="btn btn-accent" type="submit" form="verdict-form">Issue verdict</button>',
  );
}

function modalRelease() {
  openModal(
    "Publish a release",
    `
    <form id="release-form">
      <p class="muted" style="margin-top:0">Releases are Git tags. The coder normally publishes them; the human may record the same intent here.</p>
      <label class="field"><span>Summary</span><textarea name="summary" required maxlength="20000" placeholder="What changed since the last tag."></textarea></label>
      <label class="field"><span>Pull request URL (optional)</span><input name="pr_url" placeholder="https://github.com/…"></label>
    </form>`,
    '<button class="btn btn-accent" type="submit" form="release-form">Publish</button>',
  );
}

function modalWorkingPR() {
  const pr = S.snap.project?.working_pr || {};
  openModal(
    "Set working pull request",
    `
    <form id="working-pr-form">
      <label class="field"><span>Pull request URL</span><input name="url" required maxlength="1000" value="${esc(pr.url || "")}" placeholder="https://github.com/…"></label>
      <label class="field"><span>Number (optional)</span><input name="number" type="number" min="1" value="${esc(pr.number || "")}"></label>
    </form>`,
    '<button class="btn btn-accent" type="submit" form="working-pr-form">Save</button>',
  );
}

// ------------------------------- drawers ----------------------------------

function openDrawer(title, body) {
  const root = $("#drawer-root");
  root.innerHTML = `
    <div class="drawer-backdrop"></div>
    <aside class="drawer" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="drawer-head">
        <h2>${esc(title)}</h2>
        <button class="btn btn-small btn-ghost" data-action="close-drawer">Close</button>
      </div>
      <div class="drawer-body">${body}</div>
    </aside>`;
}

function closeDrawer() {
  const root = $("#drawer-root");
  if (root) root.innerHTML = "";
}

async function loadAgentData() {
  if (S.agentData) return S.agentData;
  S.agentData = await api(apiPath("/agents"));
  return S.agentData;
}

async function openAddAgent() {
  openDrawer("Add Agent", '<div class="empty">Loading profiles…</div>');
  try {
    const data = await loadAgentData();
    const profiles = data.profiles || [];
    if (!profiles.length) {
      openDrawer(
        "Add Agent",
        `<div class="attention-reason">No model profiles are configured. Add a profile to <span class="mono">config.yaml</span> and restart the server. The room is preserved; nothing loops.</div>
         <pre class="secret" style="white-space:pre-wrap">model_profiles:\n  - id: local\n    label: Local model\n    model: your-model\n    base_url: http://127.0.0.1:11434/v1\n    api_key_env: LOCAL_MODEL_KEY</pre>`,
      );
      return;
    }
    const defaultPrompt = (data.prompts && data.prompts.external) || `You are an external agent in the bazaar mesh room "${S.snap?.task?.title || ""}". Read the room with get_snapshot, contribute where you are strongest, and ask the human only when truly blocked. Use the room language.`;
    openDrawer(
      "Add Agent",
      `
      <form id="managed-agent-form">
        <p class="muted" style="margin-top:0">The agent runs as a local process under the same runtime as the terminal agents. You can stop and restart it from the room.</p>
        <div class="field-row">
          <label class="field"><span>Name</span><input name="name" required maxlength="120" placeholder="reviewer-2"></label>
          <label class="field"><span>Role</span><input name="role" required maxlength="120" value="reviewer" placeholder="e.g. security reviewer"></label>
        </div>
        <div class="field-row">
          <label class="field"><span>Model profile</span>
            <select name="profile_id">${profiles.map((p) => `<option value="${esc(p.id)}">${esc(p.label)} · ${esc(p.model)}${p.configured ? "" : " (no key)"}</option>`).join("")}</select>
          </label>
          <label class="field"><span>Temperature</span><input name="temperature" type="number" min="0" max="2" step="0.1" value="0.4"></label>
        </div>
        <label class="field"><span>Prompt</span><textarea name="prompt" required maxlength="50000" style="min-height:220px">${esc(defaultPrompt)}</textarea></label>
      </form>`,
      );
    const drawer = $("#drawer-root .drawer");
    if (drawer) {
      drawer.insertAdjacentHTML(
        "beforeend",
        '<div class="drawer-foot"><button class="btn" data-action="close-drawer">Cancel</button><button class="btn btn-accent" type="submit" form="managed-agent-form">Launch agent</button></div>',
      );
    }
  } catch (error) {
    openDrawer("Add Agent", `<div class="attention-reason">${esc(error.message)}</div>`);
  }
}

async function openSettings() {
  openDrawer("Settings & Agents", '<div class="empty">Loading…</div>');
  try {
    S.agentData = await api(apiPath("/agents"));
    renderSettings();
  } catch (error) {
    openDrawer("Settings & Agents", `<div class="attention-reason">${esc(error.message)}</div>`);
  }
}

function renderSettings() {
  const task = S.snap.task;
  const data = S.agentData;
  const profiles = data.profiles || [];
  const managed = S.snap.management?.managed_agents || [];
  const runtime = S.snap.runtimes || {};
  const profileOptions = (selected) =>
    [
      '<option value="">manual / unset</option>',
      ...profiles.map(
        (p) =>
          `<option value="${esc(p.id)}" ${p.id === selected ? "selected" : ""}>${esc(p.label)} · ${esc(p.model)}${p.configured ? "" : " (no key)"}</option>`,
      ),
    ].join("");

  const runtimeBlock = ["meta", "coder"]
    .map((role) => {
      const status = runtime[role]?.status || "unknown";
      const config = (data.configs || []).find((c) => c.role === role);
      return `
      <div class="item">
        <div class="item-head">
          <div class="item-title">${esc(role)}</div>
          <span class="mini-tag ${status === "idle" || status === "thinking" || status === "working" ? "ok" : status.includes("config") || status.includes("waiting") ? "warn" : ""}">${esc(status.replaceAll("_", " "))}</span>
        </div>
        <div class="item-meta">${esc(runtime[role]?.detail || "No runtime detail.")}</div>
        <div class="item-actions">
          ${config ? `<button class="btn btn-small" data-action="runtime-pause" data-role="${role}">${config.runtime_paused ? "Run" : "Pause"}</button>` : ""}
        </div>
      </div>`;
    })
    .join("");

  const agentForms = (data.configs || [])
    .map(
      (config) => `
      <form data-agent-role="${esc(config.role)}" class="panel" style="margin-bottom:12px">
        <div class="panel-head"><h2>${esc(config.role)}</h2><span class="badge">v${config.version}</span></div>
        <div class="panel-body">
          <input type="hidden" name="expected_version" value="${config.version}">
          <label class="check" style="margin-bottom:10px"><input type="checkbox" name="enabled" ${config.enabled ? "checked" : ""}> Enabled</label>
          <label class="field"><span>Model profile</span><select name="profile_id">${profileOptions(config.profile_id)}</select></label>
          <div class="field-row">
            <label class="field"><span>Model</span><input name="model" value="${esc(config.model)}"></label>
            <label class="field"><span>Temperature</span><input name="temperature" type="number" min="0" max="2" step="0.1" value="${esc(config.temperature)}"></label>
          </div>
          <label class="field"><span>Base URL</span><input name="base_url" value="${esc(config.base_url)}"></label>
          <div class="field-row">
            <label class="field"><span>API key env var</span><input name="api_key_env" value="${esc(config.api_key_env)}"></label>
            <label class="field"><span>Credential status</span><input value="${profiles.find((p) => p.id === config.profile_id)?.configured ? "key visible to server" : "check environment"}" disabled></label>
          </div>
          ${config.role !== "oracle" ? `<label class="field"><span>Runtime interval in seconds (blank = server default)</span><input name="runtime_interval_seconds" type="number" min="0.1" max="3600" step="0.1" value="${esc(config.runtime_interval_seconds ?? "")}"></label>` : ""}
          <label class="field"><span>Prompt</span><textarea name="prompt" style="min-height:200px">${esc(config.prompt)}</textarea></label>
          <button class="btn btn-accent btn-small" type="submit">Save ${esc(config.role)}</button>
        </div>
      </form>`,
    )
    .join("");

  const managedRows = managed.length
    ? managed
        .map(
          (agent) => `
      <div class="item">
        <div class="item-head">
          <div class="item-title">${esc(agent.name)}</div>
          <span class="mini-tag ${agent.status === "running" ? "ok" : agent.status === "failed" ? "warn" : ""}">${esc(agent.status)}</span>
        </div>
        <div class="item-meta">${esc(agent.display_role || agent.role)} · ${esc(agent.profile_id || "profile")} ${agent.pid ? `· pid ${agent.pid}` : ""}</div>
        ${agent.error ? `<div class="runtime error">${esc(agent.error)}</div>` : ""}
        <div class="item-actions">
          <button class="btn btn-small" data-action="managed-pause" data-id="${agent.id}" data-version="${agent.version || 1}" data-paused="${agent.runtime_paused ? "1" : "0"}">${agent.runtime_paused ? "Run" : "Pause"}</button>
          <button class="btn btn-small" data-action="managed-restart" data-id="${agent.id}">Restart</button>
          <button class="btn btn-small btn-danger" data-action="managed-stop" data-id="${agent.id}">Stop</button>
          <button class="btn btn-small btn-danger" data-action="managed-delete" data-id="${agent.id}">Delete</button>
        </div>
        <form class="managed-interval-form" style="display:flex;gap:6px;align-items:center;margin-top:6px" data-id="${agent.id}" data-version="${agent.version || 1}">
          <label style="font-size:12px;white-space:nowrap">Interval (s):</label>
          <input type="number" name="interval" min="0.1" max="3600" step="0.1" value="${esc(agent.runtime_interval_seconds != null ? String(agent.runtime_interval_seconds) : "")}" placeholder="default" style="width:80px;font-size:12px">
          <button class="btn btn-small" type="submit">Set</button>
        </form>
      </div>`,
        )
        .join("")
    : emptyRow("No locally managed external agents.");

  openDrawer(
    "Settings & Agents",
    `
    <form id="room-settings-form" class="panel" style="margin-bottom:12px">
      <div class="panel-head"><h2>Room</h2></div>
      <div class="panel-body">
        <label class="field"><span>Title</span><input name="title" value="${esc(task.title)}" maxlength="240"></label>
        <label class="field"><span>Description</span><textarea name="description">${esc(task.description || "")}</textarea></label>
        <div class="field-row">
          <label class="field"><span>Agent language</span>
            <select name="communication_language">
              <option value="ru" ${task.communication_language === "ru" ? "selected" : ""}>Russian (ru)</option>
              <option value="en" ${task.communication_language === "en" ? "selected" : ""}>English (en)</option>
            </select>
          </label>
        </div>
        <label class="field"><span>Repository path</span><input name="repo_path" value="${esc(S.snap.task.repo_path || "")}" placeholder="/Users/me/work/project"></label>
        <label class="field"><span>Repository URL</span><input name="repo_url" value="${esc(task.repo_url || "")}" placeholder="https://github.com/…"></label>
        <button class="btn btn-accent btn-small" type="submit">Save room</button>
        <div class="divider"></div>
        <div class="section-label">Room control</div>
        <div class="item-actions">
          <button class="btn btn-small" type="button" data-action="room-control" data-op="pause">Pause</button>
          <button class="btn btn-small" type="button" data-action="room-control" data-op="resume">Resume</button>
          <button class="btn btn-small btn-danger" type="button" data-action="room-control" data-op="close">Close</button>
          <button class="btn btn-small" type="button" data-action="room-control" data-op="reopen">Reopen</button>
        </div>
      </div>
    </form>

    <div class="panel" style="margin-bottom:12px">
      <div class="panel-head"><h2>Built-in runtimes</h2></div>
      <div class="panel-body flush">${runtimeBlock}</div>
    </div>

    <div class="section-label">Built-in agent configuration</div>
    ${agentForms}

    <div class="panel">
      <div class="panel-head"><h2>Locally managed agents</h2></div>
      <div class="panel-body flush">${managedRows}</div>
    </div>
    <p class="faint" style="font-size:11px">Prompts are stored per room. Defaults live in <span class="mono">agents/prompts/</span>. Credentials are never stored; the server reads the named environment variable.</p>`,
  );
}

// ------------------------------- demo helpers -----------------------------

// Expose a tiny read-only surface for debugging from the browser console.
window.bazaar = {
  state: S,
  refresh,
};
// Preserve the old debugging entry point for existing browser integrations.
