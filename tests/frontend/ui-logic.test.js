'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { defaultState, filterAndSort, counts, toggleSelected, selectMany, explainError, pruneSelection, parsePostDeepLink, tgvOpenLink } = require('../../static/ui-logic.js');

const SRC = [
  { id: -1001, title: 'Alpha News', kind: 'channel', category_id: 1 },
  { id: -1002, title: 'Beta Group', kind: 'group', category_id: null },
  { id: -1003, title: 'Gamma Club', kind: 'group', category_id: 2 },
  { id: -1004, title: 'delta feed', kind: 'channel', category_id: null },
];
const CATS = [{ id: 1 }, { id: 2 }];

test('counts split by kind and assignment', () => {
  assert.deepEqual(counts(SRC), { total: 4, channels: 2, groups: 2, assigned: 2, unassigned: 2 });
});

test('filter channel only', () => {
  const f = { ...defaultState(), type: 'channel' };
  const res = filterAndSort(SRC, f, CATS);
  assert.equal(res.length, 2);
  assert.ok(res.every((s) => s.kind === 'channel'));
});

test('filter group only', () => {
  const f = { ...defaultState(), type: 'group' };
  const res = filterAndSort(SRC, f, CATS);
  assert.equal(res.length, 2);
  assert.ok(res.every((s) => s.kind === 'group'));
});

test('filter assigned only', () => {
  const f = { ...defaultState(), assigned: 'assigned' };
  const res = filterAndSort(SRC, f, CATS);
  assert.equal(res.length, 2);
  assert.ok(res.every((s) => s.category_id != null));
});

test('filter unassigned only', () => {
  const f = { ...defaultState(), assigned: 'unassigned' };
  const res = filterAndSort(SRC, f, CATS);
  assert.equal(res.length, 2);
  assert.ok(res.every((s) => s.category_id == null));
});

test('filter by category', () => {
  const f = { ...defaultState(), categoryId: 2 };
  const res = filterAndSort(SRC, f, CATS);
  assert.deepEqual(res.map((s) => s.id), [-1003]);
});

test('filters combine: unassigned groups', () => {
  const f = { ...defaultState(), type: 'group', assigned: 'unassigned' };
  const res = filterAndSort(SRC, f, CATS);
  assert.deepEqual(res.map((s) => s.id), [-1002]);
});

test('search by name substring case-insensitive', () => {
  const f = { ...defaultState(), query: 'alpha' };
  assert.deepEqual(filterAndSort(SRC, f, CATS).map((s) => s.id), [-1001]);
  const f2 = { ...defaultState(), query: 'DELTA' };
  assert.deepEqual(filterAndSort(SRC, f2, CATS).map((s) => s.id), [-1004]);
});

test('search by id substring', () => {
  const f = { ...defaultState(), query: '1002' };
  assert.deepEqual(filterAndSort(SRC, f, CATS).map((s) => s.id), [-1002]);
});

test('sort title asc', () => {
  const f = { ...defaultState(), sort: 'title-asc' };
  assert.deepEqual(filterAndSort(SRC, f, CATS).map((s) => s.title),
    ['Alpha News', 'Beta Group', 'delta feed', 'Gamma Club']);
});

test('sort channel-first', () => {
  const f = { ...defaultState(), sort: 'channel-first' };
  const res = filterAndSort(SRC, f, CATS);
  assert.equal(res[0].kind, 'channel');
  assert.equal(res[1].kind, 'channel');
});

test('splitByMode separates archived and active', () => {
  const { splitByMode } = require('../../static/ui-logic.js');
  const SRC = [
    { id: -1, title: 'A', kind: 'channel', archived: false },
    { id: -2, title: 'B', kind: 'group', archived: true },
    { id: -3, title: 'C', kind: 'channel', archived: true },
    { id: -4, title: 'D', kind: 'group', archived: false },
  ];
  assert.deepEqual(splitByMode(SRC, 'active').map((s) => s.id), [-1, -4]);
  assert.deepEqual(splitByMode(SRC, 'archive').map((s) => s.id), [-2, -3]);
});

test('clearSelection empties selection but keeps filters', () => {
  const { defaultState, clearSelection } = require('../../static/ui-logic.js');
  let st = defaultState();
  st.query = 'xyz';
  st.selected.add(-1); st.selected.add(-2);
  const next = clearSelection(st);
  assert.equal(next.selected.size, 0);
  assert.equal(next.query, 'xyz');
  assert.ok(next.selected instanceof Set);
});

test('repeated clear and reselect works', () => {
  const { defaultState, toggleSelected, clearSelection } = require('../../static/ui-logic.js');
  let st = defaultState();
  st = { ...st, selected: toggleSelected(st.selected, -1) };
  st = { ...st, selected: toggleSelected(st.selected, -2) };
  assert.equal(st.selected.size, 2);
  st = clearSelection(st);
  assert.equal(st.selected.size, 0);
  // reselect after clear
  st = { ...st, selected: toggleSelected(st.selected, -3) };
  assert.equal(st.selected.size, 1);
});

test('visibleSourceIds respects filters and mode (select-all by filter)', () => {
  const { visibleSourceIds, defaultState } = require('../../static/ui-logic.js');
  const SRC = [
    { id: -1, title: 'Alpha News', kind: 'channel', category_id: 1, archived: false },
    { id: -2, title: 'Beta Group', kind: 'group', category_id: null, archived: false },
    { id: -3, title: 'Gamma', kind: 'channel', category_id: null, archived: true },
  ];
  // active only
  assert.deepEqual(visibleSourceIds(SRC, defaultState(), [], 'active'), [-1, -2]);
  // filter type=channel, active
  const f = { ...defaultState(), type: 'channel' };
  assert.deepEqual(visibleSourceIds(SRC, f, [], 'active'), [-1]);
  // archive mode
  assert.deepEqual(visibleSourceIds(SRC, defaultState(), [], 'archive'), [-3]);
  // hidden (archived) not selected in active mode
  assert.ok(!visibleSourceIds(SRC, defaultState(), [], 'active').includes(-3));
});

test("explainError: network failures are explained in russian", () => {
  assert.equal(explainError("Failed to fetch"), "Нет связи с сервером. Проверьте интернет и повторите.");
  assert.equal(explainError("NetworkError when attempting to fetch resource."),
               "Нет связи с сервером. Проверьте интернет и повторите.");
});

test("explainError: server and auth failures", () => {
  assert.equal(explainError("Internal Server Error"), "Сервер ответил ошибкой. Повторите через минуту.");
  assert.equal(explainError("HTTP 503"), "Сервер ответил ошибкой. Повторите через минуту.");
  assert.equal(explainError("HTTP 404"), "Раздел не найден. Обновите приложение.");
  assert.equal(explainError("expired init data"),
               "Сессия Telegram истекла. Откройте Mini App заново из чата с ботом.");
  assert.equal(explainError("bad signature"),
               "Нет доступа. Откройте Mini App из чата с ботом — вход выполняется автоматически.");
});

test("explainError: keeps domain messages, handles blanks and timeouts", () => {
  assert.equal(explainError("category not found"), "category not found");
  assert.equal(explainError(""), "Неизвестная ошибка");
  assert.equal(explainError(null), "Неизвестная ошибка");
  assert.equal(explainError("AbortError"), "Сервер не отвечает. Повторите попытку.");
});

test("pruneSelection drops ids that left the list", () => {
  const sel = new Set([-1, -2, -3]);
  const next = pruneSelection(sel, [{ id: -1 }, { id: -3 }]);
  assert.deepEqual([...next].sort((a, b) => a - b), [-3, -1]);
  assert.deepEqual([...sel].sort((a, b) => a - b), [-3, -2, -1]);
  assert.equal(pruneSelection(new Set(), SRC).size, 0);
  assert.deepEqual([...pruneSelection(sel, [])], []);
});

// -- 3.11.1 deep link: open one post by its Telegram number -------------------

test("parsePostDeepLink: hash forms", () => {
  assert.equal(parsePostDeepLink({ hash: "#post-58837" }), 58837);
  assert.equal(parsePostDeepLink({ hash: "#58837" }), 58837);
  assert.equal(parsePostDeepLink({ hash: "#post-1" }), 1);
});

test("parsePostDeepLink: startapp param forms", () => {
  assert.equal(parsePostDeepLink({ startParam: "post-58837" }), 58837);
  assert.equal(parsePostDeepLink({ startParam: "58837" }), 58837);
  assert.equal(parsePostDeepLink({ search: "?tgWebAppStartParam=post-58837" }), 58837);
  assert.equal(parsePostDeepLink({ search: "?tgWebAppStartParam=58837&foo=1" }), 58837);
});

test("parsePostDeepLink: hash wins over startParam when both present", () => {
  assert.equal(parsePostDeepLink({ hash: "#post-111", startParam: "222" }), 111);
});

test("parsePostDeepLink: rejects junk, non-numerics and empties", () => {
  assert.equal(parsePostDeepLink({}), null);
  assert.equal(parsePostDeepLink({ hash: "" }), null);
  assert.equal(parsePostDeepLink({ hash: "#post-abc" }), null);
  assert.equal(parsePostDeepLink({ hash: "#post-" }), null);
  assert.equal(parsePostDeepLink({ startParam: "post-" }), null);
  assert.equal(parsePostDeepLink({ startParam: "open_post_58837" }), null);
  assert.equal(parsePostDeepLink({ search: "?tgWebAppStartParam=hello" }), null);
  assert.equal(parsePostDeepLink({ hash: "#post-0" }), null);
  assert.equal(parsePostDeepLink(null), null);
});

test("3.15.4 tgvOpenLink opens links through Telegram.WebApp.openLink", () => {
  assert.equal(typeof tgvOpenLink, "function");
  // no window/Telegram in node: window.open missing -> returns false, never throws
  assert.equal(tgvOpenLink("https://t.me/x/1"), false);
  assert.equal(tgvOpenLink(""), false);
  assert.equal(tgvOpenLink(null), false);
});

test('3.15.5 the delegated handler also catches plain t.me anchors (no data-ext)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-logic.js', 'utf8');
  assert.match(
    src,
    /a\[data-ext\], a\[href\^="https:\/\/t\.me\/"\], a\[href\^="https:\/\/telegram\.me\/"\]/,
    'selector covers caption anchors rendered without data-ext');
});
