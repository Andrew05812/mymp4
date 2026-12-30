import { test } from 'node:test';
import assert from 'node:assert/strict';

// Minimal document stub so the render functions can write innerHTML.
const els = {};
globalThis.api = async () => ({ rules: {} });

function makeEl() {
  return {
    innerHTML: '', textContent: '', hidden: false,
    style: {}, dataset: {}, value: '', type: '',
    addEventListener: () => {},
    querySelectorAll: () => [],
    classList: { toggle: () => {}, add: () => {}, remove: () => {} },
    setAttribute: () => {},
  };
}

globalThis.document = {
  addEventListener: () => {},
  getElementById: (id) => {
    if (!els[id]) els[id] = makeEl();
    return els[id];
  },
};

function rowCount() {
  const m = els['ops-history'].innerHTML.match(/data-testid="history-row"/g);
  return m ? m.length : 0;
}

const mod = await import('../static/ui-ops.js');
const u = mod.default || mod;

const QUEUE = {
  counts: {
    pending: 2, processing: 1, sending: 1, retry_wait: 1, succeeded: 5,
    delivery_unknown: 1, dead_letter: 1, failed: 0, cancelled: 3,
  },
  paused: false,
  items: [
    { id: 3, source_id: -100, tg_msg_id: 4, status: 'pending', attempts: 1, last_error: null },
    { id: 4, source_id: -100, tg_msg_id: 5, status: 'delivery_unknown', attempts: 2, last_error: '<timeout>' },
  ],
};

test('queue render uses Russian labels and shows every state', () => {
  u.tgvRenderQueue(QUEUE);
  const html = els['ops-queue'].innerHTML;
  // Compact grouped summary (tgvQueueSummary): one row of at-a-glance chips.
  assert.match(html, /Очередь/);
  assert.match(html, /записей/);
  assert.match(html, /в работе/);
  assert.match(html, /требуют внимания/);
  assert.match(html, /завершено/);
  // The exact per-status state is still rendered on the individual rows.
  assert.match(html, /В очереди/);        // pending item #3
  assert.match(html, /Доставка неясна/);  // delivery_unknown item #4
  assert.match(html, /title="pending"/);
  assert.doesNotMatch(html, /undefined/);
  assert.doesNotMatch(html, /dead-letter/);
});

test('queue render keeps actions wired and escapes errors', () => {
  u.tgvRenderQueue(QUEUE);
  const html = els['ops-queue'].innerHTML;
  assert.match(html, /data-retry="3"/);
  assert.match(html, /data-cancel="3"/);
  assert.match(html, /data-verify="4"/);
  assert.ok(!html.includes('<timeout>'));
  assert.match(html, /&lt;timeout&gt;/);
});

test('queue render reports an empty queue', () => {
  u.tgvRenderQueue({ counts: {}, paused: true, items: [] });
  const html = els['ops-queue'].innerHTML;
  assert.match(html, /пауза/);
  assert.match(html, /Очередь пуста/);
});

test('event labels are translated with a readable fallback', () => {
  assert.equal(u.tgvEventLabel('video.delivered'), 'Видео доставлено');
  assert.equal(u.tgvEventLabel('source.access_lost'), 'Нет доступа к источнику');
  assert.equal(u.tgvEventLabel('video.some_new_thing'), 'Видео · some new thing');
});

test('history render escapes titles and keeps the raw code', () => {
  const data = {
    total: 1,
    items: [{
      etype: 'video.delivered', status: 'ok', ts: 1700000000,
      source_title: '<Chan>', detail: 'ok',
    }],
  };
  u.tgvRenderHistory(data);
  const html = els['ops-history'].innerHTML;
  assert.match(html, /Видео доставлено/);
  assert.match(html, /video\.delivered/);
  assert.ok(!html.includes('<Chan>'));
  assert.match(html, /История \(1\)/);
  assert.match(html, /Видео отправлено в тему/);
  assert.doesNotMatch(html, /Технические детали/);
});

test('monitor render shows localized health and counters', () => {
  const data = {
    sources: {
      by_status: { active: 1, quiet: 1, archived: 2, paused: 1 },
      health: [
        { id: 1, title: 'A', status: 'quiet', videos_24h: 0, delivered_24h: 0, errors_24h: 0 },
        { id: 2, title: 'B', status: 'active', videos_24h: 3, delivered_24h: 3, errors_24h: 0,  },
      ],
    },
    queue: { pending: 4 },
    categories: 5,
  };
  u.tgvRenderMonitor(data);
  const html = els['ops-monitor'].innerHTML;
  assert.match(html, /активные/);
  assert.match(html, /категорий/);
  assert.match(html, /активен/);
  assert.match(html, /без уведомлений/);
  assert.doesNotMatch(html, /undefined/);
  assert.match(html, /за 24 ч/);
});

test('monitor render HTML-escapes user-controlled title/category (XSS regression)', () => {
  // A channel title / category name is user-controlled (it comes from Telegram).
  // If it reached the DOM unescaped it would be stored XSS. The render must
  // escape it, so no raw executable tag survives while the content is still shown.
  u.tgvRenderMonitor({
    sources: {
      by_status: { active: 2 },
      health: [
        { id: 1, title: '<script>window.__xss=1</script>',
          status: 'active', videos_24h: 1, delivered_24h: 1, errors_24h: 0 },
        { id: 2, title: 'ok', status: 'active', videos_24h: 1, delivered_24h: 1,
          errors_24h: 0, category: '"><img src=x onerror=window.__xss=1>' },
      ],
    },
    queue: { pending: 0 },
    categories: 0,
  });
  const html = els['ops-monitor'].innerHTML;
  // No raw executable HTML tag may survive into the DOM.
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /<img\b/i);
  // The content is still present, in escaped (harmless text) form.
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /&lt;img /);
});

test('monitor render flags a stalled worker (§7.3) and stays quiet when healthy', () => {
  var base = {
    sources: { by_status: { active: 1 },
      health: [{ id: 1, title: 'A', status: 'active', videos_24h: 1, delivered_24h: 1, errors_24h: 0 }] },
    queue: { pending: 0 },
    categories: 0,
  };
  // Healthy: no stall banner.
  u.tgvRenderMonitor({ ...base, worker: { stale_inflight: { processing: 0, sending: 0, total: 0 }, making_progress: true } });
  assert.doesNotMatch(els['ops-monitor'].innerHTML, /monitor-stall/);
  // Stalled: the banner is shown with the count.
  u.tgvRenderMonitor({ ...base, worker: { stale_inflight: { processing: 2, sending: 1, total: 3 }, making_progress: false } });
  var html = els['ops-monitor'].innerHTML;
  assert.match(html, /monitor-stall/);
  assert.match(html, /3/);
});

test('backup render formats size and integrity', () => {
  u.tgvRenderBackup({
    backup_dir: '/backups', count: 1,
    latest: { name: 'data-1.sqlite3', size: 2048, mtime: 1700000000 },
    last_integrity: 'ok',
    disk: { free: 1048576, total: 2097152 },
  });
  const html = els['ops-backup'].innerHTML;
  assert.match(html, /data-1\.sqlite3/);
  assert.match(html, /2\.0 КБ/);
  assert.match(html, /в порядке/);
  assert.match(html, /data-backupcreate/);
});

test('api errors are explained in Russian, not quoted raw', () => {
  assert.equal(u.tgvErrorText('expired init data'),
    'Сессия Telegram истекла. Откройте Mini App заново из чата с ботом.');
  assert.equal(u.tgvErrorText('bad signature'),
    'Нет доступа. Откройте Mini App из чата с ботом — вход выполняется автоматически.');
  assert.equal(u.tgvErrorText('Failed to fetch'),
    'Нет связи с сервером. Проверьте интернет и повторите.');
  assert.equal(u.tgvErrorText('Method Not Allowed'), 'Это действие здесь недоступно.');
  assert.equal(u.tgvErrorText('Internal Server Error'),
    'Сервер ответил ошибкой. Повторите через минуту.');
  // Unknown text must survive: it is the only clue for a real bug.
  assert.equal(u.tgvErrorText('category not found'), 'category not found');
  assert.equal(u.tgvErrorText('Not Found'), 'Раздел не найден. Обновите приложение.');
});

test('rules pane offers save in the header, not only below the fold', () => {
  u.tgvRenderRules({ categories: [], sources: [] });
  const html = els['ops-rules'].innerHTML;
  assert.match(html, /data-rulesave/);
  assert.match(html, /aria-label="Сохранить правила"/);
});

test('rules editor renders scope selector and content types', async () => {
  const state = { categories: [{ id: 1, name: 'C1' }], sources: [{ id: -100, title: 'Chan' }] };
  u.tgvRenderRules(state);
  assert.match(els['ops-rules'].innerHTML, /Правила обработки/);
  assert.match(els['ops-rules'].innerHTML, /ruleScope/);
  await Promise.resolve();
  await Promise.resolve();
  assert.match(els['ruleForm'].innerHTML, /Типы контента/);
  assert.match(els['ruleForm'].innerHTML, /Включать/);
  assert.match(els['ruleForm'].innerHTML, /Исключать/);
});

test('history paginates without silent truncation', () => {
  u.tgvRenderHistory({
    total: 1162, limit: 50,
    items: [{ etype: 'video.processed', status: 'ok', ts: 1700000000 }],
  });
  const html = els['ops-history'].innerHTML;
  assert.match(html, /История \(1162\)/);
  assert.match(html, /показано 1/);
  assert.match(html, /data-historymore/);
  assert.match(html, /Показать ещё/);
});

test('history keeps technical details for a failure', () => {
  u.tgvRenderHistory({
    total: 1, limit: 50,
    items: [{
      etype: 'video.dead_letter', status: 'error', ts: 1700000000,
      source_title: 'Chan', detail: '3 attempts', error: 'FloodWait 120s',
    }],
  });
  const html = els['ops-history'].innerHTML;
  assert.match(html, /Технические детали/);
  assert.match(html, /Попыток: 3/);
  assert.match(html, /Лимит Telegram: повтор через 120 с/);
});

test('history can be narrowed to problems and back', () => {
  const items = [
    { etype: 'video.delivered', status: 'ok', ts: 1700000000 },
    { etype: 'video.dead_letter', status: 'error', ts: 1700000001, error: 'FloodWait 120s' },
    { etype: 'video.retry', status: 'ok', ts: 1700000002, detail: '4 attempts' },
  ];
  u.tgvRenderHistory({ total: 3, limit: 50, items });
  assert.equal(rowCount(), 3);
  assert.match(els['ops-history'].innerHTML, /aria-pressed="false"/);

  u.tgvHistoryToggle();
  assert.equal(rowCount(), 2, 'ok event with no trouble must be filtered out');
  assert.match(els['ops-history'].innerHTML, /aria-pressed="true"/);

  u.tgvHistoryToggle();
  assert.equal(rowCount(), 3);
});

test('problem filter says so when the log is clean', () => {
  u.tgvRenderHistory({
    total: 40, limit: 50,
    items: [{ etype: 'video.delivered', status: 'ok', ts: 1700000000 }],
  });
  u.tgvHistoryToggle();
  const html = els['ops-history'].innerHTML;
  assert.match(html, /Проблем нет/);
  assert.doesNotMatch(html, /data-testid="history-row"/);
  u.tgvHistoryToggle();
});

test('history hides the details disclosure for a bare success row', () => {
  u.tgvRenderHistory({
    total: 1, limit: 50,
    items: [{ etype: 'video.processed', status: 'ok', ts: 1700000000 }],
  });
  const html = els['ops-history'].innerHTML;
  assert.doesNotMatch(html, /Технические детали/);
  assert.match(html, /title="video\.processed"/);
});

test("history shows the time to the second so rows stay distinguishable", () => {
  u.tgvRenderHistory({
    total: 1, limit: 50,
    items: [{ etype: "video.enqueued", status: "pending", ts: 1700000000, source_title: "X" }],
  });
  const html = els["ops-history"].innerHTML;
  assert.match(html, /\d{2}:\d{2}:\d{2}/);
});

// 3.13.0 T1.2: the topic form must offer the SERVER's caption-mode lexicon
// (keep/replace/prepend/append/remove). The 3.10 form offered
// none/original/template, which the rules engine silently treated as keep —
// the operator's "template" choice was never applied.
test('topic form uses the server caption-mode lexicon (3.13.0 T1.2)', () => {
  const html = u.tgvTopicFormHtml();
  for (const v of ['keep', 'replace', 'prepend', 'append', 'remove']) {
    assert.match(html, new RegExp('value="' + v + '"'));
  }
  assert.doesNotMatch(html, /value="none"/);
  assert.doesNotMatch(html, /value="original"/);
  assert.doesNotMatch(html, /value="template"/);
  // Russian labels, not raw enum values
  assert.match(html, /Заменить/);
  assert.match(html, /Удалить подпись/);
});

// 3.13.0 T2.4: bulk queue deletion UI — checkboxes on deletable rows + the
// "Удалить выбранные" button wired to POST /api/queue/delete.
test('T2.4: queue rows render selection checkboxes and a bulk-delete button', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-ops.js', 'utf8');
  assert.match(src, /data-qsel=/, 'rows expose a selection checkbox');
  assert.match(src, /data-qbulkdel/, 'the bulk-delete button exists');
  assert.ok(src.includes("/api/queue/delete"), 'bulk delete hits the existing endpoint');
  assert.match(src, /refused/, 'refused (risky) ids are handled, not lost');
  // non-deletable rows (processing/sending) must NOT get a checkbox:
  const fn = src.match(/function tgvQueueRow\(t\) \{[\s\S]*?\n\}/)[0];
  assert.match(fn, /var check = deletable/, 'checkbox only for deletable rows');
});

test('intake-errors block (FR-02 product-completion): labels, row, handlers', async () => {
  const { readFileSync } = await import('node:fs');
  assert.equal(u.tgvIntakeStageLabel('capture'), 'Захват поста');
  assert.equal(u.tgvIntakeStageLabel('queue_enqueue'), 'Добавление в очередь');
  const row = u.tgvIntakeRow({
    id: 5, stage: 'queue_enqueue', source_id: -100, source_title: '<b>K</b>',
    tg_msg_id: 7, error_text: 'boom', error_class: 'RuntimeError',
    occurrences: 3, last_seen_at: Date.now() / 1000,
  });
  assert.match(row, /data-testid="intake-row"/);
  assert.match(row, /data-iretry="5"/);
  assert.match(row, /data-idismiss="5"/);
  assert.match(row, /Добавление в очередь/);
  assert.match(row, /&lt;b&gt;K&lt;\/b&gt;/, 'source title is escaped');
  assert.match(row, /повторено раз: 3/, 'occurrences shown when > 1');
  // the queue renderer must pull the journal, and the pane must surface it
  const src = readFileSync(new URL('../static/ui-ops.js', import.meta.url), 'utf8');
  assert.match(src, /api\('\/api\/intake-errors'\)/, 'queue pane fetches the journal');
  assert.match(src, /data-iretry/, 'retry handler exists');
  assert.match(src, /data-idismiss/, 'dismiss handler exists');
  assert.match(src, /intake-errors/, 'retry hits the journal endpoint');
});

test('album_overflow rows have NO fake retry button (FR-02 data-integrity)', async () => {
  const u = await import('../static/ui-ops.js');
  const row = u.tgvIntakeRow({
    id: 9, stage: 'album_overflow', source_id: -100, source_title: 'Chan',
    tg_msg_id: 7, error_text: 'album group has 11 items',
    error_class: 'RuntimeError', occurrences: 1,
    last_seen_at: Date.now() / 1000,
  });
  assert.doesNotMatch(row, /data-iretry/, 'a retry that cannot fix the anomaly must not be offered');
  assert.match(row, /data-idismiss="9"/, 'dismissal stays available');
  assert.match(row, /лимит Telegram/, 'the 10-item cap is explained');
  // a normal capture error keeps its retry button
  const row2 = u.tgvIntakeRow({
    id: 10, stage: 'capture', source_id: -100, tg_msg_id: 8,
    error_text: 'x', occurrences: 1, last_seen_at: Date.now() / 1000,
  });
  assert.match(row2, /data-iretry="10"/);
});

test('FR-01 (product-completion): source names in history/queue/intake are real links', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-ops.js', 'utf8');
  assert.match(src, /data-gosrc=/, 'source links exist');
  assert.match(src, /tgvPosts\.openPosts/, 'they navigate to the posts catalog');
  const hist = src.match(/\(e\.source_id != null[\s\S]{0,400}?\)\s*\+/);
  assert.ok(hist, 'history source title is an anchor');
});

test('topic form: allow_link is a tri-state select and collect maps it + file filters', () => {
  const html = u.tgvTopicFormHtml();
  assert.match(html, /data-tpf="allow_link"/);
  assert.match(html, /value="auto"/);
  assert.match(html, /value="1"/);
  assert.match(html, /value="0"/);
  const mk = (allowLinkValue) => ({ querySelectorAll: () => [
    { dataset: { tpf: 'name' }, type: 'text', value: 'T' },
    { dataset: { tpf: 'allow_text' }, type: 'checkbox', checked: true },
    { dataset: { tpf: 'allow_link' }, type: 'select-one', value: allowLinkValue },
    { dataset: { tpf: 'file_exts' }, type: 'text', value: 'mp4, mkv' },
    { dataset: { tpf: 'file_mimes' }, type: 'text', value: '' },
  ] });
  const auto = u.tgvTopicCollect(mk('auto'));
  assert.equal(auto.allow_link, null);          // unset -> follows allow_text
  assert.equal(auto.file_exts, 'mp4, mkv');     // no more silent loss
  assert.equal(auto.file_mimes, null);
  assert.equal(u.tgvTopicCollect(mk('1')).allow_link, true);
  assert.equal(u.tgvTopicCollect(mk('0')).allow_link, false);
});

test('rules form: allow_link renders a tri-state select, never a checkbox', () => {
  const html = u.tgvRulesFormHtml({ allow_link: null });
  assert.ok(!/data-k="allow_link"[^>]*type="checkbox"/.test(html));
  assert.match(html, /<select data-k="allow_link">/);
  assert.match(html, /value="auto" selected/);
  assert.match(u.tgvRulesFormHtml({ allow_link: true }), /value="1" selected/);
  assert.match(u.tgvRulesFormHtml({ allow_link: false }), /value="0" selected/);
});

test('rules save: an entered 0 survives, cleared fields send explicit null', async () => {
  // The rules form submits the FULL body: '' -> explicit null means "clear
  // this limit" server-side, and parseInt must not drop a legitimate 0.
  const nodes = [
    { dataset: { k: 'allow_link' }, type: 'select-one', value: 'auto' },
    { dataset: { k: 'min_duration' }, type: 'text', value: '0' },
    { dataset: { k: 'max_duration' }, type: 'text', value: '' },
    { dataset: { k: 'max_size' }, type: 'text', value: '1048576' },
    { dataset: { k: 'min_size' }, type: 'text', value: '' },
  ];
  const form = globalThis.document.getElementById('ruleForm');
  form.querySelectorAll = () => nodes;
  let sent = null;
  const realApi = globalThis.api;
  globalThis.api = async (path, method, body) => {
    if (method === 'PUT') sent = { path, body };   // ignore the reload GET
    return { rules: {} };
  };
  // the save continuation calls toast()/tgvLoadRules() async — keep it inside
  // the test lifetime and stub the toast helper (provided by the page shell).
  const realToast = globalThis.toast;
  globalThis.toast = () => {};
  try {
    await u.tgvRulesSave('global');
    await new Promise((r) => setTimeout(r, 0));
  } finally {
    globalThis.api = realApi;
    globalThis.toast = realToast;
  }
  assert.equal(sent.path, '/api/rules/global');
  assert.equal(sent.body.min_duration, 0);      // 0 survives, not null
  assert.equal(sent.body.max_duration, null);   // cleared -> explicit null
  assert.equal(sent.body.max_size, 1048576);
  assert.equal(sent.body.min_size, null);
  assert.equal(sent.body.allow_link, 'auto');
});

test('queue render: a null source_id renders an honest label, no dead link', () => {
  const q = JSON.parse(JSON.stringify(QUEUE));
  q.items = [{ id: 9, source_id: null, tg_msg_id: 42, status: 'pending',
               attempts: 0, last_error: null }];
  u.tgvRenderQueue(q);
  const html = els['ops-queue'].innerHTML;
  assert.match(html, /источник неизвестен/);
  assert.doesNotMatch(html, /data-gosrc=""/);   // no misleading dead link
  assert.doesNotMatch(html, /источник null/);
});

// -- 3.15.3: owner-UI batch (queue links/filters/pagination, topics, msgs) ----

test('tgvMsgLink builds honest links: public username and private supergroup', () => {
  globalThis.window = { tgvState: { sources: [
    { id: -100111, username: 'durov', title: 'Durov' },
    { id: -100222, username: null, title: null },
  ] } };
  try {
    assert.equal(u.tgvMsgLink(-100111, 77), 'https://t.me/durov/77');
    assert.equal(u.tgvMsgLink(-100111, null), 'https://t.me/durov');
    // приватная супергруппа: t.me/c/<id> — работает у участников
    assert.equal(u.tgvMsgLink(-100222, 5), 'https://t.me/c/222/5');
    // без сообщения профиль приватного канала НЕ выдумывается
    assert.equal(u.tgvMsgLink(-100222, null), null);
    // неизвестный -100… источник — ссылка по конвенции id всё равно валидна;
    // а вот обычная группа/неизвестный формат — никогда не угадываем
    assert.equal(u.tgvMsgLink(-100999, 1), 'https://t.me/c/999/1');
    assert.equal(u.tgvMsgLink(-555, 1), null);
    assert.equal(u.tgvMsgLink(null, 1), null);
  } finally { delete globalThis.window; }
});

test('queue rows carry Telegram hyperlinks (original + published)', () => {
  const q = {
    counts: { pending: 1 },
    paused: false,
    items: [{ id: 1, source_id: -100111, tg_msg_id: 5, status: 'succeeded',
              attempts: 1, last_error: null,
              src_link: { url: 'https://t.me/durov/5' },
              dest_link: { url: 'https://t.me/c/555/9' } }],
  };
  u.tgvRenderQueue(q);
  const html = els['ops-queue'].innerHTML;
  assert.match(html, /href="https:\/\/t\.me\/durov\/5"[^>]*>↗</);
  assert.match(html, /href="https:\/\/t\.me\/c\/555\/9"[^>]*>опубликовано ↗</);
});

test('queue pane has a status filter and a "show older" page button', () => {
  // 15 задач по counts, но показаны только 2 строки -> должна быть кнопка
  u.tgvRenderQueue(QUEUE);
  const html = els['ops-queue'].innerHTML;
  assert.match(html, /id="qFilter"/);
  assert.match(html, /Только ошибки/);
  assert.match(html, /value="dead_letter,failed,delivery_unknown"/);
  assert.match(html, /data-qmore[^>]*>Показать раньше/);
  // а когда показаны ВСЕ — кнопки «раньше» нет
  const all = JSON.parse(JSON.stringify(QUEUE));
  all.counts = { pending: 1 };
  all.items = [{ id: 1, source_id: -100, tg_msg_id: 1, status: 'pending',
                 attempts: 0, last_error: null }];
  u.tgvRenderQueue(all);
  assert.doesNotMatch(els['ops-queue'].innerHTML, /data-qmore/);
});

test('topic form is grouped into semantic fieldsets (readability fix)', () => {
  const html = u.tgvTopicFormHtml();
  assert.match(html, /<fieldset><legend>Куда доставлять<\/legend>/);
  assert.match(html, /<fieldset><legend>На какие посты действует<\/legend>/);
  assert.match(html, /<fieldset><legend>Подпись<\/legend>/);
  // все поля формы остались на своих местах (collect по [data-tpf])
  for (const f of ['name', 'chat_id', 'topic_id', 'priority', 'enabled',
                   'source_ids', 'category_ids', 'allow_video', 'allow_link',
                   'min_duration', 'include_keywords', 'keyword_mode',
                   'caption_mode', 'caption_template']) {
    assert.ok(html.includes('data-tpf="' + f + '"'), 'missing field ' + f);
  }
});

test('intake error rows get the same Telegram hyperlink fallback', () => {
  globalThis.window = { tgvState: { sources: [
    { id: -100222, username: null, title: 'Priv' },
  ] } };
  try {
    const html = u.tgvIntakeRow({ id: 1, source_id: -100222, tg_msg_id: 9,
                                  stage: 'capture', error_text: 'x',
                                  occurrences: 1 });
    assert.match(html, /href="https:\/\/t\.me\/c\/222\/9"/);
  } finally { delete globalThis.window; }
});

test('3.15.4 queue/intake links open via the Mini App shell (data-ext)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-ops.js', 'utf8');
  assert.match(src, /data-ext/, 'anchors carry data-ext for tgvOpenLink delegation');
  assert.doesNotMatch(src, /target="_blank" rel="noopener" title="Открыть сообщение источника/,
    'plain target=_blank anchors are gone (they do not open in the WebView)');
});

test('3.15.5 rules preview renders the server HTML (форматирование в правилах)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-ops.js', 'utf8');
  // the rules preview paints d.html from /api/rules/preview (same converter
  // as delivery), not a plain textContent dump
  assert.match(src, /el\.innerHTML = \(d\.html != null\) \? d\.html/,
    'rules preview uses the server-rendered HTML');
  // formatting hint next to the caption template (rules + topics forms)
  const hints = src.match(/Форматирование Telegram поддерживается/g) || [];
  assert.ok(hints.length >= 2, 'both rules and topics forms carry the hint');
  // topic caption preview also paints caption_html
  assert.match(src, /r\.caption_html/, 'topic preview uses caption_html');
});

test('3.15.9 owner can purge the frames/media caches himself', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-ops.js', 'utf8');
  assert.match(src, /data-storagepurge="frames"/, 'purge-frames button exists');
  assert.match(src, /data-storagepurge="media"/, 'purge-media button exists');
  assert.match(src, /function tgvStoragePurge\(which\)/, 'purge handler exists');
  assert.match(src, /api\('\/api\/storage\/purge', 'POST', body\)/,
    'purge calls the owner-only endpoint');
  assert.match(src, /window\.confirm\(/, 'purge confirms before deleting');
});

test('3.15.9 every source name opens (private via t.me/c/)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  // the old code left private rows link-less (owner: «в сам источник не
  // переходит»); now every row carries a server-built open_link.
  assert.match(src, /s\.open_link/, 'source card consumes open_link');
  assert.match(src, /data-openurl/, 'private sources get an openable link');
  assert.match(src, /closest\('\[data-openurl\]'\)/, 'click handler opens it');
  assert.match(src, /Telegram\.WebApp\.openTelegramLink\(u\)/,
    't.me links open inside the Telegram app (member-only t.me/c/ form)');
  assert.match(src, /window\.tgvOpenLink\(u\)/,
    'non-t.me fallback goes through the SDK-aware helper');
  assert.doesNotMatch(src, /прямой ссылки на сам канал Telegram не даёт/,
    'the «no link for private» stance is gone');
});

test('3.15.11 the sources tab always shows the build number', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  // owner support loop: «какая версия у клиента» must be answerable at a
  // glance — the stale-client theory could not be proven or refuted before
  assert.match(src, /const TGV_BUILD = '3\.23\.1'/, 'build constant exists');
  assert.match(src, /textContent = rc \+ ' · v' \+ TGV_BUILD/,
    'rowcount carries the build marker');
  // 3.21.1: the build number is also in the app-bar subtitle (owner:
  // «не вижу номера версии» — it must be visible on every tab)
  assert.match(src, /sub\.textContent \+= ' · v' \+ TGV_BUILD/,
    'app-bar subtitle carries the build marker');
  assert.equal((src.match(/\?v=3\.23\.1/g) || []).length, 4,
    'all four static refs bumped in lockstep');
});


test('3.16.3 sources taps are beaconed and the whole card opens', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  // server-side proof-of-tap for the stale-client debate
  assert.match(src, /api\('\/api\/sources\/tap', 'POST'/,
    'click handler fires the tap beacon');
  assert.match(src, /toast\('Открываю источник: '/,
    'the owner SEES which URL the tap opens');
  // whole-card tap target + visible open affordance
  assert.match(src, /'<div class="body"' \+ openAttr \+ '>'/,
    'the card body is a tap target');
  assert.match(src, /openAff/, 'openable names carry the arrow mark');
  // frames are no-store so the CURRENT frame is always visible
  const ops = readFileSync('app/api/ops.py', 'utf8');
  assert.match(ops, /no-store is cheap and always shows the CURRENT one/);
});


test('3.16.4 in-place edit, invite links and card-list frame fill-in', async () => {
  const { readFileSync } = await import('node:fs');
  const ops = readFileSync('app/api/ops.py', 'utf8');
  const api = readFileSync('app/api/__init__.py', 'utf8');
  const posts = readFileSync('static/ui-posts.js', 'utf8');
  // re-publish EDITS the album image message; delete+send is the fallback
  assert.match(ops, /EDIT-IN-PLACE \(no delete/, 'edit-in-place logged');
  assert.match(ops, /MessageNotModifiedError as _MNME/,
    'not-modified counts as a successful edit');
  // invite links: cached invite wins for private sources
  assert.match(api, /invite:" \+ str\(cid\)|"invite:" \+ str\(cid\)/,
    'invite links persisted in settings');
  assert.match(api, /ExportChatInviteRequest/, 'invite export implemented');
  // /thumb schedules the frame generation for frameless videos
  assert.match(ops, /_schedule_frame_generation\(post_id\)/,
    'thumb 404 path schedules generation');
  // frontend retries a 404 video thumb once
  assert.match(posts, /_thumbRetried/, 'one delayed retry per post');
});

test('3.20.0 the blocked-sources badge is GONE — every private source is clickable', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  // owner (3.20.0): «убери эту мешающую надпись, всё должно быть кликабельно»
  assert.doesNotMatch(src, /⛔ ссылка закрыта/, 'no blocked badge in the UI');
  assert.doesNotMatch(src, /blockedBadge/, 'blocked badge code removed');
  assert.match(src, /data-openposts/, 'private sources open in-app instead');
  // the honest state stays in the payload for diagnostics
  assert.match(src, /open_link_kind/, 'payload state still read');
});

test('3.19.0 private sources open in-app posts; preview shows description', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  assert.match(src, /data-openposts/, 'private sources carry the in-app action');
  assert.match(src, /tgvPosts\.openPosts|tgvPosts && window\.tgvPosts\.openPosts/,
    'tap opens the per-source post list');
});

test('3.21.0 private source taps open TELEGRAM first (owner: «именно в канал/группу»)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  // the card body now carries the external link for EVERY source
  assert.match(src, /const openUrl = s\.open_link\n\s*\|\| \(isPriv/, 
    'the external link is primary for public AND private');
  // the in-app list moved to a small explicit chip
  assert.match(src, /postChip/,
    'the in-app list is an explicit «📄 посты» chip');
  assert.doesNotMatch(src, /openKind !== 'invite'\) \? null/,
    'no more dead-link suppression of t.me/c/ taps');
});
