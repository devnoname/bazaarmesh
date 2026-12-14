// Run with: node --test tests/test_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function app() {
  const listeners = {};
  const elements = new Map();
  const element = () => ({
    innerHTML: '', value: '', dataset: {},
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
    setAttribute() {},
  });
  const document = {
    title: '',
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    querySelector(sel) { if (!elements.has(sel)) elements.set(sel, element()); return elements.get(sel); },
    querySelectorAll() { return []; },
    createElement: element,
  };
  const context = vm.createContext({
    document, window: {}, URL, URLSearchParams,
    location: { search: '', href: 'http://localhost/', origin: 'http://localhost', pathname: '/' },
    history: { replaceState() {} },
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
    FormData: class { constructor(form) { this.form = form; } get(key) { return this.form[key]; } },
  });
  vm.runInContext(fs.readFileSync('bazaar_mesh/static/app.js', 'utf8'), context);
  return { context, listeners, elements, run: (code) => vm.runInContext(code, context) };
}

test('bootstrap initializes welcome without an undefined global binding', async () => {
  const ui = app();
  await ui.listeners.DOMContentLoaded[0]();
  assert.equal(ui.context.document.title, 'bazaar mesh');
});

test('modal content clicks do not close it, backdrop and close button do', async () => {
  const ui = app();
  ui.run('openModal("Title", "Body")');
  const root = ui.elements.get('#modal-root');
  assert.ok(root.innerHTML);
  const content = { closest(selector) { return selector === '.modal-wrap' || selector === '.modal' ? {} : null; } };
  for (const listener of ui.listeners.click) await listener({ target: content });
  assert.ok(root.innerHTML);
  const backdrop = { closest(selector) { return selector === '.modal-wrap' ? {} : null; } };
  for (const listener of ui.listeners.click) await listener({ target: backdrop });
  assert.equal(root.innerHTML, '');
  ui.run('openModal("Title", "Body")');
  const button = { dataset: { action: 'close-modal' }, closest(selector) { return selector === '[data-action]' ? this : selector === '.modal' || selector === '.modal-wrap' ? {} : null; } };
  for (const listener of ui.listeners.click) await listener({ target: button });
  assert.equal(root.innerHTML, '');
});

for (const failure of ['login', 'refresh']) {
  test(`created credentials remain visible after ${failure} failure`, async () => {
    const ui = app();
    ui.run(`
      api = async (path) => {
        if (path === '/api/rooms') return { task: { id: 'room-1' }, owner_key: 'owner-secret', task_key: 'task-secret' };
        if ('${failure}' === 'login') throw new Error('login failed');
        return {};
      };
      showApp = () => {};
      refresh = async () => { showWelcome(); throw new Error('refresh failed'); };
      toast = () => {};
    `);
    await ui.run('submitCreate({ title: "Room" })');
    const html = ui.elements.get('#modal-root').innerHTML;
    assert.match(html, /room-1/);
    assert.match(html, /owner-secret/);
    assert.match(html, /task-secret/);
  });
}

test('work snapshot displays supplied groups and escapes item text', () => {
  const ui = app();
  ui.run(`S.snap = { todo: [{ title: '<script>', body: 'details', status: 'open' }], work: [], vacancies: [{ title: 'Reviewer' }] }; renderWork()`);
  const html = ui.elements.get('#work-list').innerHTML;
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /Reviewer/);
  assert.match(html, /No work items/);
  assert.equal(ui.elements.get('#work-badge').textContent, '2');
});

test('oracle displays daily counts, availability and unknown state', () => {
  const ui = app();
  ui.run(`S.snap = { oracle: { configured: true, daily_remaining: 2, daily_limit: 5 } }; renderOracle()`);
  assert.match(ui.elements.get('#oracle-body').innerHTML, /2 of 5 remaining/);
  ui.run(`S.snap.oracle = { configured: true, available: false, next_available_at: '<tomorrow>' }; renderOracle()`);
  assert.match(ui.elements.get('#oracle-body').innerHTML, /unavailable.*&lt;tomorrow&gt;/);
  ui.run(`S.snap.oracle = { configured: true, available: true }; renderOracle()`);
  assert.match(ui.elements.get('#oracle-body').innerHTML, /Human consultations: unlimited · Agent daily availability: available/);
  ui.run(`S.snap.oracle = { configured: true }; renderOracle()`);
  assert.match(ui.elements.get('#oracle-body').innerHTML, /not reported/);
});

test('room control buttons do not submit the settings form', () => {
  const source = fs.readFileSync('bazaar_mesh/static/app.js', 'utf8');
  const buttons = [...source.matchAll(/<button\b[^>]*data-action="room-control"[^>]*>/g)];
  assert.equal(buttons.length, 4);
  for (const [button] of buttons) assert.match(button, /\btype="button"/);
});

test('credentials include actual room URL and selectable JSON and text copies', () => {
  const ui = app();
  ui.context.location.href = 'https://example.test/base/?old=1#section';
  ui.run(`modalSecrets({ task: { id: 'room & one' }, owner_key: 'owner', task_key: 'task' })`);
  const html = ui.elements.get('#modal-root').innerHTML;
  assert.match(html, /https:\/\/example\.test\/base\/\?room=room\+%26\+one/);
  assert.match(html, /id="secret-json" readonly/);
  assert.match(html, /id="secret-text" readonly/);
  assert.match(html, /Copy JSON/);
  assert.match(html, /Copy plain text/);
});

test('managed agent submits a custom role', async () => {
  const ui = app();
  ui.run(`mutate = async (path, body) => { globalThis.sent = body; }; closeDrawer = () => {}; toast = () => {}; refresh = async () => {};`);
  await ui.run(`submitManagedAgent({ name: 'agent', role: '  security reviewer  ', prompt: 'help' })`);
  assert.equal(ui.context.sent.role, 'security reviewer');
});

test('participants render escaped display role', () => {
  const ui = app();
  ui.run(`S.session = { participant: { role: 'human' } }; S.snap = { participants: [{ id: 1, name: 'Agent', role: 'external', display_role: '<reviewer>', type: 'agent' }] }; renderParticipants()`);
  assert.match(ui.elements.get('#participants-list').innerHTML, /&lt;reviewer&gt;/);
});

test('chat uses reverse chronological cursor pages and bounds the rendered window', async () => {
  const ui = app();
  ui.run(`
    S.room = 'r';
    api = async (path) => {
      const before = Number(new URLSearchParams(path.split('?')[1]).get('before_id'));
      return { messages: Array.from({ length: 50 }, (_, i) => ({ id: before - 50 + i, seq: before - 50 + i, body: String(before - 50 + i) })) };
    };
    mergeLatestMessages(Array.from({ length: 50 }, (_, i) => ({ id: 201 + i, seq: 201 + i })));
    renderMessages();
  `);
  assert.deepEqual(Array.from(ui.run('S.chat.messages.map(m => m.id)')).slice(0, 3), [250, 249, 248]);
  await ui.run('loadOlderMessages()');
  await ui.run('loadOlderMessages()');
  await ui.run('loadOlderMessages()');
  assert.equal(ui.run('S.chat.messages.length'), 150);
  assert.equal(ui.run('S.chat.messages[0].id'), 200);
  assert.equal(ui.run('S.chat.messages[149].id'), 51);
  assert.equal(ui.run('S.chat.away'), true);
  assert.match(ui.elements.get('#messages').innerHTML, /Back to latest/);
  ui.run('mergeLatestMessages([{id: 251, seq: 251}])');
  assert.equal(ui.run('S.chat.messages[0].id'), 200);
});

test('composer precedes messages and pages use an exclusive cursor', async () => {
  const html = fs.readFileSync('bazaar_mesh/static/index.html', 'utf8');
  assert.ok(html.indexOf('class="composer"') < html.indexOf('id="messages"'));
  const ui = app();
  ui.run(`S.room = 'r'; S.chat = { messages: [{id: 10}], hasOlder: true, loading: false, away: false }; api = async path => { globalThis.requested = path; return { messages: [{id: 8}, {id: 9}] }; };`);
  await ui.run('loadOlderMessages()');
  assert.match(ui.context.requested, /limit=50&before_id=10/);
  assert.deepEqual(Array.from(ui.run('S.chat.messages.map(m => m.id)')), [10, 9, 8]);
  assert.equal(ui.run('S.chat.hasOlder'), false);
});

test('chat preserves reading position and shows new message count until returning to latest', async () => {
  const ui = app();
  ui.run(`S.room = 'r'; mergeLatestMessages([{id: 1}, {id: 2}]); renderMessages();`);
  ui.elements.get('#messages').scrollTop = 100;
  ui.run(`mergeLatestMessages([{id: 2}, {id: 3}]); renderMessages();`);
  assert.deepEqual(Array.from(ui.run('S.chat.messages.map(m => m.id)')), [2, 1]);
  assert.match(ui.elements.get('#chat-new-messages').textContent, /1 new message/);
  ui.run(`api = async () => ({messages: [{id: 2}, {id: 3}]});`);
  await ui.run('latestMessages()');
  assert.equal(ui.run('S.chat.pending'), 0);
  assert.deepEqual(Array.from(ui.run('S.chat.messages.map(m => m.id)')), [3, 2]);
});

test('chat page size preference is validated and used for history', async () => {
  const ui = app();
  ui.run(`localStorage.getItem = () => '25'; S.room = 'r'; S.chat = {messages: [{id: 30}], hasOlder: true}; api = async path => { globalThis.requested = path; return {messages: []}; };`);
  await ui.run('loadOlderMessages()');
  assert.match(ui.context.requested, /limit=25&before_id=30/);
  ui.run(`localStorage.getItem = () => '999';`);
  assert.equal(ui.run('chatPageSize()'), 50);
});

test('header reports only the supplied local runtime count, not participant presence', () => {
  const ui = app();
  ui.run(`S.snap = { task: { id: 'r', title: 'Room', state: 'open', latest_seq: 1 }, participants: [{ type: 'external', presence: 'active' }], running_agent_count: 2 }; renderHeader()`);
  assert.equal(ui.elements.get('#running-agents').textContent, '2 running agents');
  ui.run(`S.snap.running_agent_count = 0; renderHeader()`);
  assert.equal(ui.elements.get('#running-agents').textContent, '0 running agents');
  ui.run(`delete S.snap.running_agent_count; renderHeader()`);
  assert.equal(ui.elements.get('#running-agents').textContent, '— running agents');
});

test('saved rooms render escaped metadata without storing owner keys', () => {
  const ui = app();
  ui.run(`
    const store = {};
    localStorage.getItem = (key) => store[key] ?? null;
    localStorage.setItem = (key, value) => { store[key] = value; };
    rememberRoom('room-1', '<Room>');
    renderSavedRooms();
  `);
  const html = ui.elements.get('#saved-rooms').innerHTML;
  assert.match(html, /&lt;Room&gt;/);
  assert.match(html, /data-room="room-1"/);
  assert.doesNotMatch(ui.run('localStorage.getItem("bazaar.rooms")'), /owner_key|task_key/);
});
