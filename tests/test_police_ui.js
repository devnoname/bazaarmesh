// Run with: node --test tests/test_police_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function app() {
  const elements = new Map();
  const document = { addEventListener() {}, querySelector(sel) { if (!elements.has(sel)) elements.set(sel, { innerHTML: '' }); return elements.get(sel); }, querySelectorAll() { return []; } };
  const context = vm.createContext({ document, window: {}, URL, URLSearchParams, setTimeout() {}, clearTimeout() {} });
  vm.runInContext(fs.readFileSync('bazaar_mesh/static/app.js', 'utf8'), context);
  return { elements, context, run: code => vm.runInContext(code, context) };
}

test('police inspection escapes warning text and shows protection and restore', async () => {
  const ui = app();
  ui.run(`S.room = 'r'; S.snap = { participants: [{id: 4, name: '<agent>', type: 'external', role: 'external', presence: 'kicked', version: 2}, {id: 5, name: 'police', type: 'builtin', role: 'police'}] }; api = async () => ({ protected_participant_ids: [4], warnings: [{id: 8, participant_id: 4, reason: '<unsafe>', created_at: 'today', resolved_at: null}] });`);
  await ui.run('inspectPolice()');
  const html = ui.elements.get('#police-list').innerHTML;
  assert.match(html, /&lt;agent&gt;/);
  assert.match(html, /&lt;unsafe&gt;/);
  assert.match(html, /Remove protection/);
  assert.match(html, /police-restore/);
  assert.doesNotMatch(html, /police ·/);
});

test('restore uses participant version and displays the replacement token', async () => {
  const ui = app();
  ui.run(`S.snap = { participants: [{id: 4, presence: 'kicked', version: 7}] }; mutate = async (path, body) => { globalThis.sent = {path, body}; return { token: '<secret>' }; }; openModal = (title, html) => { globalThis.modal = html; }; refresh = async () => {}; inspectPolice = async () => {};`);
  await ui.run(`handleAction('police-restore', {dataset: {id: '4'}})`);
  assert.equal(ui.context.sent.path, '/police/participants/4/restore');
  assert.equal(ui.context.sent.body.expected_version, 7);
  assert.match(ui.context.modal, /&lt;secret&gt;/);
});
