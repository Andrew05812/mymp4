// Pure, dependency-free logic for the tg-video Mini App frontend.
// Exported for unit testing with node:test; loaded by index.html.
'use strict';

function defaultState() {
  return {
    query: '',
    type: 'all',       // all | channel | group
    assigned: 'all',   // all | assigned | unassigned
    categoryId: null,  // null or number
    sort: 'title-asc', // title-asc|title-desc|channel-first|group-first|assigned-first|unassigned-first|category
    selected: new Set(),
    mode: 'active', // active | archive
  };
}

function sourceMatchesQuery(src, query) {
  const q = (query || '').trim().toLowerCase();
  if (!q) return true;
  const title = (src.title || '').toLowerCase();
  const id = String(src.id);
  return title.includes(q) || id.includes(q);
}

function sourceMatchesFilters(src, f, cats) {
  if (f.type !== 'all' && src.kind !== f.type) return false;
  if (f.assigned === 'assigned' && src.category_id == null) return false;
  if (f.assigned === 'unassigned' && src.category_id != null) return false;
  if (f.categoryId != null && src.category_id !== f.categoryId) return false;
  if (!sourceMatchesQuery(src, f.query)) return false;
  return true;
}

function sortSources(sources, sort) {
  const arr = sources.slice();
  const catId = (s) => (s.category_id == null ? Number.MAX_SAFE_INTEGER : s.category_id);
  const cmps = {
    'title-asc': (a, b) => String(a.title).localeCompare(String(b.title)),
    'title-desc': (a, b) => String(b.title).localeCompare(String(a.title)),
    'channel-first': (a, b) => rank(a) - rank(b) || String(a.title).localeCompare(String(b.title)),
    'group-first': (a, b) => rank(b) - rank(a) || String(a.title).localeCompare(String(b.title)),
    'assigned-first': (a, b) => assigned(a) - assigned(b) || String(a.title).localeCompare(String(b.title)),
    'unassigned-first': (a, b) => assigned(b) - assigned(a) || String(a.title).localeCompare(String(b.title)),
    'category': (a, b) => catId(a) - catId(b) || String(a.title).localeCompare(String(b.title)),
  };
  const fn = cmps[sort] || cmps['title-asc'];
  function rank(s) { return s.kind === 'channel' ? 0 : 1; }
  function assigned(s) { return s.category_id == null ? 1 : 0; }
  arr.sort(fn);
  return arr;
}

function filterAndSort(sources, f, cats) {
  const filtered = sources.filter((s) => sourceMatchesFilters(s, f, cats || []));
  return sortSources(filtered, f.sort);
}

function toggleSelected(sel, id) {
  const next = new Set(sel);
  if (next.has(id)) next.delete(id); else next.add(id);
  return next;
}

function selectMany(sel, ids, add) {
  const next = new Set(sel);
  if (add) ids.forEach((i) => next.add(i));
  else ids.forEach((i) => next.delete(i));
  return next;
}

function counts(sources) {
  const c = { total: 0, channels: 0, groups: 0, assigned: 0, unassigned: 0 };
  for (const s of sources) {
    c.total++;
    if (s.kind === 'channel') c.channels++; else c.groups++;
    if (s.category_id == null) c.unassigned++; else c.assigned++;
  }
  return c;
}

function splitByMode(sources, mode) {
  // mode 'active' -> not archived; mode 'archive' -> archived
  return (sources || []).filter((s) => (mode === 'archive') ? !!s.archived : !s.archived);
}

function clearSelection(state) {
  // Return a state with an empty selection, preserving filters/sort/mode.
  const next = Object.assign({}, stateFrozen(state), { selected: new Set() });
  return next;
}

function stateFrozen(state) {
  const o = {};
  for (const k of ['query','type','assigned','categoryId','sort','mode']) {
    o[k] = state[k];
  }
  return o;
}

function filterAndSortInMode(sources, f, cats, mode) {
  const inMode = splitByMode(sources, mode || (f && f.mode) || 'active');
  return filterAndSort(inMode, f, cats || []);
}

function visibleSourceIds(sources, f, cats, mode) {
  const inMode = splitByMode(sources, mode || 'active');
  return filterAndSort(inMode, f, cats || []).map((s) => s.id);
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    defaultState, filterAndSort, sortSources, toggleSelected, selectMany, counts,
    sourceMatchesFilters, sourceMatchesQuery, splitByMode, clearSelection, filterAndSortInMode, visibleSourceIds,
  };
}
