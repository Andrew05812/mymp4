// Ops views for tg-video: queue, history, monitoring, backup.
// Loaded by index.html. Fetches the new /api/* endpoints.
'use strict';

var tgv = tgv || {};

function tgvEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; });
}

function tgvFmt(ts) {
  if (!ts) return '—';
  var d = new Date(ts * 1000);
  return d.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function tgvHdr(label) {
  return '<div style="display:flex;align-items:center;gap:8px;margin:14px 0 6px"><b>' +
    tgvEsc(label) + '</b><button class="ghost" style="margin-left:auto" data-oprefresh>⟳</button></div>';
}

// ---- queue ----
function tgvRenderQueue(d) {
  var c = d.counts;
  var cards =
    '<div class="statgrid">' +
    '<div class="stat"><div class="n">' + c.pending + '</div><div class="l">в очереди</div></div>' +
    '<div class="stat"><div class="n">' + c.processing + '</div><div class="l">обработка</div></div>' +
    '<div class="stat"><div class="n">' + c.succeeded + '</div><div class="l">успешно</div></div>' +
    '<div class="stat"><div class="n">' + c.retry_wait + '</div><div class="l">повторы</div></div>' +
    '<div class="stat"><div class="n">' + c.sending + '</div><div class="l">отправка</div></div>' +
    '<div class="stat"><div class="n">' + c.dead_letter + '</div><div class="l">dead-letter</div></div>' +
    '<div class="stat"><div class="n">' + c.unknown + '</div><div class="l">доставка?</div></div>' +
    '<div class="stat"><div class="n">' + c.cancelled + '</div><div class="l">отменено</div></div>' +
    '</div>';
  var paus = d.paused ? '<span class="pill bad"><span class="dot bad"></span>пауза</span>' :
    '<span class="pill ok"><span class="dot ok"></span>активна</span>';
  var rows = d.items.map(function (t) {
    return '<div class="card" style="margin:6px 0">' +
      '<div><b>#' + t.id + '</b> · ' + tgvEsc(t.source_id) + '/' + tgvEsc(t.tg_msg_id) +
      ' <span class="badge cat">' + tgvEsc(t.status) + '</span>' +
      '<span style="float:right;color:var(--hint);font-size:12px">поп. ' + t.attempts + '</span></div>' +
      (t.last_error ? '<div style="color:var(--dest);font-size:12px;margin-top:4px">' + tgvEsc(t.last_error) + '</div>' : '') +
      '<div class="act" style="margin-top:8px">' +
      '<button class="ghost" data-retry="' + t.id + '">повтор</button>' +
      (t.status === 'delivery_unknown'
        ? '<button class="danger" data-verify="' + t.id + '">проверить и повтор</button>'
        : '<button class="ghost" data-cancel="' + t.id + '">отмена</button>') +
      '</div></div>';
  }).join('');
  document.getElementById('ops-queue').innerHTML = tgvHdr('Очередь') + paus + cards +
    '<div class="toolbar"><button class="ghost" data-qpause>' +
    (d.paused ? '▶ продолжить' : '⏸ пауза') + '</button>' +
    '<button class="danger" data-qretryall>повторить ошибки</button></div>' + rows;
}

// ---- history ----
function tgvRenderHistory(d) {
  var rows = d.items.map(function (e) {
    var isBad = e.status === 'error' || /error|failed|dead_letter/.test(e.etype || '');
    var badge = isBad ? 'bad' : 'ok';
    return '<div class="card" style="margin:6px 0;padding:10px">' +
      '<div style="display:flex;gap:8px;align-items:center">' +
      '<span class="pill ' + badge + '"><span class="dot ' + badge + '"></span>' +
      tgvEsc(e.etype) + '</span>' +
      '<span style="color:var(--hint);font-size:12px;margin-left:auto">' + tgvFmt(e.ts) + '</span></div>' +
      (e.source_title ? '<div style="margin-top:6px;font-weight:600">' + tgvEsc(e.source_title) + '</div>' : '') +
      (e.detail ? '<div style="color:var(--hint);font-size:12px;margin-top:2px">' + tgvEsc(e.detail) + '</div>' : '') +
      (e.error ? '<div style="color:var(--dest);font-size:12px">' + tgvEsc(e.error) + '</div>' : '') +
      '</div>';
  }).join('');
  document.getElementById('ops-history').innerHTML =
    tgvHdr('История (' + d.total + ')') +
    (rows ? rows : '<div class="empty">Событий пока нет</div>');
}

// ---- monitoring ----
function tgvRenderMonitor(d) {
  var s = d.sources;
  var b = s.by_status || {};
  var health = s.health || [];
  var badge = function (st) {
    var map = { active: 'ok', quiet: 'ok', paused: 'bad', archived: 'bad',
                access_lost: 'bad', error: 'bad', unknown: 'bad' };
    var cls = map[st] || 'bad';
    return '<span class="pill ' + cls + '"><span class="dot ' + cls + '"></span>' +
      tgvEsc(st) + '</span>';
  };
  var rows = health.map(function (h) {
    return '<div class="card" style="margin:6px 0;padding:10px">' +
      '<div style="display:flex;align-items:center;gap:8px">' +
      '<b style="min-width:0;overflow-wrap:anywhere">' + tgvEsc(h.title) + '</b>' +
      '<span style="margin-left:auto">' + badge(h.status) + '</span></div>' +
      '<div style="color:var(--hint);font-size:12px;margin-top:4px">' +
      'сообщ.24ч: ' + h.messages_24h + ' · видео: ' + h.videos_24h +
      ' · доставок: ' + h.delivered_24h + ' · ошибок: ' + h.errors_24h +
      (h.category ? ' · ' + tgvEsc(h.category) : '') + '</div>' +
      '</div>';
  }).join('');
  document.getElementById('ops-monitor').innerHTML =
    tgvHdr('Мониторинг') +
    '<div class="statgrid">' +
    '<div class="stat"><div class="n">' + (b.active || 0) + '</div><div class="l">активные</div></div>' +
    '<div class="stat"><div class="n">' + (b.paused || 0) + '</div><div class="l">на паузе</div></div>' +
    '<div class="stat"><div class="n">' + (b.archived || 0) + '</div><div class="l">в архиве</div></div>' +
    '<div class="stat"><div class="n">' + (b.access_lost || 0) + '</div><div class="l">нет доступа</div></div>' +
    '<div class="stat"><div class="n">' + d.queue.pending + '</div><div class="l">в очереди</div></div>' +
    '<div class="stat"><div class="n">' + d.categories + '</div><div class="l">категорий</div></div>' +
    '</div>' + (rows || '<div class="empty">Нет источников</div>');
}

// ---- backup ----
function tgvRenderBackup(d) {
  var rows = d.latest ? '<div class="card"><b>Последняя копия</b><br>' +
    '<span style="color:var(--hint);font-size:13px">' + tgvEsc(d.latest.name) + '</span><br>' +
    '<span style="font-size:13px">' + (d.latest.size / 1024).toFixed(0) + ' KB · ' +
    tgvFmt(d.latest.mtime) + '</span><br>целостность: <b>' + tgvEsc(d.last_integrity) +
    '</b></div>' : '<div class="empty">Копий пока нет</div>';
  document.getElementById('ops-backup').innerHTML =
    tgvHdr('Резервные копии (' + d.count + ')') + rows +
    '<div class="card"><b>Каталог</b><br><span style="color:var(--hint);font-size:12px">' +
    tgvEsc(d.backup_dir) + '</span></div>';
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { tgvRenderQueue: tgvRenderQueue, tgvRenderHistory: tgvRenderHistory,
    tgvRenderMonitor: tgvRenderMonitor, tgvRenderBackup: tgvRenderBackup,
    tgvRenderRules: tgvRenderRules };
}

// ---- tab wiring (runs in the Mini App browser) ----
(function initOps() {
  if (typeof api !== 'function') return;
  var nav = document.getElementById('tabnav');
  if (!nav) return;
  var panels = { queue: 'ops-queue', history: 'ops-history',
                 monitor: 'ops-monitor', rules: 'ops-rules', backup: 'ops-backup' };
  var eps = { queue: '/api/queue', history: '/api/events',
              monitor: '/api/monitoring', backup: '/api/backup' };
  var render = { queue: tgvRenderQueue, history: tgvRenderHistory,
                 monitor: tgvRenderMonitor, backup: tgvRenderBackup };

  function loadOps(k) {
    if (k === 'rules') {
      api('/api/state').then(tgvRenderRules).catch(function () {});
      return;
    }
    api(eps[k]).then(render[k]).catch(function () {});
  }
  function show(tab) {
    var srcs = document.getElementById('view-srcs');
    if (srcs) srcs.style.display = (tab === 'srcs') ? '' : 'none';
    nav.querySelectorAll('button').forEach(function (b) {
      b.classList.toggle('on', b.dataset.tab === tab);
    });
    for (var k in panels) {
      var el = document.getElementById(panels[k]);
      var on = (tab === k);
      el.style.display = on ? '' : 'none';
      if (on) loadOps(k);
    }
  }
  nav.addEventListener('click', function (ev) {
    var b = ev.target.closest('button');
    if (b) show(b.dataset.tab);
  });

  // delegated actions inside ops panels
  document.addEventListener('click', function (ev) {
    var t = ev.target.closest('[data-qpause],[data-qretryall],[data-retry],[data-cancel],[data-verify],[data-oprefresh]');
    if (!t) return;
    var nav2 = document.getElementById('tabnav');
    var cur = nav2 && nav2.querySelector('button.on') ? nav2.querySelector('button.on').dataset.tab : 'srcs';
    if (t.dataset.oprefresh) { if (cur !== 'srcs') show(cur); return; }
    if (t.dataset.qpause) {
      api(t.dataset.qpause === 'resume' ? '/api/queue/resume' : '/api/queue/pause', 'POST')
        .then(function () { show('queue'); });
      return;
    }
    if (t.dataset.qretryall) {
      api('/api/queue/retry', 'POST', {}).then(function () { show('queue'); });
      return;
    }
    if (t.dataset.retry) {
      api('/api/queue/' + t.dataset.retry + '/retry', 'POST').then(function () { show('queue'); });
      return;
    }
    if (t.dataset.cancel) {
      api('/api/queue/' + t.dataset.cancel + '/cancel', 'POST').then(function () { show('queue'); });
    }
    if (t.dataset.verify) {
      if (confirm('Подтвердить повторную отправку (доставка не подтверждена)?')) {
        api('/api/queue/' + t.dataset.verify + '/verify-retry', 'POST').then(function () { show('queue'); });
      }
    }
  });

})();

// ---- rules editor ----
function tgvRenderRules(state) {
  var el = document.getElementById('ops-rules');
  var cats = state.categories || [];
  var srcs = state.sources || [];
  el.innerHTML = tgvHdr('Правила обработки') +
    '<div class="card" style="margin:8px 0">' +
    '<label style="font-size:13px;color:var(--hint)">Уровень</label>' +
    '<select id="ruleScope" style="width:100%;margin-top:6px">' +
    '<option value="global">Глобальные</option>' +
    '<option value="category">Категория…</option>' +
    '<option value="source">Источник…</option>' +
    '</select>' +
    '<div id="ruleScopeSel" style="margin-top:8px"></div>' +
    '</div>' +
    '<div id="ruleForm"><div class="empty">Выберите уровень правил</div></div>';
  var scope = document.getElementById('ruleScope');
  scope.onchange = function () { tgvRulesScope(scope.value, cats, srcs); };
  tgvRulesScope(scope.value, cats, srcs);
}

function tgvRulesScope(v, cats, srcs) {
  var sel = document.getElementById('ruleScopeSel');
  if (v === 'category') {
    sel.innerHTML = '<select id="ruleCat" style="width:100%">' +
      '<option value="">Выберите категорию</option>' + cats.map(function (c) {
        return '<option value="' + c.id + '">' + tgvEsc(c.name) + '</option>';
      }).join('') + '</select>';
    document.getElementById('ruleCat').onchange = function () {
      var id = this.value; if (id) tgvLoadRules('category', id);
    };
  } else if (v === 'source') {
    sel.innerHTML = '<select id="ruleSrc" style="width:100%">' +
      '<option value="">Выберите источник</option>' + srcs.map(function (s) {
        return '<option value="' + s.id + '">' + tgvEsc(s.title) + '</option>';
      }).join('') + '</select>';
    document.getElementById('ruleSrc').onchange = function () {
      var id = this.value; if (id) tgvLoadRules('source', id);
    };
  } else {
    sel.innerHTML = '';
    tgvLoadRules('global', null);
  }
}

function tgvLoadRules(scope, id) {
  var path = scope === 'global' ? '/api/rules/global'
    : scope === 'category' ? '/api/rules/category/' + id
    : '/api/rules/source/' + id;
  api(path).then(function (d) {
    tgvRulesForm(scope, id, d.rules || d);
  }).catch(function () {
    document.getElementById('ruleForm').innerHTML =
      '<div class="empty">Не удалось загрузить правила</div>';
  });
}

function tgvRulesForm(scope, id, r) {
  r = r || {};
  function chk(k) { return r[k] ? 'checked' : ''; }
  function num(k, ph) {
    return '<input type="number" style="width:90px" data-k="' + k + '" placeholder="' + ph + '" value="' +
      (r[k] != null ? r[k] : '') + '">';
  }
  var types = [['allow_video', 'Видео'], ['allow_video_note', 'Кружок'],
    ['allow_animation', 'GIF'], ['allow_photo', 'Фото'],
    ['allow_document', 'Документ'], ['allow_album', 'Альбом']];
  var typeHTML = types.map(function (t) {
    return '<label style="display:inline-flex;align-items:center;gap:4px;margin:2px 10px 2px 0">' +
      '<input type="checkbox" data-k="' + t[0] + '" ' + chk(t[0]) + '> ' + t[1] + '</label>';
  }).join('');
  var kwModes = [['any', 'Любое'], ['all', 'Все'], ['phrase', 'Точная фраза'], ['regex', 'Рег.выр.']];
  var capModes = [['keep', 'Сохранить'], ['replace', 'Заменить'], ['prepend', 'До'],
    ['append', 'После'], ['remove', 'Удалить']];
  document.getElementById('ruleForm').innerHTML =
    '<div class="card" style="margin:8px 0"><b>Типы контента</b><div style="margin-top:4px">' + typeHTML + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Длительность (сек)</b><div style="display:flex;gap:8px;margin-top:4px">мин ' + num('min_duration', '—') + ' макс ' + num('max_duration', '—') + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Размер (байт)</b><div style="display:flex;gap:8px;margin-top:4px">мин ' + num('min_size', '—') + ' макс ' + num('max_size', '—') + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Разрешение (макс. сторона)</b><div style="display:flex;gap:8px;margin-top:4px">мин ' + num('min_resolution', '—') + ' макс ' + num('max_resolution', '—') + '</div></div>';

  // keywords + caption + actions
  var kwModes = [['any', 'Любое'], ['all', 'Все'], ['phrase', 'Точная фраза'], ['regex', 'Рег.выр.']];
  var capModes = [['keep', 'Сохранить'], ['replace', 'Заменить'], ['prepend', 'До'],
    ['append', 'После'], ['remove', 'Удалить']];
  document.getElementById('ruleForm').innerHTML +=
    '<div class="card" style="margin:8px 0"><b>Ключевые слова</b>' +
    '<div style="margin-top:4px"><label style="font-size:12px;color:var(--hint)">Include</label>' +
    '<input type="text" data-k="include_keywords" style="width:100%" value="' + tgvEsc(r.include_keywords || '') + '"></div>' +
    '<div style="margin-top:6px"><label style="font-size:12px;color:var(--hint)">Exclude</label>' +
    '<input type="text" data-k="exclude_keywords" style="width:100%" value="' + tgvEsc(r.exclude_keywords || '') + '"></div>' +
    '<div style="margin-top:6px">Режим <select data-k="keyword_mode">' + kwModes.map(function (m) {
      return '<option value="' + m[0] + '"' + (r.keyword_mode === m[0] ? ' selected' : '') + '>' + m[1] + '</option>';
    }).join('') + '</select></div></div>' +
    '<div class="card" style="margin:8px 0"><b>Подпись</b>' +
    '<div style="margin-top:4px">Режим <select data-k="caption_mode">' + capModes.map(function (m) {
      return '<option value="' + m[0] + '"' + (r.caption_mode === m[0] ? ' selected' : '') + '>' + m[1] + '</option>';
    }).join('') + '</select></div>' +
    '<div style="margin-top:6px"><label style="font-size:12px;color:var(--hint)">Шаблон (доступны: {source_title} {source_username} {date} {time} {original_caption} {category} {source_link})</label>' +
    '<input type="text" data-k="caption_template" style="width:100%" value="' + tgvEsc(r.caption_template || '') + '"></div>' +
    '<div style="margin-top:6px" id="rulePreview" style="font-size:12px;color:var(--hint)">Предпросмотр</div></div>' +
    '<div class="toolbar"><button class="ghost" id="rulePreviewBtn">Предпросмотр</button>' +
    '<button id="ruleSaveBtn">Сохранить</button></div>';
  document.getElementById('rulePreviewBtn').onclick = function () { tgvRulesPreview(scope); };
  document.getElementById('ruleSaveBtn').onclick = function () { tgvRulesSave(scope, id); };
}

function tgvCollectRules() {
  var form = document.getElementById('ruleForm');
  var out = {};
  form.querySelectorAll('[data-k]').forEach(function (n) {
    var k = n.dataset.k;
    if (n.type === 'checkbox') out[k] = n.checked;
    else out[k] = n.value;
  });
  return out;
}

function tgvRulesPreview(scope) {
  var r = tgvCollectRules();
  var body = { caption_mode: r.caption_mode, caption_template: r.caption_template,
    original: 'Текст исходной подписи', source_title: 'ПримерКанал',
    source_username: 'example', category: 'Категория' };
  api('/api/rules/preview', 'POST', body).then(function (d) {
    var el = document.getElementById('rulePreview');
    el.textContent = 'Итог: ' + d.preview;
    el.style.color = 'var(--accent)';
  }).catch(function () {});
}

function tgvRulesSave(scope, id) {
  var body = tgvCollectRules();
  // numeric fields: convert empty to null
  ['min_duration', 'max_duration', 'min_size', 'max_size',
   'min_resolution', 'max_resolution'].forEach(function (k) {
    if (body[k] === '' || body[k] == null) body[k] = null;
    else body[k] = parseInt(body[k], 10) || null;
  });
  var path = scope === 'global' ? '/api/rules/global'
    : scope === 'category' ? '/api/rules/category/' + id
    : '/api/rules/source/' + id;
  api(path, 'PUT', body).then(function () {
    toast('Правила сохранены');
    tgvLoadRules(scope, id);
  }).catch(function () { toast('Ошибка сохранения'); });
}
