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
    '<div class="stat"><div class="n">' + c.dead_letter + '</div><div class="l">dead-letter</div></div>' +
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
      '<button class="ghost" data-cancel="' + t.id + '">отмена</button>' +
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
  document.getElementById('ops-monitor').innerHTML =
    tgvHdr('Мониторинг') +
    '<div class="statgrid">' +
    '<div class="stat"><div class="n">' + s.active + '</div><div class="l">активные</div></div>' +
    '<div class="stat"><div class="n">' + s.assigned + '</div><div class="l">назначено</div></div>' +
    '<div class="stat"><div class="n">' + s.archived + '</div><div class="l">в архиве</div></div>' +
    '<div class="stat"><div class="n">' + s.paused + '</div><div class="l">на паузе</div></div>' +
    '<div class="stat"><div class="n">' + d.queue.pending + '</div><div class="l">в очереди</div></div>' +
    '<div class="stat"><div class="n">' + d.categories + '</div><div class="l">категорий</div></div>' +
    '</div>';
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
    tgvRenderMonitor: tgvRenderMonitor, tgvRenderBackup: tgvRenderBackup };
}

// ---- tab wiring (runs in the Mini App browser) ----
(function initOps() {
  if (typeof api !== 'function') return;
  var nav = document.getElementById('tabnav');
  if (!nav) return;
  var panels = { queue: 'ops-queue', history: 'ops-history',
                 monitor: 'ops-monitor', backup: 'ops-backup' };
  var eps = { queue: '/api/queue', history: '/api/events',
              monitor: '/api/monitoring', backup: '/api/backup' };
  var render = { queue: tgvRenderQueue, history: tgvRenderHistory,
                 monitor: tgvRenderMonitor, backup: tgvRenderBackup };

  function loadOps(k) {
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
    var t = ev.target.closest('[data-qpause],[data-qretryall],[data-retry],[data-cancel],[data-oprefresh]');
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
  });

})();
