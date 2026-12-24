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

// 3.11.1: deep link to a single post by its Telegram number (e.g. №58837).
// Accepts a URL hash ("#post-58837" or "#58837") or a Telegram Mini App
// startapp param ("post-58837" / "58837", also via ?tgWebAppStartParam=).
// Returns the positive integer or null. Pure so it is unit-testable without
// a DOM; ui-posts.js consumes it after the auth gate passes.
function parsePostDeepLink(opts) {
  opts = opts || {};
  var m = String(opts.hash || '').match(/^#(?:post-)?(\d{1,12})$/);
  if (!m) m = String(opts.startParam || '').match(/^(?:post-)?(\d{1,12})$/);
  if (!m && opts.search) {
    var q = String(opts.search).match(/[?&]tgWebAppStartParam=([^&]+)/);
    if (q) {
      var sp;
      try { sp = decodeURIComponent(q[1]); } catch (e) { sp = q[1]; }
      m = String(sp).match(/^(?:post-)?(\d{1,12})$/);
    }
  }
  if (!m) return null;
  var n = Number(m[1]);
  return (isFinite(n) && n > 0) ? n : null;
}

// 3.15.4: external links must OPEN inside the Telegram shell. A plain
// <a target="_blank"> does nothing in the Mini App WebView on many platforms
// (owner: «приватные каналы и группы всё ещё не кликабельны»). Telegram.WebApp
// .openLink is the supported way; window.open is the last-resort fallback.
function tgvOpenLink(url) {
  if (!url) return false;
  try {
    var tg = (typeof window !== 'undefined' && window.Telegram
              && window.Telegram.WebApp) || null;
    if (tg && typeof tg.openLink === 'function') {
      tg.openLink(url, { try_instant_view: false });
      return true;
    }
  } catch (e) { /* fall through to window.open */ }
  try { window.open(url, '_blank', 'noopener'); return true; } catch (e2) {}
  return false;
}
// Delegated: every external t.me anchor is opened through tgvOpenLink
// (works for cards, preview, queue and intake rows alike). 3.15.5: the
// selector ALSO matches plain t.me anchors without data-ext (defense in
// depth — a caption rendered by an older code path must stay clickable).
if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('click', function (ev) {
    try {
      var a = ev.target && ev.target.closest && ev.target.closest(
        'a[data-ext], a[href^="https://t.me/"], a[href^="https://telegram.me/"]');
      if (!a) return;
      var href = a.getAttribute('href') || '';
      if (href.indexOf('https://t.me/') !== 0 &&
          href.indexOf('https://telegram.me/') !== 0) return;
      ev.preventDefault();
      tgvOpenLink(href);
    } catch (e) { /* never break the app on a link click */ }
  }, true);
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    defaultState, filterAndSort, sortSources, toggleSelected, selectMany, counts,
    sourceMatchesFilters, sourceMatchesQuery, splitByMode, clearSelection, filterAndSortInMode, visibleSourceIds, explainError, pruneSelection,
    parsePostDeepLink, tgvOpenLink,
  };
}

// Human explanations for API and network failures (Russian UI, no raw English).
function explainError(msg) {
  const s = String(msg == null ? "" : msg).trim();
  const low = s.toLowerCase();
  if (!low) return "Неизвестная ошибка";
  if (low.indexOf("expired init data") >= 0) {
    return "Сессия Telegram истекла. Откройте Mini App заново из чата с ботом.";
  }
  if (/missing init data|bad signature|no trusted bot tokens|not owner/.test(low)) {
    return "Нет доступа. Откройте Mini App из чата с ботом — вход выполняется автоматически.";
  }
  if (/failed to fetch|networkerror|load failed|network error|fetch failed/.test(low)) {
    return "Нет связи с сервером. Проверьте интернет и повторите.";
  }
  if (/abort|timeout|timed out|не ответил/.test(low)) {
    return "Сервер не отвечает. Повторите попытку.";
  }
  if (low.indexOf("method not allowed") >= 0) return "Это действие здесь недоступно.";
  if (/^not found$/.test(low) || /^http 404$/.test(low)) {
    return "Раздел не найден. Обновите приложение.";
  }
  if (/internal server error|bad gateway|service unavailable|gateway timeout|^http 5/.test(low)) {
    return "Сервер ответил ошибкой. Повторите через минуту.";
  }
  if (/^http 4/.test(low)) return "Запрос отклонён. Обновите приложение.";
  return s;
}

// Keep a selection honest: ids that no longer exist must not stay selected.
function pruneSelection(sel, sources) {
  const alive = new Set((sources || []).map((s) => s.id));
  const next = new Set();
  (sel ? Array.from(sel) : []).forEach((id) => { if (alive.has(id)) next.add(id); });
  return next;
}
