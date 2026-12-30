// tg-video 3.4.0 - operations screens: queue, history, monitoring, backups and
// the rules editor. All user-facing text is Russian; raw API codes are kept as
// small technical hints so a screen can be traced back to a log line.
'use strict';

var TGV_QUEUE_LABEL = {
  pending: 'В очереди',
  processing: 'Обработка',
  sending: 'Отправка',
  retry_wait: 'Ждёт повтора',
  delivery_unknown: 'Доставка неясна',
  dead_letter: 'Не доставлено',
  succeeded: 'Отправлено',
  cancelled: 'Отменено',
  failed: 'Ошибка',
  // 3.15.6: a rules-filtered task is NOT a delivery — distinct terminal state.
  filtered: 'Отфильтровано'
};

var TGV_QUEUE_TONE = {
  pending: 'muted',
  processing: 'warn',
  sending: 'warn',
  retry_wait: 'warn',
  // 3.6.0 P2-1: an unconfirmed delivery is NOT a confirmed failure. Use the
  // amber 'warn' tone so users do not read it as a guaranteed error.
  delivery_unknown: 'warn',
  dead_letter: 'bad',
  failed: 'bad',
  succeeded: 'ok',
  cancelled: 'muted',
  filtered: 'muted'
};

var TGV_EVENT_LABEL = {
  'video.found': 'Найдено видео',
  'video.enqueued': 'Видео в очереди',
  'video.processed': 'Видео обработано',
  'video.delivered': 'Видео доставлено',
  'video.delivery_failed': 'Ошибка доставки',
  'video.retry': 'Повтор отправки',
  'video.retried': 'Повтор отправки',
  'video.filtered': 'Отфильтровано',
  'video.duplicate': 'Дубликат пропущен',
  'video.dead_letter': 'Видео потеряно',
  'source.access_lost': 'Нет доступа к источнику',
  'source.paused': 'Источник на паузе',
  'source.resumed': 'Источник возобновлён',
  'source.archived': 'Источник в архиве',
  'source.restored': 'Источник восстановлен',
  'source.assigned': 'Назначена категория',
  'queue.paused': 'Очередь на паузе',
  'queue.resumed': 'Очередь возобновлена',
  'telegram.error': 'Ошибка Telegram',
  'telegram.connected': 'Telegram подключён',
  'source.added': 'Источник добавлен',
  'source.discovered': 'Найден источник',
  'source.error': 'Ошибка источника',
  'source.recategorized': 'Категория изменена',
  'source.unassigned': 'Категория снята',
  'video.accepted': 'Видео принято',
  'video.processing': 'Идёт обработка',
  'video.cancelled': 'Отправка отменена',
  'queue.recovered': 'Очередь восстановлена',
  'backup.created': 'Создана резервная копия',
  'backup.create': 'Создана резервная копия',
  'backup.restored': 'База восстановлена',
  'admin.action': 'Действие администратора',
  'ai.analysis': 'ИИ-анализ',
  'settings.update': 'Изменены настройки'
};

var TGV_EVENT_TONE = {
  'video.dead_letter': 'bad',
  'video.delivery_failed': 'bad',
  'source.access_lost': 'bad',
  'source.error': 'bad',
  'telegram.error': 'bad',
  'video.retry': 'warn',
  'video.cancelled': 'warn',
  'queue.paused': 'warn',
  'video.delivered': 'ok',
  'video.processed': 'ok',
  'backup.created': 'ok',
  'backup.create': 'ok',
  'queue.resumed': 'ok',
  'queue.recovered': 'ok'
};

var TGV_EVENT_HINT = {
  'video.delivered': 'Видео отправлено в тему.',
  'video.dead_letter': 'Отправка не удалась после всех попыток. Задача осталась в очереди.',
  'video.delivery_failed': 'Telegram отклонил отправку. Проверьте источник и права.',
  'video.retry': 'Отправка отложена и будет повторена автоматически.',
  'video.duplicate': 'Это видео уже было отправлено раньше.',
  'video.filtered': 'Видео не прошло правила обработки.',
  'video.delivered': 'Видео отправлено в тему.',
  'source.access_lost': 'Канал больше не отвечает. Проверьте доступ и права аккаунта.',
  'source.error': 'Ошибка при обращении к источнику.',
  'telegram.error': 'Сбой соединения с Telegram.',
  'queue.paused': 'Новые видео не отправляются.',
  'queue.resumed': 'Отправка видео возобновлена.',
  'queue.recovered': 'Зависшие задачи возвращены в работу.',
  'backup.created': 'Копия создана и проверена.',
  'backup.create': 'Копия создана и проверена.'
};

var TGV_SCOPE_LABEL = {
  video: 'Видео',
  source: 'Источник',
  queue: 'Очередь',
  telegram: 'Telegram',
  backup: 'Резерв',
  settings: 'Настройки'
};

// Source health states from app/core/monitoring.py
var TGV_MON = {
  active: { label: 'активен', tone: 'ok' },
  quiet: { label: 'без уведомлений', tone: 'muted' },
  paused: { label: 'на паузе', tone: 'warn' },
  archived: { label: 'в архиве', tone: 'muted' },
  access_lost: { label: 'нет доступа', tone: 'bad' },
  error: { label: 'ошибка', tone: 'bad' },
  unknown: { label: 'неизвестно', tone: 'muted' }
};

var TGV_MON_ORDER = ['error', 'access_lost', 'paused', 'active', 'quiet',
  'unknown', 'archived'];

function tgvEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
  });
}

function tgvPlural(n, one, few, many) {
  var m10 = n % 10, m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
}

function tgvFmt(ts) {
  if (!ts) return '—';
  var d = new Date(ts * 1000);
  if (isNaN(d.getTime())) return '—';
  var out = d.toLocaleString('ru-RU', {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'
  });
  return out.replace(',', ' ·');
}

function tgvSize(bytes) {
  var n = Number(bytes);
  if (!isFinite(n) || n <= 0) return '0 Б';
  if (n < 1024) return n + ' Б';
  if (n < 1048576) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' КБ';
  if (n < 1073741824) return (n / 1048576).toFixed(1) + ' МБ';
  return (n / 1073741824).toFixed(2) + ' ГБ';
}

function tgvPill(text, tone) {
  var t = tone || 'muted';
  return '<span class="pill ' + t + '"><span class="dot ' + t + '"></span>' +
    tgvEsc(text) + '</span>';
}

function tgvEventLabel(etype, status) {
  var code = String(etype == null ? '' : etype);
  // A video.retry whose status is delivery_unknown is NOT an automatic retry
  // (claim() never auto-reclaims delivery_unknown); it needs manual confirm.
  // Show a distinct, honest label so History does not promise an automatic
  // retry that will not happen (D-357-2 album / lost-confirmation cases).
  if (code === 'video.retry' && String(status) === 'delivery_unknown')
    return 'Доставка не подтверждена';
  if (TGV_EVENT_LABEL[code]) return TGV_EVENT_LABEL[code];
  var parts = code.split('.');
  var scope = TGV_SCOPE_LABEL[parts[0]] || parts[0] || 'Событие';
  var action = String(parts[1] || '').replace(/_/g, ' ');
  return action ? scope + ' · ' + action : scope;
}

function tgvEventHint(etype, status) {
  var code = String(etype == null ? '' : etype);
  if (code === 'video.retry' && String(status) === 'delivery_unknown')
    return 'Результат отправки не подтверждён. Проверьте результат вручную и нажмите «Отправить ещё раз», если нужно.';
  return TGV_EVENT_HINT[code] || '';
}

function tgvEventTone(etype, status) {
  if (String(status) === 'error') return 'bad';
  return TGV_EVENT_TONE[String(etype)] || 'muted';
}

function tgvHumanLine(value) {
  var s = String(value == null ? '' : value).trim();
  var m;
  if (!s) return '';
  if ((m = s.match(/^(\d+)\s+attempts?$/i))) return 'Попыток: ' + m[1];
  if (/^private channel$/i.test(s)) return 'Закрытый канал';
  if ((m = s.match(/^FloodWait\s+(\d+)/i))) return 'Лимит Telegram: повтор через ' + m[1] + ' с';
  if ((m = s.match(/^(\d+)\s*s\s*<\s*(\d+)\s*s$/i))) {
    return 'Длительность ' + m[1] + ' с меньше минимума ' + m[2] + ' с';
  }
  if ((m = s.match(/^(\d+)\s*s\s*>\s*(\d+)\s*s$/i))) {
    return 'Длительность ' + m[1] + ' с больше максимума ' + m[2] + ' с';
  }
  return '';
}

function tgvQueueLabel(status) {
  var key = String(status == null ? '' : status);
  return TGV_QUEUE_LABEL[key] || key.replace(/_/g, ' ');
}

function tgvQueueTone(status) {
  return TGV_QUEUE_TONE[String(status == null ? '' : status)] || 'muted';
}

function tgvMon(status) {
  return TGV_MON[String(status == null ? '' : status)] || { label: String(status || 'неизвестно'), tone: 'muted' };
}

function tgvSkeleton(rows) {
  if (typeof window !== 'undefined' && window.tgvUI && tgvUI.skeleton) {
    return tgvUI.skeleton(rows || 3);
  }
  return '<div class="empty">Загрузка…</div>';
}

function tgvEmpty(text) {
  return '<div class="empty">' + tgvEsc(text) + '</div>';
}

function tgvPaneHead(paneId, title) {
  return '<div class="panehead"><b>' + tgvEsc(title) + '</b>' +
    '<button type="button" class="iconbtn" data-oprefresh="' + paneId +
    '" aria-label="Обновить раздел" title="Обновить">⟳</button></div>';
}
// -- queue -----------------------------------------------------------------
function tgvStat(value, label, hint) {
  return '<div class="stat"' + (hint ? ' title="' + tgvEsc(hint) + '"' : '') +
    '><div class="n">' + tgvEsc(value == null ? 0 : value) +
    '</div><div class="l">' + tgvEsc(label) + '</div></div>';
}

// Compact queue summary: a single row of grouped chips instead of a 3x3 card
// grid. The exact per-status breakdown is still visible on every queue row
// below; the summary only answers "what is moving now" and "what needs me".
function inWorkCount(c) {
  c = c || {};
  return (Number(c.pending) || 0) + (Number(c.processing) || 0) +
    (Number(c.sending) || 0) + (Number(c.retry_wait) || 0);
}

function tgvQueueSummary(c, total) {
  c = c || {};
  var inWork = (Number(c.pending) || 0) + (Number(c.processing) || 0) +
    (Number(c.sending) || 0) + (Number(c.retry_wait) || 0);
  var problems = (Number(c.delivery_unknown) || 0) + (Number(c.dead_letter) || 0);
  var done = (Number(c.succeeded) || 0) + (Number(c.cancelled) || 0) +
    (Number(c.filtered) || 0);
  function chip(v, label, cls, hint) {
    return '<div class="qchip ' + (cls || '') + '" title="' + tgvEsc(hint || '') +
      '"><span class="qn">' + tgvEsc(v == null ? 0 : v) +
      '</span><span class="ql">' + tgvEsc(label) + '</span></div>';
  }
  var html = '<div class="qsummary">' +
    chip(total, 'записей', '', 'Всего задач в журнале очереди') +
    chip(inWork, 'в работе', inWork ? 'work' : '',
      'Ожидание, обработка, отправка и ожидание повторной попытки' +
      (c && c.__tp && c.__tp.rate_h > 0
        ? '. Скорость: ≈' + Math.round(c.__tp.rate_h) + '/час — разбор ' +
          'займёт ≈' + Math.round(c.__tp.eta_h || 0) + ' ч' : '')) +
    chip(problems, 'требуют внимания', problems ? 'prob' : '',
      'Доставка не подтверждена Telegram или задача потеряна — нужны ваши действия') +
    (done ? chip(done, 'завершено', 'muted', 'Отправлено и отменено') : '') +
    '</div>';
  return html;
}

function tgvQueueRow(t) {
  var status = String(t.status || '');
  var retryable = status !== 'succeeded' && status !== 'cancelled' &&
    status !== 'filtered' && status !== 'processing' &&
    status !== 'sending' && status !== 'delivery_unknown';
  var cancellable = status === 'pending' || status === 'retry_wait';
  // 3.7.0: a task can be removed from the queue in any state except an active
  // send. The risky ones (processing/sending/delivery_unknown) need force.
  var deletable = status !== 'processing' && status !== 'sending';
  var risky = status === 'processing' || status === 'sending' || status === 'delivery_unknown';
  // 3.13.0 T2.4: bulk selection checkbox (only for deletable rows).
  var check = deletable
    ? '<label class="qsel" title="Выбрать для удаления"><input type="checkbox" data-qsel="' + t.id + '"></label>'
    : '';
  var act = '';
  if (retryable) {
    act += '<button type="button" class="ghost" data-retry="' + t.id + '">Повторить</button>';
  }
  if (status === 'delivery_unknown') {
    act += '<button type="button" class="ghost" data-verify="' + t.id + '">Отправить ещё раз</button>';
  }
  if (cancellable) {
    act += '<button type="button" class="ghost" data-cancel="' + t.id + '">Отменить</button>';
  }
  if (deletable) {
    act += '<button type="button" class="ghost" data-del="' + t.id + '">Удалить</button>';
  }
  var err = t.last_error
    ? '<div class="qerr">' + tgvEsc(tgvHumanLine(t.last_error) || t.last_error) + '</div>' : '';
  var tries = t.attempts == null ? 0 : t.attempts;
  var nav = t.post_id
    ? '<button type="button" class="ghost" data-gopost="' + t.post_id + '">Открыть пост</button>'
    : '';
  // 3.13.0 T9.3: WHERE the task is going — the destination Topic (routing
  // mode=topics); clicking opens the Topics tab.
  var topic = t.dest_topic_name
    ? ' · <a href="#" class="qtopic" data-gotopics="' + (t.dest_topic_id || '') + '" title="Открыть вкладку Топики">→ ' + tgvEsc(t.dest_topic_name) + '</a>'
    : '';
  // 3.15.3: гиперпереходы в Telegram — исходное сообщение (↗) и
  // опубликованное сообщение (когда доставка подтверждена).
  var srcHref = (t.src_link && t.src_link.url) || tgvMsgLink(t.source_id, t.tg_msg_id);
  var srcLink = srcHref
    ? ' <a data-ext href="' + tgvEsc(srcHref) + '" title="Открыть сообщение источника в Telegram">↗</a>'
    : '';
  var destLink = (t.dest_link && t.dest_link.url)
    ? ' · <a data-ext href="' + tgvEsc(t.dest_link.url) + '" title="Открыть опубликованное сообщение">опубликовано ↗</a>'
    : '';
  return '<article class="qrow" data-testid="queue-row">' +
    '<div class="qtop">' +
    check +
    '<span class="qid">#' + tgvEsc(t.id) + '</span>' +
    '<span class="pill ' + tgvQueueTone(status) + '" title="' + tgvEsc(status) + '">' +
    tgvEsc(tgvQueueLabel(status)) + '</span></div>' +
    '<div class="qsub">' + (t.source_id != null
      ? '<a href="#" class="qtopic" data-gosrc="' + tgvEsc(t.source_id) +
        '" title="Открыть посты источника">источник ' + tgvEsc(t.source_id) + '</a>' + srcLink
      : '<span>источник неизвестен</span>') +
    ' · сообщение ' + tgvEsc(t.tg_msg_id) +
    ' · попыток ' + tgvEsc(tries) + topic + destLink + '</div>' + err +
    ((act + nav) ? '<div class="qact">' + nav + act + '</div>' : '') +
    '</article>';
}

// 3.15.3: клиентский fallback-построитель ссылки на сообщение источника,
// когда бэкенд не отдал готовую ссылку (строки ошибок приёма). Те же честные
// правила, что и в app/core/links.py: публичный — t.me/<username>, приватная
// супергруппа (-100…) — t.me/c/<id> (открывается участникам). Профиль
// приватного канала без username ссылкой не открывается НИГДЕ — не выдумываем.
function tgvMsgLink(sourceId, msgId) {
  try {
    var list = (window.tgvState && window.tgvState.sources) || [];
    var s = null;
    for (var i = 0; i < list.length; i++) if (list[i].id === sourceId) { s = list[i]; break; }
    var user = s && s.username ? String(s.username).replace(/^@/, '') : '';
    if (user) {
      return 'https://t.me/' + user + (msgId != null ? '/' + msgId : '');
    }
    var sid = String(sourceId == null ? '' : sourceId);
    if (msgId != null && sid.indexOf('-100') === 0) {
      return 'https://t.me/c/' + sid.slice(4) + '/' + msgId;
    }
  } catch (e) { /* никогда не роняем рендер ради ссылки */ }
  return null;
}

function tgvRenderQueue(d) {
  d = d || {};
  // 3.15.3: помним загруженные строки между перезагрузками — кнопка
  // «Показать раньше» догружает страницу ЗА ТЕКУЩЕЙ (offset), а не заменяет
  // список (раньше к более ранним задачам пролистать было нельзя).
  if (d.items) TGV_QUEUE.items = d.items;
  if (d.counts) TGV_QUEUE.counts = d.counts || {};
  // 3.25.0: the server tells us the real delivery speed
  if (d.counts && d.throughput) {
    TGV_QUEUE.counts.__tp = {
      rate_h: d.throughput.rate_h, eta_h: d.throughput.eta_h,
      inWorkBig: (d.throughput.in_work || 0) > 20};
  }
  if (d.paused != null) TGV_QUEUE.paused = !!d.paused;
  var c = TGV_QUEUE.counts;
  var items = TGV_QUEUE.items;
  var total = 0;
  ['pending', 'processing', 'sending', 'retry_wait', 'delivery_unknown',
    'succeeded', 'dead_letter', 'cancelled', 'filtered'].forEach(function (k) {
    total += Number(c[k] || 0);
  });
  var stats = tgvQueueSummary(c, total);
  // 3.25.0: an ALIVE queue draining at proxy speed must not look "broken":
  // when the backlog is big, say exactly how fast it moves.
  if (c && c.__tp && c.__tp.inWorkBig && inWorkCount(c) > 20) {
    stats += '<div style="font-size:11px;opacity:.75;margin:4px 0">Очередь ' +
      'идёт: ≈' + Math.round(c.__tp.rate_h) + ' видео/час через прокси ' +
      'Telegram — это физический предел канала, не зависание. Оценка ' +
      'очистки: ≈' + Math.round(c.__tp.eta_h || 0) + ' ч.</div>';
  }
  var state = TGV_QUEUE.paused
    ? '<div class="statrow">' + tgvPill('пауза', 'bad') +
      '<span>Новые видео не отправляются, пока очередь на паузе</span></div>'
    : '<div class="statrow">' + tgvPill('активна', 'ok') +
      '<span>Очередь отправляет видео автоматически</span></div>';
  var rows = items.map(tgvQueueRow).join('');
  if (!rows) rows = tgvEmpty('Очередь пуста. Новые видео появятся здесь автоматически.');
  // 3.15.3: фильтр статусов — «только ошибки» и т.п. (бэкенд умеет
  // список статусов через запятую — одна согласованная выборка).
  function fopt(v, label) {
    return '<option value="' + v + '"' + (TGV_QUEUE.status === v ? ' selected' : '') + '>' + label + '</option>';
  }
  var filter = '<select id="qFilter" aria-label="Фильтр очереди" style="max-width:170px">' +
    fopt('', 'Все задачи') +
    fopt('pending,processing,sending,retry_wait', 'В работе') +
    fopt('dead_letter,failed,delivery_unknown', 'Только ошибки') +
    fopt('succeeded,cancelled,filtered', 'Завершённые') +
    '</select>';
  var older = items.length < total
    ? '<button type="button" class="ghost" data-qmore>Показать раньше (ещё ' +
      (total - items.length) + ')</button>'
    : '';
  var actions = '<div class="toolbar">' + filter +
    '<button type="button" class="ghost" data-qpause="' + (TGV_QUEUE.paused ? 'resume' : 'pause') + '">' +
    (TGV_QUEUE.paused ? 'Возобновить очередь' : 'Приостановить очередь') + '</button>' +
    (c.dead_letter || c.failed
      ? '<button type="button" class="ghost" data-qretryall>Повторить ошибки (' +
        ((c.dead_letter || 0) + (c.failed || 0)) + ')</button>'
      : '') +
    '<button type="button" class="ghost" data-qbulkdel style="display:none">Удалить выбранные</button>' +
    older +
    '</div>';
  document.getElementById('ops-queue').innerHTML =
    tgvPaneHead('queue', 'Очередь') + state + stats + actions + rows;
  tgvIntakeBlock();
}

// 3.15.3: догрузка более ранних страниц очереди (окно 50 строк).
function tgvQueueMore(btn) {
  if (TGV_QUEUE.loadingMore) return;
  TGV_QUEUE.loadingMore = true;
  if (btn) { btn.disabled = true; btn.textContent = 'Загрузка…'; }
  var params = 'limit=50&offset=' + TGV_QUEUE.items.length;
  if (TGV_QUEUE.status) params = 'status=' + encodeURIComponent(TGV_QUEUE.status) + '&' + params;
  api('/api/queue?' + params)
    .then(function (dd) {
      TGV_QUEUE.items = TGV_QUEUE.items.concat(dd.items || []);
      TGV_QUEUE.loadingMore = false;
      tgvRenderQueue({ items: TGV_QUEUE.items, counts: dd.counts, paused: dd.paused });
    })
    .catch(function (e) {
      TGV_QUEUE.loadingMore = false;
      tgvToast('Не удалось загрузить раньше: ' + e.message, 'error');
      tgvRenderQueue({});
    });
}

// -- intake errors (FR-02, product-completion) --------------------------------
// Messages whose capture / queue-add FAILED never become queue tasks, so they
// are invisible in the queue list. The backend journals them (intake_errors,
// schema v14); this block shows the operator the cause with «Повторить»
// (safe re-add) and «Скрыть» (dismiss) actions. Rendered INTO the queue pane
// asynchronously after the queue list itself.
function tgvIntakeStageLabel(stage) {
  if (stage === 'capture') return 'Захват поста';
  if (stage === 'queue_enqueue') return 'Добавление в очередь';
  if (stage === 'album_overflow') return 'Аномальный альбом';
  return stage || 'приём';
}

function tgvIntakeRow(e) {
  var when = '';
  try {
    when = new Date(Number(e.last_seen_at) * 1000).toLocaleString('ru-RU',
      { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  } catch (ignored) { when = ''; }
  var src = e.source_id != null
    ? '<a href="#" class="qtopic" data-gosrc="' + tgvEsc(e.source_id) +
      '" title="Открыть посты источника">' +
      (e.source_title ? tgvEsc(e.source_title) : 'источник ' + tgvEsc(e.source_id)) + '</a>' +
      // 3.15.3: ↗ на исходное сообщение в Telegram (публичные и приватные
      // супергруппы — t.me/c/ для участников).
      (function () {
        var href = tgvMsgLink(e.source_id, e.tg_msg_id);
        return href ? ' <a data-ext href="' + tgvEsc(href) + '" title="Открыть сообщение в Telegram">↗</a>' : '';
      })()
    : 'приём';
  var occ = Number(e.occurrences || 1) > 1
    ? ' · повторено раз: ' + tgvEsc(e.occurrences) : '';
  // FR-02 (data-integrity pass): album_overflow is NOT retryable — Telegram's
  // 10-item cap is a server-side limit; a retry could never repair it. No
  // false «Повторить» button: explain, keep the record dismissible, and link
  // the (kept whole) post so the operator can handle it manually.
  var isOverflow = e.stage === 'album_overflow';
  var acts = isOverflow
    ? '<span class="hint" style="font-size:12px">Группа превышает лимит Telegram '
      + '(10 элементов) — повтор невозможен; автоотправка группы отклоняется. '
      + 'Все элементы сохранены в посте.</span>'
    : '<button type="button" class="ghost" data-iretry="' + tgvEsc(e.id) + '">Повторить</button>';
  return '<div class="qrow" data-testid="intake-row" data-intake="' + tgvEsc(e.id) + '">' +
    '<div class="qtop"><span class="pill bad" title="' + tgvEsc(e.stage) + '">' +
    tgvEsc(tgvIntakeStageLabel(e.stage)) + '</span>' +
    '<span class="qsub">' + src + ' · сообщение ' + tgvEsc(e.tg_msg_id) +
    (when ? ' · ' + tgvEsc(when) : '') + occ + '</span></div>' +
    '<div class="qerr">' + tgvEsc(tgvHumanLine(e.error_text) || e.error_text || '') +
    (e.error_class ? ' (' + tgvEsc(e.error_class) + ')' : '') + '</div>' +
    '<div class="qact">' + acts +
    '<button type="button" class="ghost" data-idismiss="' + tgvEsc(e.id) + '">Скрыть</button>' +
    '</div></div>';
}

function tgvIntakeBlock() {
  api('/api/intake-errors').then(function (r) {
    if (!r || !r.items || !r.items.length) return;
    var el = document.getElementById('ops-queue');
    if (!el) return;
    var box = document.createElement('div');
    box.setAttribute('data-testid', 'intake-errors');
    box.innerHTML = '<div class="panehead" style="margin-top:12px"><b>Ошибки приёма (' +
      r.items.length + ')</b></div>' +
      '<div class="statrow"><span class="pill bad">внимание</span>' +
      '<span>Эти сообщения не попали в очередь. Проверьте причину, повторите или скройте.</span></div>' +
      r.items.map(tgvIntakeRow).join('');
    el.appendChild(box);
  }).catch(function () { /* the queue pane itself already reports API errors */ });
}

// -- history ---------------------------------------------------------------
var TGV_HISTORY = { items: [], total: 0, limit: 50, problems: false };

function tgvHistoryRow(e) {
  var tone = tgvEventTone(e.etype, e.status);
  var hint = tgvEventHint(e.etype, e.status);
  var human = [tgvHumanLine(e.detail), tgvHumanLine(e.error)]
    .filter(Boolean).join(' · ');
  var raw = '';
  if (e.detail) raw += '<div class="hdetail">' + tgvEsc(e.detail) + '</div>';
  if (e.error) raw += '<div class="herror">' + tgvEsc(e.error) + '</div>';
  var problem = tone === 'bad' || tone === 'warn' || !!e.error;
  var details = (raw && problem)
    ? '<details class="hmore"><summary>Технические детали</summary>' + raw +
      '<div class="hcode">' + tgvEsc(e.etype) + '</div></details>'
    : '';
  var bare = !e.source_title && !hint && !human && !details;
  var nav = e.post_id
    ? '<div class="hact"><button type="button" class="ghost" data-gopost="' + e.post_id + '">Открыть пост #' + e.post_id + '</button></div>'
    : '';
  return '<article class="hrow' + (bare ? ' hcompact' : '') +
    '" data-testid="history-row">' +
    '<div class="htop"><span class="pill ' + tone + '" title="' + tgvEsc(e.etype) + '"><span class="dot ' + tone +
    '"></span>' + tgvEsc(tgvEventLabel(e.etype, e.status)) + '</span>' +
    '<span class="htime">' + fmtHistoryTs(e.ts) + '</span></div>' +
    (e.source_id != null
      ? '<div class="htitle"><a href="#" class="qtopic" data-gosrc="' + tgvEsc(e.source_id) +
        '" title="Открыть посты источника">' + tgvEsc(e.source_title || ('источник ' + e.source_id)) + '</a></div>'
      : '') +
    (hint ? '<div class="hint">' + tgvEsc(hint) + '</div>' : '') +
    (human ? '<div class="hdetail">' + tgvEsc(human) + '</div>' : '') +
    details + nav +
    '</article>';
}

function tgvRenderHistory(d) {
  d = d || {};
  if (Array.isArray(d.items)) {
    TGV_HISTORY.items = d.items.slice();
    TGV_HISTORY.total = d.total != null ? d.total : d.items.length;
    TGV_HISTORY.limit = d.limit || 50;
  } else if (d.total != null) {
    TGV_HISTORY.total = d.total;
  }
  var all = TGV_HISTORY.items;
  var total = TGV_HISTORY.total;
  var items = TGV_HISTORY.problems
    ? all.filter(function (e) {
      return tgvEventTone(e.etype, e.status) !== 'ok' &&
        tgvEventTone(e.etype, e.status) !== 'muted';
    })
    : all;
  var rows = items.map(tgvHistoryRow).join('');
  var counter = 'История (' + total + ')';
  if (total > items.length) {
    counter += ' · показано ' + items.length;
  }
  var more = total > items.length
    ? '<div class="toolbar"><button type="button" class="ghost" data-historymore>' +
      'Показать ещё</button></div>'
    : '';
  var filter = '<div class="toolbar">' +
    '<button type="button" id="historyFilter" class="ghost" aria-pressed="' +
    (TGV_HISTORY.problems ? 'true' : 'false') + '">' +
    (TGV_HISTORY.problems ? 'Показаны проблемы' : 'Только проблемы') + '</button></div>';
  var bodyHtml = rows
    ? rows + more
    : tgvEmpty(TGV_HISTORY.problems && all.length
      ? 'Проблем нет: все последние события успешны.'
      : 'Событий пока нет. Они появятся после первого видео.');
  document.getElementById('ops-history').innerHTML =
    tgvPaneHead('history', counter) + filter + bodyHtml;
}
// -- monitoring ------------------------------------------------------------
function tgvMonRow(h) {
  var info = tgvMon(h.status);
  var cat = h.category ? '<span class="badge cat">' + tgvEsc(h.category) + '</span>' : '';
  return '<article class="mrow" data-testid="monitor-row">' +
    '<div class="mtop"><span class="mtitle">' + tgvEsc(h.title) + '</span>' +
    '<span class="pill ' + info.tone + '"><span class="dot ' + info.tone + '"></span>' +
    tgvEsc(info.label) + '</span></div>' +
    '<div class="mstats">за 24 ч · видео ' + tgvEsc(h.videos_24h == null ? 0 : h.videos_24h) +
    ' · доставлено ' + tgvEsc(h.delivered_24h == null ? 0 : h.delivered_24h) +
    ' · ошибок ' + tgvEsc(h.errors_24h == null ? 0 : h.errors_24h) +
    (cat ? ' ' + cat : '') + '</div></article>';
}

function tgvRenderMonitor(d) {
  d = d || {};
  var s = d.sources || {};
  var b = s.by_status || {};
  var health = (s.health || []).slice();
  var rank = function (h) {
    var i = TGV_MON_ORDER.indexOf(String(h.status));
    return i === -1 ? TGV_MON_ORDER.length : i;
  };
  health.sort(function (a, b2) {
    return rank(a) - rank(b2) ||
      String(a.title).localeCompare(String(b2.title), 'ru');
  });
  var rows = health.map(tgvMonRow).join('');
  var queuePending = (d.queue && d.queue.pending != null) ? d.queue.pending : 0;
  // §7.3 worker-stall signal: in-flight tasks past their lease without progress.
  var stale = (d.worker && d.worker.stale_inflight && d.worker.stale_inflight.total) || 0;
  var stallWarn = stale > 0
    ? '<div class="monitor-stall">⚠️ Очередь не продвигается: ' + stale +
      (stale === 1 ? ' задача в обработке без прогресса' : ' задачи в обработке без прогресса') +
      ' (лизинг истёк). Перезапуск службы вернёт их в обработку.</div>'
    : '';
  document.getElementById('ops-monitor').innerHTML =
    tgvPaneHead('monitor', 'Мониторинг') +
    stallWarn +
    '<div class="statgrid">' +
    tgvStat(b.active || 0, 'активные') +
    tgvStat(b.paused || 0, 'на паузе') +
    tgvStat(b.archived || 0, 'в архиве') +
    tgvStat(b.access_lost || 0, 'нет доступа') +
    tgvStat(queuePending, 'в очереди') +
    tgvStat(d.categories || 0, 'категорий') +
    '</div>' +
    (rows || tgvEmpty('Нет источников: сначала добавьте канал или группу.')) +
    // 3.14.1 §4: client-side diagnostics view (bounded ring buffer; NEVER
    // contains bodies, tokens or passwords — only method+path, status, ms).
    '<div class="previewbox" style="margin-top:14px">' +
    '<span>Диагностика клиента (последние события):</span>' +
    '<div id="tgvDiagBox" data-testid="diag-box" style="font-size:12px;max-height:220px;overflow:auto"></div>' +
    '</div>';
  tgvRenderDiag();
}

// 3.14.1 §4 — renders the client ring buffer into the Монитор pane.
function tgvRenderDiag() {
  if (typeof window === 'undefined') return;
  var box = document.getElementById('tgvDiagBox');
  if (!box || !window.tgvDiag) return;
  var evs = window.tgvDiag.buf.slice(-40).reverse();
  if (!evs.length) { box.textContent = 'Событий пока нет'; return; }
  box.innerHTML = evs.map(function (e) {
    var ts = new Date(e.t);
    var pad = function (n) { return (n < 10 ? '0' : '') + n; };
    var when = pad(ts.getHours()) + ':' + pad(ts.getMinutes()) + ':' + pad(ts.getSeconds());
    var slow = e.kind === 'api' && e.ms > 5000 ? ' ⚠️' : '';
    return '<div data-testid="diag-row">' + tgvEsc(when) + ' · ' +
      tgvEsc(e.kind) + ' · ' + tgvEsc(e.d) + ' · ' +
      tgvEsc(String(e.s)) + (e.kind === 'api' ? ' · ' + tgvEsc(String(e.ms)) + ' мс' : '') + slow + '</div>';
  }).join('');
}
if (typeof window !== 'undefined') window.tgvDiagRefresh = tgvRenderDiag;

// -- backups ---------------------------------------------------------------
function tgvIntegrity(text) {
  if (text == null || text === '') return { label: 'не проверялась', tone: 'muted' };
  if (text === 'ok') return { label: 'в порядке', tone: 'ok' };
  if (/not a database|corrupt|disk image/i.test(text)) {
    return { label: 'копия повреждена', tone: 'bad' };
  }
  return { label: 'проверка не удалась', tone: 'bad' };
}

function tgvRenderBackup(d) {
  d = d || {};
  var list = d.backups || (d.latest ? [d.latest] : []);
  var integ = tgvIntegrity(d.last_integrity);
  var body;
  if (list.length) {
    body = list.slice(0, 10).map(function (b) {
      var isLatest = !!(d.latest && b.name === d.latest.name);
      var integPill = isLatest
        ? '<span class="pill ' + integ.tone + '" title="Последняя проверка целостности">' +
          tgvEsc(integ.label) + '</span>'
        : '';
      return '<article class="card" data-testid="backup-card" data-bkname="' +
        tgvEsc(b.name) + '" style="margin:8px 0">' +
        '<div class="qhead"><span class="qid" style="font-size:15px">' +
        tgvEsc(b.name) + '</span>' +
        (isLatest ? '<span class="pill ok">последняя</span>' : '') +
        integPill +
        '</div>' +
        '<div class="mstats">' + tgvSize(b.size) + ' · ' + tgvFmt(b.mtime) + '</div>' +
        '<div class="toolbar"><button type="button" class="ghost" data-restore="' +
        tgvEsc(b.path) + '" title="Подготовить восстановление из этой копии">' +
        'Восстановить</button></div>' +
        '</article>';
    }).join('');
  } else {
    body = tgvEmpty('Копий пока нет. Создайте первую резервную копию.');
  }
  var hint = '';
  if (d.latest && integ.tone === 'bad') {
    hint = '<div class="hint">Целостность последней копии не подтверждена. ' +
      'Для восстановления выберите другую копию.</div>';
  }
  var disk = '';
  if (d.disk && isFinite(d.disk.free)) {
    var total = isFinite(d.disk.total) && d.disk.total > 0 ? d.disk.total : 0;
    disk = '<div class="mstats">Свободно ' + tgvSize(d.disk.free) +
      (total ? ' из ' + tgvSize(total) : '') + '</div>';
  }
  document.getElementById('ops-backup').innerHTML =
    tgvPaneHead('backup', 'Резервные копии (' + (d.count || 0) + ')') + hint + body +
    '<div class="toolbar"><button type="button" data-backupcreate>' +
    'Создать копию</button>' +
    '<button type="button" class="ghost" data-oprefresh="backup">Обновить</button></div>' +
    '<div id="restorePlan"></div>' +
    '<div class="card" style="margin:8px 0"><b>Данные</b>' +
    '<div class="mstats">Экспорт и импорт настроек (без секретов).</div>' +
    '<div class="toolbar">' +
    '<button type="button" data-export="json">JSON</button>' +
    '<button type="button" class="ghost" data-export="csv">CSV</button>' +
    '<button type="button" class="ghost" data-importbtn>Импорт JSON</button>' +
    '<input type="file" id="importFile" accept=".json,application/json" hidden>' +
    '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Очередь</b>' +
    '<div class="mstats">Параллельная отправка, попытки, AI-подписи.</div>' +
    '<div class="toolbar"><button type="button" data-opensettings>Настройки</button></div></div>' +
    '<div class="card" style="margin:8px 0"><b>Последние операции</b>' +
    '<div id="auditList" class="mstats">…</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Хранилище</b>' +
    '<div class="mstats">Кэши медиа, кадры, служебные копии. Очистка удаляет ' +
    'только осиротевшие файлы (без пользователя данных, без оригиналов).</div>' +
    '<div id="storageInfo" class="mstats" style="margin:6px 0">Загрузка…</div>' +
    '<div class="toolbar">' +
    '<button type="button" class="ghost" data-storageclean="preview">Проверить</button>' +
    '<button type="button" class="ghost" data-storageclean="run">Очистить</button>' +
    '<button type="button" class="ghost" data-storagepurge="frames" title="Удалить ВСЕ сгенерированные кадры (будут пересозданы при просмотре/генерации)">Очистить кадры</button>' +
    '<button type="button" class="ghost" data-storagepurge="media" title="Удалить ВЕСЬ media-кэш (видео будут докачаны заново при необходимости)">Очистить media-кэш</button>' +
    '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Куда сохраняются</b>' +
    '<div class="mstats">' + tgvEsc(d.backup_dir) + '</div>' + disk + '</div>';
  tgvLoadAudit();
  tgvLoadStorage();
}
// -- backup restore plan (C3) -----------------------------------------------
function tgvRestore(path) {
  tgvConfirm('Восстановление заменит рабочую базу данными этой копии. ' +
    'Сначала будет сделана страховая копия текущей базы. Продолжить?',
    'Восстановление из копии').then(function (ok) {
    if (!ok) return;
    api('/api/backup/restore', 'POST', { backup_path: path }).then(function (plan) {
      var el = document.getElementById('restorePlan');
      if (!el) return;
      if (!plan.ok) {
        el.innerHTML = '';
        tgvToast('Восстановление невозможно: ' + (plan.error || 'ошибка'), 'error');
        return;
      }
      var name = String(plan.backup).split('/').pop();
      el.innerHTML = '<article class="card" data-testid="restore-plan" style="margin:8px 0">' +
        '<b>План восстановления — ' + tgvEsc(name) + '</b>' +
        '<div class="hint">' + tgvEsc(plan.warning || '') + '</div>' +
        '<div class="mstats">Страховая копия: ' +
        '<code>' + tgvEsc(plan.safety_backup || '—') + '</code></div>' +
        '<pre style="margin:8px 0;padding:10px;border-radius:10px;background:var(--bg2,#00000014);overflow:auto;font-size:12px">' +
        tgvEsc((plan.steps || []).join('\n')) + '</pre>' +
        '<div class="mstats">Откат: <code>' + tgvEsc(plan.rollback || '—') + '</code></div>' +
        '<div class="toolbar"><button type="button" class="ghost" ' +
        'data-closereverse>Закрыть план</button></div></article>';
      tgvToast('План готов: страховая копия создана');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
  });
}

// -- data export/import (C4) --------------------------------------------------
function tgvDownload(kind) {
  var url = kind === 'csv' ? '/api/export/csv' : '/api/export';
  var name = kind === 'csv' ? 'mymp4-sources.csv' : 'mymp4-config.json';
  fetch(url, { headers: { 'X-Init-Data': tg.initData } }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.blob();
  }).then(function (b) {
    var a = document.createElement('a');
    a.href = URL.createObjectURL(b);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { a.remove(); }, 500);
    tgvToast('Экспорт: ' + name);
  }).catch(function (e) { tgvToast('Ошибка экспорта: ' + e.message, 'error'); });
}

function tgvImportFile(file) {
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function () {
    var payload;
    try { payload = JSON.parse(String(reader.result)); }
    catch (e) { tgvToast('Файл не является JSON: ' + e.message, 'error'); return; }
    tgvConfirm('Импортировать конфигурацию из «' + file.name + '»?' +
      ' Существующие категории и правила будут дополнены/обновлены.',
      'Импорт').then(function (ok) {
      if (!ok) return;
      api('/api/import', 'POST', payload).then(function (r) {
        var msg = 'Импорт: +' + (r.added || 0) + ', обновлено ' + (r.updated || 0) +
          ', конфликтов ' + (r.conflicts || 0) + ', ошибок ' + (r.errors || 0);
        // 3.15.1 (QA owner audit #10): surface the WHY when something failed.
        if (r.error) msg += '. Причина: ' + r.error;
        tgvToast(msg, r.errors ? 'error' : 'ok');
        if (typeof load === 'function') load();
        tgvLoad('backup');
      }).catch(function (e) { tgvToast('Ошибка импорта: ' + e.message, 'error'); });
    });
  };
  reader.onerror = function () { tgvToast('Не удалось прочитать файл', 'error'); };
  reader.readAsText(file);
}

// -- queue settings (C5) -------------------------------------------------------
function tgvOpenSettings() {
  if (!window.tgvUI || !tgvUI.form) { tgvToast('Форма недоступна', 'error'); return; }
  api('/api/settings').then(function (d) {
    var s = d.settings || {};
    tgvUI.form({
      title: 'Настройки очереди',
      testid: 'settings-form',
      submitLabel: 'Сохранить',
      // 3.15.1 (QA owner audit #5): the worker reads its parallel/attempts
      // limits from the service environment, NOT from these settings —
      // the form must not promise an effect it cannot have. Honest label.
      description: 'Значения сохраняются в настройках. Параллельность и число попыток воркера задаются окружением службы (QUEUE_MAX_PARALLEL / QUEUE_MAX_ATTEMPTS) и применяются после её перезапуска.',
      fields: [
        { name: 'queue_max_parallel', label: 'Параллельная отправка',
          type: 'number', min: 1, max: 16, value: s.queue_max_parallel || '2' },
        { name: 'queue_max_attempts', label: 'Попыток на задачу',
          type: 'number', min: 1, max: 100, value: s.queue_max_attempts || '3' },
        { name: 'ai_enabled', label: 'AI-подписи', type: 'select',
          value: s.ai_enabled === '0' ? '0' : '1',
          options: [{ value: '1', label: 'Включены' },
                    { value: '0', label: 'Выключены' }] }
      ]
    }).then(function (res) {
      if (!res) return;
      return api('/api/settings', 'PUT', {
        queue_max_parallel: parseInt(res.queue_max_parallel, 10),
        queue_max_attempts: parseInt(res.queue_max_attempts, 10),
        ai_enabled: res.ai_enabled === '1'
      }).then(function () {
        tgvToast('Настройки сохранены');
        if (typeof load === 'function') load();
      });
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
  }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
}

// -- audit log, read-only (C6) --------------------------------------------------
function tgvLoadAudit() {
  var el = document.getElementById('auditList');
  if (!el) return;
  api('/api/audit?limit=20').then(function (d) {
    var items = d.items || [];
    el.innerHTML = items.length ? items.map(function (a) {
      return '<div class="mstats">' + fmtHistoryTs(a.ts) + ' · ' +
        tgvEsc(a.action) + (a.target ? ' · ' + tgvEsc(a.target) : '') + '</div>';
    }).join('') : '<div class="mstats">Операций пока нет</div>';
  }).catch(function () {
    el.innerHTML = '<div class="mstats">Не удалось загрузить журнал</div>';
  });
}

// -- storage: disk diagnostics + safe cleanup (3.7.6 §9) -----------------
function tgvRenderStorageInfo(d) {
  if (!d) return;
  var row = function (name, o) {
    var orphan = (o && o.orphan_count) ? ' · <span style="color:var(--warn,#b26a00)">' + o.orphan_count + ' осирот.</span>' : '';
    return '<div class="mstats">' + tgvEsc(name) + ': ' + tgvSize(o ? o.bytes : 0) +
      (o && o.count != null ? ' · ' + o.count + ' фай.' : '') + orphan + '</div>';
  };
  var parts = [];
  if (isFinite(d.db_bytes)) parts.push(row('База данных', { bytes: d.db_bytes }));
  parts.push(row('Кэши медиа', d.media_cache));
  parts.push(row('Кадры', d.frames));
  if (d.restore_safety) {
    parts.push('<div class="mstats">Служебные копии: ' + tgvSize(d.restore_safety.bytes) +
      ' · ' + d.restore_safety.count + ' · можно очистить ' + d.restore_safety.prunable_count +
      ' (хранится ' + d.restore_safety.keep + ')</div>');
  }
  if (d.disk_free != null && isFinite(d.disk_free) && d.disk_free >= 0) {
    parts.push('<div class="mstats">Свободно: ' + tgvSize(d.disk_free) +
      (d.disk_total != null && isFinite(d.disk_total) && d.disk_total > 0 ? ' из ' + tgvSize(d.disk_total) : '') + '</div>');
  }
  document.getElementById('storageInfo').innerHTML = parts.join('');
}

function tgvLoadStorage() {
  var el = document.getElementById('storageInfo');
  if (!el) return;
  api('/api/storage').then(tgvRenderStorageInfo).catch(function () {
    el.innerHTML = '<div class="mstats">Хранилище недоступно</div>';
  });
}

function tgvStorageClean(mode) {
  // mode: 'preview' (dry-run) or 'run' (actually clean). Both owner-only.
  api('/api/storage/clean', 'POST', { dry_run: mode === 'preview' })
    .then(function (r) {
      var n = r.removed_count || 0;
      if (mode === 'preview') {
        tgvToast(n ? 'Можно освободить: ' + n + ' файл(ов) (кэш/кадры/служебные)' : 'Очищать нечего',
          n ? undefined : undefined);
        tgvLoadStorage();
      } else if (!window.confirm('Удалить ' + n + ' осиротевших фай(ов)? Это действие необратимо.')) {
        return;
      } else {
        tgvToast(n ? 'Освобождено: ' + n + ' фай(ов)' : 'Уже чисто');
        tgvLoadStorage();
      }
    }).catch(function (e) {
      tgvToast('Ошибка: ' + e.message, 'error');
    });
}

// 3.15.9 (owner: «кадры можно убирать в кэш, который потом при необходимости
// я смогу очистить»): full purge of one cache target. Both are pure caches —
// frames re-generate, media re-downloads; no user data is touched.
function tgvStoragePurge(which) {
  var isFrames = which === 'frames';
  var label = isFrames ? 'ВСЕ кадры' : 'ВЕСЬ media-кэш';
  var sub = isFrames
    ? 'Кадры будут пересозданы при просмотре и генерации.'
    : 'Видео будут скачаны заново при первом просмотре/генерации.';
  if (!window.confirm('Удалить ' + label + '? ' + sub)) return;
  var body = isFrames ? { frames: true } : { media_cache: true };
  api('/api/storage/purge', 'POST', body).then(function (r) {
    var freed = (r.freed_total || 0);
    tgvToast('Очищено: ' + (r.removed_count || 0) + ' файл(ов) · ' + tgvSize(freed));
    tgvLoadStorage();
  }).catch(function (e) {
    tgvToast('Ошибка: ' + e.message, 'error');
  });
}

// -- rules editor ----------------------------------------------------------
var TGV_RULE_TYPES = [
  ['allow_video', 'Видео'],
  ['allow_video_note', 'Кружок'],
  ['allow_animation', 'GIF'],
  ['allow_photo', 'Фото'],
  ['allow_document', 'Документ'],
  ['allow_album', 'Альбом'],
  ['allow_text', 'Текст']
  // allow_link is TRI-STATE (unset follows allow_text) — rendered as a
  // dedicated select below the checkbox grid, never as a binary checkbox:
  // a checkbox would silently PIN «Авто» (NULL) to false on every save.
];

var TGV_KW_MODES = [
  ['any', 'Любое'],
  ['all', 'Все'],
  ['phrase', 'Точная фраза'],
  ['regex', 'Рег. выражение']
];

var TGV_CAP_MODES = [
  ['keep', 'Сохранить'],
  ['replace', 'Заменить'],
  ['prepend', 'Добавить в начало'],
  ['append', 'Добавить в конец'],
  ['remove', 'Удалить подпись']
];

function tgvOptions(pairs, current) {
  return pairs.map(function (p) {
    return '<option value="' + p[0] + '"' +
      (String(current) === p[0] ? ' selected' : '') + '>' + p[1] + '</option>';
  }).join('');
}

function tgvNumField(key, label, valueRev, extra) {
  var v = valueRev == null ? '' : valueRev;
  return '<label class="numfield"><span>' + tgvEsc(label) + '</span>' +
    '<input type="number" inputmode="numeric" data-k="' + key + '"' +
    (extra ? ' ' + extra : '') + ' value="' + tgvEsc(v) + '" placeholder="—"></label>';
}

function tgvRulesFormHtml(r) {
  r = r || {};
  var typeHTML = TGV_RULE_TYPES.map(function (t) {
    return '<label class="chk"><input type="checkbox" data-k="' + t[0] + '"' +
      (r[t[0]] ? ' checked' : '') + '><span>' + t[1] + '</span></label>';
  }).join('');
  return '<div class="card" style="margin:8px 0"><b>Типы контента</b>' +
      '<div class="chkgrid">' + typeHTML + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Ссылки</b>' +
      '<select data-k="allow_link">' +
        '<option value="auto"' + (r.allow_link == null ? ' selected' : '') + '>Авто (как текст)</option>' +
        '<option value="1"' + (r.allow_link === true ? ' selected' : '') + '>Вкл</option>' +
        '<option value="0"' + (r.allow_link === false ? ' selected' : '') + '>Выкл</option>' +
      '</select></div>' +
    '<div class="card" style="margin:8px 0"><b>Длительность (сек)</b>' +
      '<div class="numgrid">' + tgvNumField('min_duration', 'мин', r.min_duration) +
      tgvNumField('max_duration', 'макс', r.max_duration) + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Размер (байт)</b>' +
      '<div class="numgrid">' + tgvNumField('min_size', 'мин', r.min_size) +
      tgvNumField('max_size', 'макс', r.max_size) + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Разрешение (макс. сторона)</b>' +
      '<div class="numgrid">' + tgvNumField('min_resolution', 'мин', r.min_resolution) +
      tgvNumField('max_resolution', 'макс', r.max_resolution) + '</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Файлы (для документов)</b>' +
      '<div class="fieldrow"><span>Расширения</span>' +
      '<input type="text" data-k="file_exts" value="' +
      tgvEsc(r.file_exts || '') + '" placeholder="mp4, mkv (пусто = без фильтра)"></div>' +
      '<div class="fieldrow"><span>MIME-типы</span>' +
      '<input type="text" data-k="file_mimes" value="' +
      tgvEsc(r.file_mimes || '') + '" placeholder="video/mp4, image/* (пусто = без фильтра)"></div>' +
      '<div class="hint">Фильтруется имя файла и фактический MIME из Telegram. ' +
      'Сообщения без имени файла при заданном фильтре не пропускаются.</div></div>' +
    '<div class="card" style="margin:8px 0"><b>Ключевые слова</b>' +
      '<div class="fieldrow"><span>Включать</span>' +
      '<input type="text" data-k="include_keywords" value="' +
      tgvEsc(r.include_keywords || '') + '" placeholder="через запятую"></div>' +
      '<div class="fieldrow"><span>Исключать</span>' +
      '<input type="text" data-k="exclude_keywords" value="' +
      tgvEsc(r.exclude_keywords || '') + '" placeholder="через запятую"></div>' +
      '<div class="fieldrow"><span>Режим</span>' +
      '<select data-k="keyword_mode">' + tgvOptions(TGV_KW_MODES, r.keyword_mode) +
      '</select></div></div>' +
    '<div class="card" style="margin:8px 0"><b>Подпись</b>' +
      '<div class="fieldrow"><span>Режим</span>' +
      '<select data-k="caption_mode">' + tgvOptions(TGV_CAP_MODES, r.caption_mode) +
      '</select></div>' +
      '<div class="fieldrow"><span>Шаблон</span>' +
      '<textarea data-k="caption_template" rows="2" ' +
      'placeholder="{source_title} · {date}">' +
      tgvEsc(r.caption_template || '') + '</textarea>' +
      '<div class="hint">Форматирование Telegram поддерживается: '
      + '<b>**жирный**</b>, *курсив*, __подчёркивание__, ~~зачёркнутый~~, '
      + '`код`, [текст](ссылка). Как в редакторе поста.</div></div>' +
      '<div class="hint" id="rulePreview">Предпросмотр появится после нажатия кнопки</div>' +
      '</div>' +
    '<div class="toolbar"><button type="button" class="ghost" id="rulePreviewBtn">' +
      'Предпросмотр</button><button type="button" id="ruleSaveBtn">Сохранить</button></div>';
}

function tgvRulesPaneHeadHtml() {
  return '<div class="panehead"><b>Правила обработки</b>' +
    '<button type="button" class="iconbtn" data-rulesave aria-label="Сохранить правила" ' +
    'title="Сохранить правила">✓</button>' +
    '<button type="button" class="iconbtn" data-oprefresh="rules" ' +
    'aria-label="Обновить раздел" title="Обновить">⟳</button></div>';
}

function tgvRulesPaneHtml() {
  return tgvRulesPaneHeadHtml() +
    '<div class="card" style="margin:8px 0">' +
      '<div class="fieldrow"><span>Уровень правил</span>' +
      '<select id="ruleScope">' +
        '<option value="global">Все источники</option>' +
        '<option value="category">Одна категория</option>' +
        '<option value="source">Один источник</option>' +
      '</select></div>' +
      '<div id="ruleScopeSel" class="fieldrow"></div>' +
      '<div class="hint">Правила источника главнее правил категории, ' +
      'категория главнее глобальных.</div>' +
    '</div>' +
    '<div id="ruleForm"><div class="empty">Загрузка правил…</div></div>';
}

function tgvRenderRules(state) {
  state = state || {};
  var cats = state.categories || [];
  var srcs = state.sources || [];
  var el = document.getElementById('ops-rules');
  el.innerHTML = tgvRulesPaneHtml();
  var scope = document.getElementById('ruleScope');
  scope.onchange = function () { tgvRulesScope(scope.value, cats, srcs); };
  tgvRulesScope(scope.value, cats, srcs);
}

function tgvRulesScope(v, cats, srcs) {
  var sel = document.getElementById('ruleScopeSel');
  if (!sel) return;
  if (v === 'category') {
    sel.innerHTML = '<select id="ruleCat"><option value="">Выберите категорию</option>' +
      cats.map(function (c) {
        return '<option value="' + c.id + '">' + tgvEsc(c.name) + '</option>';
      }).join('') + '</select>';
    document.getElementById('ruleCat').onchange = function () {
      if (this.value) tgvLoadRules('category', this.value);
    };
  } else if (v === 'source') {
    sel.innerHTML = '<select id="ruleSrc"><option value="">Выберите источник</option>' +
      srcs.map(function (s) {
        return '<option value="' + s.id + '">' + tgvEsc(s.title) + '</option>';
      }).join('') + '</select>';
    document.getElementById('ruleSrc').onchange = function () {
      if (this.value) tgvLoadRules('source', this.value);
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
  var form = document.getElementById('ruleForm');
  form.innerHTML = tgvSkeleton(2);
  api(path).then(function (d) {
    tgvRulesForm(scope, id, (d && d.rules) ? d.rules : d);
  }).catch(function (e) {
    form.innerHTML = '<div class="tgv-state" data-testid="rules-error">' +
      '<span class="tgv-ico">⚠️</span><b>Не удалось загрузить правила</b>' +
      '<p>' + tgvEsc(e.message) + '</p></div>';
  });
}

function tgvRulesForm(scope, id, r) {
  var form = document.getElementById('ruleForm');
  form.innerHTML = tgvRulesFormHtml(r);
  document.getElementById('rulePreviewBtn').addEventListener('click', function () {
    tgvRulesPreview();
  });
  document.getElementById('ruleSaveBtn').addEventListener('click', function () {
    tgvRulesSave(scope, id);
  });
}

function tgvCollectRules() {
  var form = document.getElementById('ruleForm');
  var out = {};
  var nodes = form.querySelectorAll('[data-k]');
  for (var i = 0; i < nodes.length; i++) {
    var n = nodes[i];
    if (n.type === 'checkbox') out[n.dataset.k] = n.checked;
    else out[n.dataset.k] = n.value;
  }
  return out;
}

function tgvRulesPreview() {
  var r = tgvCollectRules();
  var body = {
    caption_mode: r.caption_mode,
    caption_template: r.caption_template,
    original: 'Текст исходной подписи',
    source_title: 'ПримерКанал',
    source_username: 'example',
    category: 'Категория'
  };
  api('/api/rules/preview', 'POST', body).then(function (d) {
    var el = document.getElementById('rulePreview');
    if (!el) return;
    // 3.15.5: render the SAME safe HTML the server produces for delivery
    // (d.html from /api/rules/preview) — preview == what Telegram receives.
    el.innerHTML = (d.html != null) ? d.html : tgvEsc('Итог: ' + (d.preview || '—'));
    el.style.color = 'var(--txt)';
  }).catch(function () { toast('Не удалось построить предпросмотр', 'error'); });
}

function tgvRulesSave(scope, id) {
  var body = tgvCollectRules();
  // allow_link tri-state: the select yields "auto"/"1"/"0"; "auto" is sent
  // as the explicit "auto" marker (server stores the UNSET state instead of
  // pinning false).
  body.allow_link = body.allow_link === '1' ? true
    : body.allow_link === '0' ? false : 'auto';
  ['min_duration', 'max_duration', 'min_size', 'max_size',
    'min_resolution', 'max_resolution'].forEach(function (k) {
    if (body[k] === '' || body[k] == null) body[k] = null;
    else {
      // parseInt WITHOUT the `|| null` trap: an entered 0 is a legitimate
      // limit (e.g. min_duration=0) and must survive the save.
      var v = parseInt(body[k], 10);
      body[k] = isNaN(v) ? null : v;
    }
  });
  var path = scope === 'global' ? '/api/rules/global'
    : scope === 'category' ? '/api/rules/category/' + id
    : '/api/rules/source/' + id;
  api(path, 'PUT', body).then(function () {
    toast('Правила сохранены');
    tgvLoadRules(scope, id);
  }).catch(function (e) { toast('Ошибка сохранения: ' + e.message, 'error'); });
}
// -- panes and interaction --------------------------------------------------
// 3.15.3: эти вкладки скрыты в меню «Ещё» (компактная нижняя навигация).
var TGV_SECONDARY = ['monitor', 'rules', 'topics', 'backup', 'accounts', 'access'];
// 3.15.3: состояние очереди между перезагрузками — фильтр статусов и
// сколько строк уже загружено (кнопка «Показать раньние»). 
var TGV_QUEUE = { status: '', items: [], counts: {}, paused: false, loadingMore: false };
var TGV_PANES = {
  queue: { title: 'Очередь', path: '/api/queue', render: tgvRenderQueue,
    query: function () {
      return TGV_QUEUE.status ? '?status=' + encodeURIComponent(TGV_QUEUE.status) : '';
    } },
  // 3.9.0 / FR-09: global "Предыдущие посты". Rendered by tgvPosts (loaded
  // later) via the tab click handler, same delegation pattern as accounts.
  posts: { title: 'Посты', path: null, render: function (el) {
    if (window.tgvPosts && tgvPosts.loadAllPosts) tgvPosts.loadAllPosts();
  } },
  history: { title: 'История', path: '/api/events?limit=50', render: tgvRenderHistory },
  monitor: { title: 'Мониторинг', path: '/api/monitoring', render: tgvRenderMonitor },
  rules: { title: 'Правила обработки', path: null, render: null },
  backup: { title: 'Резервные копии', path: '/api/backup', render: tgvRenderBackup },
  // 3.7.0: multi-account section. Rendered by tgvPosts (loaded later), so the
  // loader delegates to it when present.
  accounts: { title: 'Аккаунты', path: null, render: function (el) {
    if (window.tgvPosts && tgvPosts.loadAccounts) tgvPosts.loadAccounts();
  } },
  // 3.7.5: access (allow-list) management. Owner-only; rendered by tgvPosts
  // (loaded later), same delegation pattern as the accounts pane above.
  access: { title: 'Доступ', path: null, render: function (el) {
    if (window.tgvPosts && tgvPosts.loadAccess) tgvPosts.loadAccess();
  } },
  // 3.10.0 / FR-08: first-class routing destinations (Topics). Real API path,
  // so the generic loader fetches /api/topics and renders the list + CRUD.
  topics: { title: 'Топики', path: '/api/topics', render: tgvRenderTopics }
};

function tgvToast(msg, kind) {
  if (typeof toast === 'function') { toast(msg, kind); return; }
  if (typeof window !== 'undefined' && window.tgvUI && tgvUI.toast) tgvUI.toast(msg, kind);
}

function tgvPaneEl(id) {
  return document.getElementById('ops-' + id);
}

function tgvPaneHeadHtml(id, title) {
  return '<div class="panehead"><b>' + tgvEsc(title) + '</b>' +
    '<button type="button" class="iconbtn" data-oprefresh="' + id +
    '" aria-label="Обновить раздел" title="Обновить">⟳</button></div>';
}

// Backend errors are English diagnostics for the log. The panel shows the owner
// what to do next, and keeps the raw text out of the main path.
function tgvErrorText(msg) {
  if (typeof explainError === 'function') return explainError(msg);
  var s = String(msg == null ? '' : msg);
  if (/expired init data/i.test(s)) {
    return 'Сессия Telegram истекла. Откройте Mini App заново из чата с ботом.';
  }
  if (/missing init data|bad signature|no trusted bot tokens/i.test(s)) {
    return 'Нет доступа. Откройте Mini App из чата с ботом — вход выполняется автоматически.';
  }
  if (/failed to fetch|networkerror|load failed/i.test(s)) {
    return 'Нет связи с сервером. Проверьте интернет и повторите.';
  }
  if (/method not allowed/i.test(s)) return 'Это действие здесь недоступно.';
  if (/^not found$/i.test(s)) return 'Раздел не найден. Обновите приложение.';
  if (/^internal server error$/i.test(s) || /\b50[0-9]\b/.test(s)) {
    return 'Сервер ответил ошибкой. Повторите через минуту.';
  }
  return s;
}

function tgvLoad(id) {
  var conf = TGV_PANES[id];
  var el = tgvPaneEl(id);
  if (!conf || !el) return;
  if (!conf.path) {
    var bareState = (typeof window !== 'undefined' && window.tgvState) || {};
    tgvRenderRules(bareState);
    return;
  }
  el.innerHTML = tgvPaneHeadHtml(id, conf.title) + tgvSkeleton(3);
  api(conf.path + (typeof conf.query === 'function' ? conf.query() : '')).then(function (d) {
    conf.render(d);
    // 3.13.0 T9.3: re-apply a pending topic preview after the fetch (a
    // queue-row click lands here while the pane is loading).
    if (id === 'topics' && TGV_TOPICS.previewId != null && !TGV_TOPICS.formOpen) {
      tgvTopicsRerender();
    }
  }).catch(function (e) {
    el.innerHTML = tgvPaneHeadHtml(id, conf.title) +
      '<div class="tgv-state" data-testid="pane-error">' +
      '<span class="tgv-ico">⚠️</span><b>Не удалось загрузить</b>' +
      '<p>' + tgvEsc(tgvErrorText(e.message)) + '</p>' +
      '<button type="button" class="ghost" data-oprefresh="' + id + '">' +
      'Повторить</button></div>';
    tgvToast('Ошибка загрузки: ' + tgvErrorText(e.message), 'error');
  });
}

function tgvShow(tab) {
  var srcs = document.getElementById('view-srcs');
  if (srcs) srcs.hidden = (tab !== 'srcs');
  var nav = document.getElementById('tabnav');
  if (nav) {
    var btns = nav.querySelectorAll('button');
    for (var i = 0; i < btns.length; i++) {
      var on = btns[i].dataset.tab === tab;
      btns[i].classList.toggle('on', on);
      btns[i].setAttribute('aria-selected', on ? 'true' : 'false');
    }
  }
  // 3.15.3: второстепенные вкладки живут в меню «Ещё» (#moreSheet) — их
  // состояние и подсветка самой кнопки «Ещё» обновляются здесь же.
  var sheet = document.getElementById('moreSheet');
  if (sheet) {
    var sbtns = sheet.querySelectorAll('button[data-tab]');
    for (var s = 0; s < sbtns.length; s++) {
      var son = sbtns[s].dataset.tab === tab;
      sbtns[s].classList.toggle('on', son);
      sbtns[s].setAttribute('aria-selected', son ? 'true' : 'false');
    }
  }
  var moreBtn = document.getElementById('tab-more');
  if (moreBtn) {
    var secondary = TGV_SECONDARY.indexOf(tab) >= 0;
    moreBtn.classList.toggle('on', secondary);
  }
  var ids = Object.keys(TGV_PANES);
  for (var j = 0; j < ids.length; j++) {
    var el = tgvPaneEl(ids[j]);
    if (el) el.hidden = (tab !== ids[j]);
  }
  if (tab !== 'srcs') tgvLoad(tab);
  if (typeof window !== 'undefined' && window.tgvUI && tgvUI.buzz) tgvUI.buzz('light');
  if (typeof window !== 'undefined' && window.scrollTo) window.scrollTo(0, 0);
}
// -- delegated actions ------------------------------------------------------
function tgvHistoryMore(btn) {
  var before = TGV_HISTORY.items.length;
  if (btn) { btn.disabled = true; btn.textContent = 'Загрузка…'; }
  api('/api/events?limit=' + TGV_HISTORY.limit + '&offset=' + before).then(function (d) {
    TGV_HISTORY.items = TGV_HISTORY.items.concat(d.items || []);
    if (d.total != null) TGV_HISTORY.total = d.total;
    tgvRenderHistory({});
  }).catch(function (e) {
    if (btn) { btn.disabled = false; btn.textContent = 'Показать ещё'; }
    tgvToast('Не удалось загрузить ещё: ' + e.message, 'error');
  });
}

function tgvRulesSaveFromHead() {
  var btn = document.getElementById('ruleSaveBtn');
  if (btn) { btn.click(); return; }
  tgvToast('Правила ещё загружаются');
}

function tgvHistoryToggle() {
  TGV_HISTORY.problems = !TGV_HISTORY.problems;
  tgvRenderHistory({});
}

// -- topics (3.10.0 / FR-08) ------------------------------------------------
// First-class routing destinations. The preview uses the SAME evaluate() the
// send path uses (app/core/topics.py), so what you see is what gets delivered.
var TGV_TOPICS = { list: [], mode: 'legacy', editId: null, formOpen: false,
                   previewId: null, mediaType: 'video', activity: null };

function tgvTopicTypes(policy) {
  var names = { allow_video: 'видео', allow_video_note: 'видео-заметки',
    allow_animation: 'GIF/MP4', allow_photo: 'фото', allow_document: 'документы',
    allow_album: 'альбомы', allow_text: 'текст', allow_link: 'ссылки' };
  var keys = ['allow_video', 'allow_video_note', 'allow_animation', 'allow_photo',
    'allow_document', 'allow_album', 'allow_text', 'allow_link'];
  return keys.map(function (k) {
    var v = policy ? policy[k] : undefined;
    var c = v ? 'background:rgba(45,150,90,.15);color:var(--ok,#1a7f37)' :
              'background:rgba(120,120,120,.15);color:var(--muted,#8a8a8a)';
    return '<span style="display:inline-block;padding:1px 6px;border-radius:6px;font-size:11px;margin:1px 2px 1px 0;' + c + '">' + names[k] + '</span>';
  }).join(' ');
}

function tgvTopicById(id) {
  for (var i = 0; i < TGV_TOPICS.list.length; i++) if (TGV_TOPICS.list[i].id === id) return TGV_TOPICS.list[i];
  return null;
}

function tgvTopicSrcName(id) {
  var list = (window.tgvState && window.tgvState.sources) || [];
  for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i].title || ('#' + id);
  return '#' + id;
}

function tgvTopicCard(t) {
  var dest = (t.chat_id ? t.chat_id : 'цель по умолчанию') +
    (t.topic_id != null ? ' / #' + t.topic_id : '');
  var scope = [];
  // 3.15.3: человекочитаемые имена источников вместо «голых» id.
  if (t.source_ids && t.source_ids.length) {
    scope.push('источники: ' + t.source_ids.map(tgvTopicSrcName).join(', '));
  }
  if (t.category_ids && t.category_ids.length) scope.push('категории: ' + t.category_ids.join(', '));
  if (!scope.length) scope.push('все источники');
  return '<div class="mstats tgv-topic" data-testid="topic-card-' + t.id + '">' +
    '<div class="statrow"><b>' + tgvEsc(t.name) + '</b> ' +
    tgvPill(t.enabled ? 'вкл' : 'выкл', t.enabled ? 'ok' : 'muted') +
    '<span>приоритет ' + (t.priority || 0) + '</span></div>' +
    '<div>→ ' + tgvEsc(String(dest)) + '</div>' +
    '<div>' + scope.join(' · ') + '</div>' +
    '<div>' + tgvTopicTypes(t.policy) + '</div>' +
    '<div class="toolbar">' +
    '<button type="button" class="ghost" data-topics-edit="' + t.id + '">✎ Изменить</button>' +
    '<button type="button" class="ghost" data-topics-preview="' + t.id + '">👁 Предпросмотр</button>' +
    '<button type="button" class="ghost" data-topics-toggle="' + t.id + '">' + (t.enabled ? '⏻ Выкл' : '⏻ Вкл') + '</button>' +
    '<button type="button" class="ghost" data-topics-del="' + t.id + '">🗑 Удалить</button>' +
    '</div></div>';
}

function tgvTopicFormHtml() {
  var e = (TGV_TOPICS.editId != null) ? tgvTopicById(TGV_TOPICS.editId) : {};
  var p = (e && e.policy) || {};
  function chk(k, label) {
    var on = (p[k] == null) ? true : !!p[k];
    return '<label class="tgv-chk"><input type="checkbox" data-tpf="' + k + '"' +
      (on ? ' checked' : '') + '>' + label + '</label>';
  }
  function num(k, label, val) {
    return '<label>' + label + ' <input type="number" data-tpf="' + k + '" value="' +
      (val == null ? '' : val) + '"></label>';
  }
  function sel(k, label, opts, cur) {
    // opts: flat values or [value, label] pairs (e.g. TGV_CAP_MODES).
    return '<label>' + label + ' <select data-tpf="' + k + '">' + opts.map(function (m) {
      var v = Array.isArray(m) ? m[0] : m;
      var t = Array.isArray(m) ? m[1] : m;
      var def = Array.isArray(opts[0]) ? opts[0][0] : opts[0];
      return '<option value="' + v + '"' + ((cur == null ? def : cur) === v ? ' selected' : '') + '>' + t + '</option>';
    }).join('') + '</select></label>';
  }
  return '<form id="topicForm" class="tgv-form">' +
    '<h4>' + (TGV_TOPICS.editId != null ? 'Редактирование: ' + tgvEsc(e.name || '') : 'Новый топик') + '</h4>' +
    // 3.15.3: форма сгруппирована по смыслу (было полотно из 20 полей).
    '<fieldset><legend>Куда доставлять</legend>' +
    '<label>Название <input data-tpf="name" value="' + tgvEsc(e.name || '') + '" required></label>' +
    '<label>Chat ID (пусто = цель по умолчанию) <input type="number" data-tpf="chat_id" value="' + (e.chat_id == null ? '' : e.chat_id) + '"></label>' +
    '<label>Forum Topic ID (пусто = без темы) <input type="number" data-tpf="topic_id" value="' + (e.topic_id == null ? '' : e.topic_id) + '"></label>' +
    '<label>Приоритет (больше = выше) <input type="number" data-tpf="priority" value="' + (e.priority == null ? 0 : e.priority) + '"></label>' +
    '<label class="tgv-chk"><input type="checkbox" data-tpf="enabled"' +
      (e.enabled == null || e.enabled ? ' checked' : '') + '> Включён</label>' +
    '</fieldset>' +
    '<fieldset><legend>На какие посты действует</legend>' +
    '<label>Источники (id через запятую; пусто = все) <input data-tpf="source_ids" value="' + tgvEsc((e.source_ids || []).join(',')) + '"></label>' +
    '<label>Категории (id через запятую; пусто = все) <input data-tpf="category_ids" value="' + tgvEsc((e.category_ids || []).join(',')) + '"></label>' +
    '<div class="tgv-chks">' +
    chk('allow_video', 'видео') + chk('allow_video_note', 'видео-заметки') +
    chk('allow_animation', 'GIF/MP4') + chk('allow_photo', 'фото') +
    chk('allow_document', 'документы') + chk('allow_album', 'альбомы') +
    chk('allow_text', 'текст') + '</div>' +
    '<label>Ссылки <select data-tpf="allow_link">' +
      '<option value="auto"' + (p.allow_link == null ? ' selected' : '') + '>Авто (как текст)</option>' +
      '<option value="1"' + (p.allow_link === true ? ' selected' : '') + '>Вкл</option>' +
      '<option value="0"' + (p.allow_link === false ? ' selected' : '') + '>Выкл</option>' +
    '</select></label>' +
    '<label>Расширения файлов (через запятую) <input data-tpf="file_exts" value="' + tgvEsc(p.file_exts || '') + '" placeholder="mp4, mkv"></label>' +
    '<label>MIME-типы (через запятую) <input data-tpf="file_mimes" value="' + tgvEsc(p.file_mimes || '') + '" placeholder="video/mp4, image/*"></label>' +
    num('min_duration', 'Мин. длительность (с)', p.min_duration) +
    num('max_duration', 'Макс. длительность (с)', p.max_duration) +
    num('min_size', 'Мин. размер (Б)', p.min_size) +
    num('max_size', 'Макс. размер (Б)', p.max_size) +
    num('min_resolution', 'Мин. разрешение', p.min_resolution) +
    num('max_resolution', 'Макс. разрешение', p.max_resolution) +
    '<label>Ключевые слова (включать) <input data-tpf="include_keywords" value="' + tgvEsc(p.include_keywords || '') + '"></label>' +
    '<label>Ключевые слова (исключать) <input data-tpf="exclude_keywords" value="' + tgvEsc(p.exclude_keywords || '') + '"></label>' +
    sel('keyword_mode', 'Режим ключевых слов', TGV_KW_MODES, p.keyword_mode) +
    '</fieldset>' +
    '<fieldset><legend>Подпись</legend>' +
    sel('caption_mode', 'Подпись', TGV_CAP_MODES, p.caption_mode) +
    '<label>Шаблон подписи <input data-tpf="caption_template" value="' + tgvEsc(p.caption_template || '') + '"></label>' +
    '<div class="hint">Форматирование Telegram поддерживается: '
    + '<b>**жирный**</b>, *курсив*, __подчёркивание__, ~~зачёркнутый~~, '
    + '`код`, [текст](ссылка).</div>' +
    '</fieldset>' +
    '<div class="toolbar">' +
    '<button type="submit" class="btn">' + (TGV_TOPICS.editId != null ? 'Сохранить' : 'Создать') + '</button>' +
    '<button type="button" class="ghost" data-topics-closeform>Отмена</button></div></form>';
}

function tgvTopicPreviewHtml() {
  var t = tgvTopicById(TGV_TOPICS.previewId);
  return '<div class="mstats" data-testid="topic-preview" id="topicPreview">' +
    '<div class="statrow"><b>Предпросмотр: ' + tgvEsc(t ? t.name : '') + '</b></div>' +
    tgvTopicActivityHtml() +
    '<label>Тип контента <select id="topicPreviewType">' +
    ['video', 'video_note', 'animation', 'photo', 'document', 'album', 'other', 'link']
      .map(function (m) { return '<option value="' + m + '"' + (TGV_TOPICS.mediaType === m ? ' selected' : '') + '>' + m + '</option>'; }).join('') +
    '</select></label>' +
    '<label>Текст/капшион <input id="topicPreviewText" value="" placeholder="(необязательно)"></label>' +
    '<div class="toolbar"><button type="button" class="btn" data-topics-runpreview="' + TGV_TOPICS.previewId + '">Проверить</button></div>' +
    '<div id="topicPreviewResult" class="mstats" style="margin-top:8px">—</div></div>';
}

// 3.13.0 T7.1/T7.2 (FR-08): what this Topic actually received — delivered
// count + the last errors (including delivery_unknown) from the real event
// stream (no synthetic data: only rows tagged with this destination).
function tgvTopicActivityHtml() {
  var a = TGV_TOPICS.activity;
  if (!a) {
    return '<div data-testid="topic-activity" class="hint" style="margin:4px 0">Загрузка истории…</div>';
  }
  function row(e) {
    var when = new Date(Number(e.ts) * 1000).toLocaleString();
    var what = (e.source_title || '') + (e.tg_msg_id ? ' · msg ' + e.tg_msg_id : '');
    var extra = tgvEsc(e.error || e.detail || '');
    var tone = (e.status === 'delivery_unknown') ? 'warn' : 'bad';
    return '<div class="qrow" style="padding:4px 0"><div class="statrow">' +
      tgvPill(tgvEsc(e.status || 'error'), tone) +
      '<span>' + tgvEsc(when) + '</span></div>' +
      (what ? '<div class="hint">' + tgvEsc(what) + '</div>' : '') +
      (extra ? '<div class="hint">' + extra + '</div>' : '') + '</div>';
  }
  var errs = (a.recent_errors || []).slice(0, 10).map(row).join('');
  return '<div data-testid="topic-activity" class="mstats" style="margin:4px 0">' +
    '<div class="statrow"><b>Доставлено: ' + a.delivered_count + '</b> ' +
    '<span class="hint">ошибок: ' + a.error_count + ' · неуверенных: ' + a.unknown_count + '</span></div>' +
    (errs ? '<details><summary>Последние ошибки</summary>' + errs + '</details>' : '') +
    '</div>';
}

function tgvTopicCollect(form) {
  var out = {};
  var nodes = form.querySelectorAll('[data-tpf]');
  for (var i = 0; i < nodes.length; i++) {
    var n = nodes[i], k = n.dataset.tpf;
    out[k] = (n.type === 'checkbox') ? n.checked : n.value;
  }
  var ids = function (v) {
    return String(v || '').split(',').map(function (s) { s = s.trim(); return s === '' ? null : parseInt(s, 10); })
      .filter(function (x) { return x !== null && !isNaN(x); });
  };
  var num = function (k) { var v = out[k]; v = (v === '' || v == null) ? null : parseInt(v, 10); return (v == null || isNaN(v)) ? null : v; };
  var str = function (k) { var v = out[k]; return (v == null || v === '') ? null : String(v); };
  return {
    name: out.name, enabled: !!out.enabled,
    chat_id: num('chat_id'), topic_id: num('topic_id'), priority: num('priority') || 0,
    source_ids: ids(out.source_ids), category_ids: ids(out.category_ids),
    allow_video: out.allow_video, allow_video_note: out.allow_video_note,
    allow_animation: out.allow_animation, allow_photo: out.allow_photo,
    allow_document: out.allow_document, allow_album: out.allow_album,
    allow_text: out.allow_text,
    // tri-state: "auto" -> null (follow allow_text); "1"/"0" -> true/false
    allow_link: out.allow_link === '1' ? true : out.allow_link === '0' ? false : null,
    file_exts: str('file_exts'), file_mimes: str('file_mimes'),
    min_duration: num('min_duration'), max_duration: num('max_duration'),
    min_size: num('min_size'), max_size: num('max_size'),
    min_resolution: num('min_resolution'), max_resolution: num('max_resolution'),
    include_keywords: str('include_keywords'), exclude_keywords: str('exclude_keywords'),
    keyword_mode: str('keyword_mode'), caption_mode: str('caption_mode'),
    caption_template: str('caption_template')
  };
}

function tgvRenderTopics(d) {
  d = d || {};
  TGV_TOPICS.list = d.topics || [];
  TGV_TOPICS.mode = d.routing_mode || 'legacy';
  var mode = TGV_TOPICS.mode;
  var modePill = (mode === 'topics') ? tgvPill('режим: Топики', 'ok') : tgvPill('режим: legacy (одна цель)', 'muted');
  var modeBtn = '<button type="button" class="ghost" data-topics-mode="' + (mode === 'topics' ? 'legacy' : 'topics') + '">' +
    (mode === 'topics' ? 'Вернуться в legacy' : 'Включить режим Топиков') + '</button>';
  var head = tgvPaneHeadHtml('topics', 'Топики') +
    '<div class="statrow">' + modePill +
    '<span>Legacy — как раньше (одна цель + категория). Топики — гибкая маршрутизация по типу/фильтрам.</span></div>' +
    // 3.15.3: короткая памятка «что для чего» — раньше вкладка ничего не
    // объясняла и была непонятна даже владельцу.
    '<div class="statrow"><span class="hint">Топик = куда доставлять (чат и тема форума) + какие посты брать. ' +
    'Пост уходит в первый включённый топик, где проходит все фильтры; при одинаковом — по приоритету (больше = выше). ' +
    'Пустые «источники/категории» = действует на всё. «Предпросмотр» показывает, попадёт ли пост в топик, без отправки.</span></div>' +
    '<div class="toolbar">' +
    '<button type="button" class="btn" data-topics-new>＋ Новый топик</button>' + modeBtn + '</div>';
  var form = TGV_TOPICS.formOpen ? tgvTopicFormHtml() : '';
  var cards = TGV_TOPICS.list.map(tgvTopicCard).join('');
  if (!cards) cards = tgvEmpty('Топиков пока нет. Создайте первый — и при необходимости включите режим Топиков.');
  var preview = (TGV_TOPICS.previewId != null) ? tgvTopicPreviewHtml() : '';
  tgvPaneEl('topics').innerHTML = head + form + cards + preview;
}

// re-render the topics pane from cached state (no fetch) — used by form open/close
function tgvTopicsRerender() { tgvRenderTopics({ topics: TGV_TOPICS.list, routing_mode: TGV_TOPICS.mode }); }

// -- topics: delegated handlers (3.10.0 / FR-08) --------------------------
// 3.15.3: фильтры очереди (select) — change-событие не проходит через
// click-делегат, поэтому свой слушатель.
document.addEventListener('change', function (ev) {
  if (ev.target && ev.target.id === 'qFilter') {
    TGV_QUEUE.status = ev.target.value;
    tgvLoad('queue');
  }
});

document.addEventListener('submit', function (ev) {
  if (ev.target && ev.target.id === 'topicForm') {
    ev.preventDefault();
    var body = tgvTopicCollect(ev.target);
    if (!body.name || !body.name.trim()) { tgvToast('Название обязательно', 'error'); return; }
    var editId = TGV_TOPICS.editId;
    var req = (editId != null) ? api('/api/topics/' + editId, 'PATCH', body)
                               : api('/api/topics', 'POST', body);
    req.then(function () {
      TGV_TOPICS.editId = null; TGV_TOPICS.formOpen = false;
      tgvToast(editId != null ? 'Топик обновлён' : 'Топик создан');
      tgvLoad('topics');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
  }
});

document.addEventListener('change', function (ev) {
  if (ev.target && ev.target.id === 'topicPreviewType') TGV_TOPICS.mediaType = ev.target.value;
});

document.addEventListener('click', function (ev) {
  var t;
  if ((t = ev.target.closest('[data-topics-new]'))) {
    TGV_TOPICS.editId = null; TGV_TOPICS.formOpen = true; TGV_TOPICS.previewId = null; tgvTopicsRerender(); return;
  }
  if ((t = ev.target.closest('[data-topics-closeform]'))) {
    TGV_TOPICS.editId = null; TGV_TOPICS.formOpen = false; tgvTopicsRerender(); return;
  }
  if ((t = ev.target.closest('[data-topics-edit]'))) {
    TGV_TOPICS.editId = parseInt(t.dataset.topicsEdit, 10); TGV_TOPICS.formOpen = true; TGV_TOPICS.previewId = null; tgvTopicsRerender(); return;
  }
  if ((t = ev.target.closest('[data-topics-preview]'))) {
    TGV_TOPICS.previewId = parseInt(t.dataset.topicsPreview, 10); TGV_TOPICS.formOpen = false;
    TGV_TOPICS.activity = null; tgvTopicsRerender();
    (function (id) { /* pre-run a default preview */
      api('/api/topics/' + id + '/preview', 'POST', { media_type: TGV_TOPICS.mediaType, text: '', meta: {} })
        .then(function (r) { var el = document.getElementById('topicPreviewResult');
          if (el) el.innerHTML = tgvTopicPreviewResultHtml(r); }).catch(function () {});
    })(TGV_TOPICS.previewId);
    // 3.13.0 T7.1/T7.2: the topic's REAL activity + error history.
    api('/api/topics/' + TGV_TOPICS.previewId + '/activity', 'GET')
      .then(function (a) { TGV_TOPICS.activity = a; tgvTopicsRerender(); })
      .catch(function () { TGV_TOPICS.activity = null; });
    return;
  }
  if ((t = ev.target.closest('[data-topics-runpreview]'))) {
    var pid = parseInt(t.dataset.topicsRunpreview, 10);
    var ptext = (document.getElementById('topicPreviewText') || {}).value || '';
    api('/api/topics/' + pid + '/preview', 'POST', { media_type: TGV_TOPICS.mediaType, text: ptext, meta: {} })
      .then(function (r) { var el = document.getElementById('topicPreviewResult'); if (el) el.innerHTML = tgvTopicPreviewResultHtml(r); })
      .catch(function (e) { var el2 = document.getElementById('topicPreviewResult'); if (el2) el2.textContent = 'Ошибка: ' + e.message; });
    return;
  }
  if ((t = ev.target.closest('[data-topics-toggle]'))) {
    var tid = parseInt(t.dataset.topicsToggle, 10), cur = tgvTopicById(tid);
    if (!cur) return;
    var p2 = cur.policy || {};
    var nb = { name: cur.name, enabled: !cur.enabled, chat_id: cur.chat_id, topic_id: cur.topic_id,
      priority: cur.priority || 0, source_ids: cur.source_ids || [], category_ids: cur.category_ids || [],
      allow_video: p2.allow_video, allow_video_note: p2.allow_video_note, allow_animation: p2.allow_animation,
      allow_photo: p2.allow_photo, allow_document: p2.allow_document, allow_album: p2.allow_album,
      allow_text: p2.allow_text, allow_link: p2.allow_link,
      file_exts: p2.file_exts || null, file_mimes: p2.file_mimes || null,
      min_duration: p2.min_duration, max_duration: p2.max_duration, min_size: p2.min_size, max_size: p2.max_size,
      min_resolution: p2.min_resolution, max_resolution: p2.max_resolution,
      include_keywords: p2.include_keywords, exclude_keywords: p2.exclude_keywords,
      keyword_mode: p2.keyword_mode, caption_mode: p2.caption_mode, caption_template: p2.caption_template };
    api('/api/topics/' + tid, 'PATCH', nb).then(function () { tgvToast(cur.enabled ? 'Топик выключен' : 'Топик включён'); tgvLoad('topics'); })
      .catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    return;
  }
  if ((t = ev.target.closest('[data-topics-del]'))) {
    var did = parseInt(t.dataset.topicsDel, 10);
    tgvConfirm('Удалить топик? История (посты, отправка) НЕ затрагивается. '
      + 'Если в очереди есть активные задачи, которых маршрутизирует этот топик, '
      + 'удаление будет заблокировано (409) до их завершения или отмены.', 'Удалить топик').then(function (ok) {
      if (!ok) return;
      api('/api/topics/' + did, 'DELETE').then(function () { tgvToast('Топик удалён'); tgvLoad('topics'); })
        .catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    });
    return;
  }
  if ((t = ev.target.closest('[data-topics-mode]'))) {
    var mode = t.dataset.topicsMode;
    tgvConfirm('Переключить режим маршрутизации на «' + mode + '»?', 'Смена режима').then(function (ok) {
      if (!ok) return;
      api('/api/topics/routing-mode', 'PUT', { routing_mode: mode }).then(function () { tgvToast('Режим: ' + mode); tgvLoad('topics'); })
        .catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    });
    return;
  }
});

function tgvTopicPreviewResultHtml(r) {
  var line = (r.compatible
    ? '<span style="color:var(--ok,#1a7f37)">✓ примет этот контент</span>'
    : '<span style="color:var(--bad,#b42318)">✗ не примет: ' + tgvEsc(r.reason || '') + '</span>');
  // 3.15.5: the caption preview uses the server-rendered safe HTML — the
  // SAME conversion the delivered message gets (форматирование fix, part 2).
  var cap = (r.caption_html != null && r.caption_html !== '')
    ? r.caption_html : tgvEsc(r.caption || '—');
  return line + '<div style="margin-top:6px"><b>Капшион:</b> ' + cap + '</div>' +
    (r.album_note ? '<div>' + tgvEsc(r.album_note) + '</div>' : '');
}

document.addEventListener('click', function (ev) {
  if (ev.target.closest('[data-rulesave]')) { tgvRulesSaveFromHead(); return; }
  // 3.10.1 FR-01: queue/history "Открыть пост" — jump to the catalog preview.
  var gp = ev.target.closest('[data-gopost]');
  if (gp) {
    if (window.tgvPosts && tgvPosts.openPost) tgvPosts.openPost(+gp.dataset.gopost);
    else tgvToast('Раздел «Посты» недоступен', 'error');
    return;
  }
  // 3.13.0 T9.3: a queue row's destination Topic — jump to the Topics tab
  // and open that topic's preview (activity panel).
  var gt = ev.target.closest('[data-gotopics]');
  if (gt) {
    ev.preventDefault();
    tgvLoad('topics');
    var tid = parseInt(gt.dataset.gotopics, 10);
    if (!isNaN(tid) && tid > 0) {
      TGV_TOPICS.previewId = tid; TGV_TOPICS.formOpen = false; tgvTopicsRerender();
      api('/api/topics/' + tid + '/activity', 'GET')
        .then(function (a) { TGV_TOPICS.activity = a; tgvTopicsRerender(); })
        .catch(function () {});
    }
    return;
  }
  // FR-01 (product-completion): a queue/history/intake row's source opens
  // that source's posts catalog — every «источник» mention is now a real
  // navigation, not dead text.
  var gsrc = ev.target.closest('[data-gosrc]');
  if (gsrc) {
    ev.preventDefault();
    var sid = parseInt(gsrc.dataset.gosrc, 10);
    if (!isNaN(sid) && window.tgvPosts && tgvPosts.openPosts) {
      tgvPosts.openPosts(sid);
    } else {
      tgvToast('Раздел «Посты» недоступен', 'error');
    }
    return;
  }
  if (ev.target.closest('#historyFilter')) { tgvHistoryToggle(); return; }
  var more = ev.target.closest('[data-historymore]');
  if (more) { tgvHistoryMore(more); return; }
  var refresh = ev.target.closest('[data-oprefresh]');
  if (refresh) { tgvLoad(refresh.dataset.oprefresh); return; }

  var qmore = ev.target.closest('[data-qmore]');
  if (qmore) { tgvQueueMore(qmore); return; }

  var qpause = ev.target.closest('[data-qpause]');
  if (qpause) {
    var path = qpause.dataset.qpause === 'resume' ? '/api/queue/resume' : '/api/queue/pause';
    api(path, 'POST').then(function () {
      tgvToast(qpause.dataset.qpause === 'resume' ? 'Очередь возобновлена' : 'Очередь на паузе');
      tgvLoad('queue');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    return;
  }

  var retryAll = ev.target.closest('[data-qretryall]');
  if (retryAll) {
    api('/api/queue/retry', 'POST', {}).then(function (d) {
      tgvToast('Повторено задач: ' + (d.retried || 0));
      tgvLoad('queue');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    return;
  }

  var retry = ev.target.closest('[data-retry]');
  if (retry) {
    api('/api/queue/' + retry.dataset.retry + '/retry', 'POST').then(function () {
      tgvToast('Задача возвращена в очередь');
      tgvLoad('queue');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    return;
  }

  // intake-error journal (FR-02): safe re-add / dismiss
  var iretry = ev.target.closest('[data-iretry]');
  if (iretry) {
    api('/api/intake-errors/' + iretry.dataset.iretry + '/retry', 'POST').then(function () {
      tgvToast('Сообщение добавлено повторно');
      tgvLoad('queue');
    }).catch(function (e) { tgvToast('Не удалось повторить: ' + tgvErrorText(e.message), 'error'); });
    return;
  }
  var idismiss = ev.target.closest('[data-idismiss]');
  if (idismiss) {
    api('/api/intake-errors/' + idismiss.dataset.idismiss + '/dismiss', 'POST').then(function () {
      tgvToast('Ошибка приёма скрыта');
      tgvLoad('queue');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    return;
  }

  var cancel = ev.target.closest('[data-cancel]');
  if (cancel) {
    tgvConfirm('Отменить задачу #' + cancel.dataset.cancel + '?',
               'Отмена задачи').then(function (ok) {
      if (!ok) return;
      api('/api/queue/' + cancel.dataset.cancel + '/cancel', 'POST').then(function () {
        tgvToast('Задача отменена');
        tgvLoad('queue');
      }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    });
    return;
  }

  var verify = ev.target.closest('[data-verify]');
  if (verify) {
    tgvConfirm('Доставка не подтверждена. Отправить видео ещё раз и создать дубликат?',
               'Повторная отправка').then(function (ok) {
      if (!ok) return;
      api('/api/queue/' + verify.dataset.verify + '/verify-retry', 'POST').then(function () {
        tgvToast('Задача отправлена повторно');
        tgvLoad('queue');
      }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    });
    return;
  }

  // 3.7.0: delete a queue task. A 409 from the server means the task is in a
  // risky state (processing/sending/delivery_unknown) and needs force -> ask
  // the user explicitly, then retry with force=true.
  var del = ev.target.closest('[data-del]');
  if (del) {
    var id = del.dataset.del;
    var doDelete = function (force) {
      api('/api/queue/' + id + '/delete' + (force ? '?force=true' : ''), 'POST').then(function (r) {
        tgvToast('Задача #' + id + ' удалена из очереди');
        tgvLoad('queue');
      }).catch(function (e) {
        if (e.message === '409' || /force/i.test(e.message || '') || (e.status === 409)) {
          tgvConfirm('Задача в активном/неуверенном состоянии. Удалить принудительно?',
                     'Принудительное удаление').then(function (ok) {
            if (ok) doDelete(true);
          });
        } else { tgvToast('Ошибка: ' + e.message, 'error'); }
      });
    };
    doDelete(false);
    return;
  }

  // 3.13.0 T2.4: bulk delete of the checked queue rows — one
  // POST /api/queue/delete (safe/risky semantics preserved: the server
  // refuses the risky ids and the client asks for force explicitly).
  var bulkBtn = ev.target.closest('[data-qbulkdel]');
  if (bulkBtn) {
    var ids = Array.prototype.slice.call(
      document.querySelectorAll('#ops-queue [data-qsel]:checked'))
      .map(function (b) { return Number(b.dataset.qsel); })
      .filter(Boolean);
    if (!ids.length) { tgvToast('Сначала отметьте задачи галочками', 'error'); return; }
    tgvConfirm('Удалить ' + ids.length + ' задач(и) из очереди? Удалённые задачи не будут отправлены; история сохранится.',
               'Удаление выбранных').then(function (ok) {
      if (!ok) return;
      api('/api/queue/delete', 'POST', { ids: ids }).then(function (r) {
        var refused = (r && r.refused) ? r.refused : [];
        var results = (r && r.results) ? r.results : [];
        var okN = results.filter(function (x) { return x.status === 'deleted'; }).length;
        if (refused.length) {
          // risky rows need force — ask once, then retry only the refused.
          tgvConfirm('Есть задачи в активном/неуверенном состоянии (' + refused.length + '). Удалить их принудительно?',
                     'Принудительное удаление').then(function (ok2) {
            if (!ok2) return;
            api('/api/queue/delete', 'POST', {
              ids: refused.map(function (x) { return x.id; }), force: true
            }).then(function () { tgvLoad('queue'); })
              .catch(function (e2) { tgvToast('Ошибка: ' + e2.message, 'error'); });
          });
        }
        tgvToast('Удалено: ' + okN);
        tgvLoad('queue');
      }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    });
    return;
  }

  // 3.13.0 T2.4: show/hide the bulk-delete button with the selection.
  var sel = ev.target.closest('[data-qsel]');
  if (sel) {
    var box = document.querySelector('#ops-queue [data-qbulkdel]');
    if (box) {
      var n = document.querySelectorAll('#ops-queue [data-qsel]:checked').length;
      box.style.display = n ? '' : 'none';
      box.textContent = 'Удалить выбранные (' + n + ')';
    }
  }

  var mint = ev.target.closest('[data-backupcreate]');
  if (mint) {
    api('/api/backup/create', 'POST', {}).then(function (d) {
      tgvToast(d && d.ok === false ? 'Копия не создана: ' + (d.error || 'ошибка')
                                   : 'Резервная копия создана',
               d && d.ok === false ? 'error' : undefined);
      tgvLoad('backup');
    }).catch(function (e) { tgvToast('Ошибка: ' + e.message, 'error'); });
    return;
  }

  var stg = ev.target.closest('[data-storageclean]');
  if (stg) { tgvStorageClean(stg.dataset.storageclean); return; }

  var purge = ev.target.closest('[data-storagepurge]');
  if (purge) { tgvStoragePurge(purge.dataset.storagepurge); return; }

  var restore = ev.target.closest('[data-restore]');
  if (restore) { tgvRestore(restore.dataset.restore); return; }

  if (ev.target.closest('[data-closereverse]')) {
    var el = document.getElementById('restorePlan');
    if (el) el.innerHTML = '';
    return;
  }

  var exp = ev.target.closest('[data-export]');
  if (exp) { tgvDownload(exp.dataset.export); return; }

  if (ev.target.closest('[data-importbtn]')) {
    var f = document.getElementById('importFile');
    if (f) f.click();
    return;
  }

  if (ev.target.closest('[data-opensettings]')) { tgvOpenSettings(); return; }
});

document.addEventListener('change', function (ev) {
  if (ev.target && ev.target.id === 'importFile') {
    tgvImportFile(ev.target.files && ev.target.files[0]);
    ev.target.value = '';
  }
});

function tgvConfirm(message, title) {
  if (typeof window !== 'undefined' && window.tgvUI && tgvUI.confirm) {
    return tgvUI.confirm({
      message: message, title: title || 'Подтверждение',
      confirmLabel: 'Да', cancelLabel: 'Отмена', danger: true, testid: 'confirm'
    });
  }
  return Promise.resolve(window.confirm(message));
}

if (typeof window !== 'undefined') {
  window.tgvOps = { show: tgvShow, load: tgvLoad, labels: {
    queue: TGV_QUEUE_LABEL, events: TGV_EVENT_LABEL, monitor: TGV_MON } };
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { tgvRenderQueue: tgvRenderQueue, tgvRenderHistory: tgvRenderHistory,
    tgvRenderMonitor: tgvRenderMonitor, tgvRenderBackup: tgvRenderBackup,
    tgvRenderRules: tgvRenderRules, tgvShow: tgvShow, tgvLoad: tgvLoad,
    tgvEventLabel: tgvEventLabel, tgvQueueLabel: tgvQueueLabel,
    tgvIntakeRow: tgvIntakeRow, tgvIntakeStageLabel: tgvIntakeStageLabel,
    tgvTopicFormHtml: tgvTopicFormHtml, tgvTopicCollect: tgvTopicCollect,
    tgvRulesFormHtml: tgvRulesFormHtml, tgvRulesSave: tgvRulesSave,
    tgvHistoryToggle: tgvHistoryToggle, tgvRulesSaveFromHead: tgvRulesSaveFromHead,
    tgvErrorText: tgvErrorText, tgvRestore: tgvRestore,
    tgvDownload: tgvDownload, tgvImportFile: tgvImportFile,
    tgvOpenSettings: tgvOpenSettings, tgvLoadAudit: tgvLoadAudit,
    tgvMsgLink: tgvMsgLink, tgvQueueMore: tgvQueueMore, tgvTopicSrcName: tgvTopicSrcName };
}

// Event timestamps to the second: dozens of events can share the same minute,
// and rows without seconds become indistinguishable in the history list.
function fmtHistoryTs(ts) {
  if (!ts || !isFinite(ts)) return "—";
  const d = new Date(ts * 1000);
  if (isNaN(d.getTime())) return "—";
  const p = (n) => String(n).padStart(2, "0");
  return p(d.getDate()) + "." + p(d.getMonth() + 1) + " · " +
    p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
}
