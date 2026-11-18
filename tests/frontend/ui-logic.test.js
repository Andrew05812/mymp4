'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { defaultState, filterAndSort, counts, toggleSelected, selectMany } = require('../../static/ui-logic.js');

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
