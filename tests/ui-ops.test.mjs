import { test } from 'node:test';
import assert from 'node:assert/strict';

// Minimal document stub so the render functions can write innerHTML.
const els = {};
globalThis.api = async () => ({ rules: {} });

function makeEl() {
  return { innerHTML: '', textContent: '', style: {}, dataset: {}, value: '',
    addEventListener: () => {}, querySelectorAll: () => [],
    classList: { toggle: () => {}, add: () => {}, remove: () => {} } };
}
globalThis.document = {
  addEventListener: () => {},
  getElementById: (id) => {
    if (!els[id]) els[id] = makeEl();
    return els[id];
  },
};

const mod = await import('../static/ui-ops.js');
// ui-ops.js is CJS; re-expose through its exports
const u = mod.default || mod;

test('queue render shows counts and actions', () => {
  const data = { counts: { pending: 2, processing: 1, succeeded: 5, retry_wait: 1, dead_letter: 1, cancelled: 0 }, paused: false, items: [{ id: 3, source_id: -100, tg_msg_id: 4, status: 'pending', attempts: 1, last_error: null }] };
  u.tgvRenderQueue(data);
  assert.match(els['ops-queue'].innerHTML, /2/);
  assert.match(els['ops-queue'].innerHTML, /dead-letter/);
  assert.match(els['ops-queue'].innerHTML, /data-retry="3"/);
});

test('history render escapes and lists events', () => {
  const data = { total: 1, items: [{ etype: 'video.delivered', status: 'delivered', ts: 1700000000, source_title: '<Chan>', detail: 'ok' }] };
  u.tgvRenderHistory(data);
  assert.match(els['ops-history'].innerHTML, /video\.delivered/);
  assert.ok(!els['ops-history'].innerHTML.includes('<Chan>'));
});

test('monitor render shows source stats', () => {
  const data = { sources: { active: 4, assigned: 4, archived: 1, paused: 2 }, queue: { pending: 3 }, categories: 2 };
  u.tgvRenderMonitor(data);
  assert.match(els['ops-monitor'].innerHTML, /активные/);
  assert.match(els['ops-monitor'].innerHTML, /категорий/);
});

test('rules editor renders scope selector', async () => {
  const state = { categories: [{ id: 1, name: 'C1' }], sources: [{ id: -100, title: 'Chan' }] };
  u.tgvRenderRules(state);
  assert.match(els['ops-rules'].innerHTML, /Правила обработки/);
  assert.match(els['ops-rules'].innerHTML, /ruleScope/);
  await Promise.resolve();
  assert.match(els['ruleForm'].innerHTML, /Типы контента/);
});
