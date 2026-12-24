// 3.13.0 T1.5 — the caption editor's "Маска" mode must use the SERVER's
// template lexicon ({source_title}, {date}, ...), identical to
// rules.render_template (unknown vars -> ''). The old client used a private
// {{TITLE}} lexicon the server never understood: a mask was saved and
// delivered as a literal string with {{TITLE}} intact.
import { test } from 'node:test';
import assert from 'node:assert/strict';

const mod = await import('../static/ui-posts.js');
const { applyTemplate } = mod.default || mod;

const post = {
  caption: 'orig caption',
  ts: 1747038600,
  source: { title: 'My Channel', username: 'mychan' },
};

test('applyTemplate substitutes the server lexicon (3.13.0 T1.5)', () => {
  const out = applyTemplate('{source_title} / {source_username} / {original_caption}', post);
  assert.equal(out, 'My Channel / mychan / orig caption');
});

test('applyTemplate renders date/time from the post timestamp', () => {
  const out = applyTemplate('{date} {time}', post);
  const d = new Date(post.ts * 1000);
  const pad = (n) => (n < 10 ? '0' : '') + n;
  const expected = `${d.getDate()}.${pad(d.getMonth() + 1)}.${d.getFullYear()} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  assert.equal(out, expected);
});

test('applyTemplate maps unknown vars to empty (server parity)', () => {
  assert.equal(applyTemplate('x{nope}y{source_title}', post), 'xyMy Channel');
});

test('applyTemplate leaves non-mask text untouched', () => {
  assert.equal(applyTemplate('Просто текст без переменных', post), 'Просто текст без переменных');
});

test('applyTemplate renders source_link', () => {
  assert.equal(applyTemplate('{source_link}', post), 'https://t.me/mychan');
});

test('FR-08 (product-completion): selected-posts preview + per-post results panel', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /fwdSelPreview/, 'the dialog shows the selected posts');
  assert.match(src, /Будут отправлены/, 'explicit pre-send list label');
  assert.match(src, /fwd-results/, 'per-post results panel exists');
  assert.match(src, /доставка не подтверждена/, 'unknown delivery is honest');
  // a 200 {ok:false} must never count as delivered:
  assert.match(src, /r\.ok === false/, 'ok:false handled explicitly');
  assert.doesNotMatch(src, /Переслано ' \+ ids\.length/, 'old count-all-as-success gone');
});

test('FR-04 (product-completion): frame regen re-renders visible thumbs', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /rehydratePostThumbs/, 'thumbs re-hydrate after regen');
  assert.match(src, /refreshPostCatalogs/, 'catalogs refresh after regen');
});

test('FR-09 (product-completion): full preview — no hidden cap, errors visible, send gated', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // the hidden 50-cap and error-swallowing are GONE:
  assert.doesNotMatch(src, /ids\.slice\(0, 50\)/, 'no silent slice(0,50) cap');
  assert.doesNotMatch(src, /posts\.filter\(Boolean\)\.map/, 'no filter(Boolean) error-swallow');
  // batched full loading + generation guard + per-entry retry/remove:
  assert.match(src, /fwdEntries/, 'preview keeps an entry per selected post');
  assert.match(src, /state\.fwdGen !== fwdGen/, 'stale-generation guard');
  assert.match(src, /data-fwd-retry/, 'per-error retry action');
  assert.match(src, /data-fwd-drop/, 'per-error remove-from-selection action');
  assert.match(src, /fwd-preview-incomplete/, 'incomplete preview is visible');
  // the send handler BLOCKS on unconfirmed posts and sends the PREVIEWED ids:
  assert.match(src, /fwdPending\(\) > 0/, 'send gated on pending entries');
  assert.match(src, /fwdEntries\.map\(function \(e\) \{ return e\.id; \}\)/,
    'send uses the previewed id snapshot');
});

test('FR-06 (product-completion): preview shows the server-derived route plan, separate from history', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /loadRoutePlan/, 'route plan loader exists');
  assert.match(src, /\/api\/topics\/route-preview/, 'uses the REAL backend routing engine');
  assert.match(src, /post-route-plan/, 'planned route block has a testid');
  // planned route and delivery history are SEPARATE blocks:
  assert.ok(src.indexOf('post-route-plan') < src.indexOf('post-forward-history'),
    'route plan renders above the delivery history');
  assert.match(src, /Маршрут не определён/, 'undetermined route is honest');
  assert.match(src, /Не подходит под фильтры/, 'incompatibility is explicit');
});

// -- 3.15.3 owner-UI batch: static source guards -----------------------------
// The node suite is grep-style by design; these guards pin the behaviours the
// owner reported broken so a refactor can never silently drop them again.
test('3.15.3 video preview is poster-first (no auto-stream on render)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // the player markup starts as a THUMB + play button, video hidden…
  assert.match(src, /class="mreal vposter"[^>]*data-thumb="1"/,
    'poster is a real /thumb image');
  assert.match(src, /class="vplay"/, 'play button exists');
  assert.match(src, /<video class="vplayer" style="display:none"/,
    'video element is hidden until tapped');
  // …and bytes only start after the first tap (one-time binding).
  assert.match(src, /v\.dataset\.tapBound/, 'tap binding is one-time');
  assert.doesNotMatch(src, /mountVideoPlayer\(v\);\n    \}\);\n  \}/,
    'mountVideoPlayers no longer auto-mounts every player');
});

test('3.15.3 re-tapping the post menu closes it', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /existing\.getAttribute\('data-post'\) === String\(postId\)/);
  assert.match(src, /if \(same\) return;/, 'second tap on the same ⋯ closes');
  assert.match(src, /sheet\.setAttribute\('data-post', String\(postId\)\)/);
});

test('3.15.3 posts have the published-only filter (default ON) and links', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /published: true/, '«только опубликованные» включена по умолчанию');
  assert.match(src, /id="allPub"/);
  assert.match(src, /published_only=1/, 'filter is sent to the backend');
  // card + preview hyperlinks (original & published message)
  assert.match(src, /p\.src_link && p\.src_link\.url/);
  assert.match(src, /Опубликовано ↗/);
  assert.match(src, /d\.dest_link && d\.dest_link\.url/);
  // card clicks on the ↗ link must NOT open the preview
  assert.match(src, /e\.target\.closest\('a'\)/);
});

test('3.15.4 preview: rich HTML caption, source jump, delivered-first route', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // formatted caption from the server-safe HTML field
  assert.match(src, /d\.rendered_caption\.html/, 'preview uses rendered_caption.html');
  // jump to BOTH the source message and the published message
  assert.match(src, /Исходник ↗/);
  assert.match(src, /data-ext/);
  // a DELIVERED post leads with the delivery fact; the plan is collapsed
  assert.match(src, /loadRoutePlan\(sheet, d\.id, d\.published\)/);
  assert.match(src, /route-delivered/, 'delivered fact renders first');
  assert.match(src, /<details/, 'the hypothetical plan collapses for delivered posts');
  // editor tells the owner the formatting is supported
  assert.match(src, /Форматирование Telegram поддерживается/);
  assert.match(src, /rr\.html/, 'editor live preview renders server HTML');
});

test('3.15.5 regen frame polls frame-status; caption edit reports propagation', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // regeneration is async: the UI never shows a false timeout error
  assert.match(src, /tgvRegenFrame/, 'frame button delegates to tgvRegenFrame');
  assert.match(src, /frame-status/, 'the UI polls /frame-status');
  assert.match(src, /publish_note/, 'honest re-publish outcome is surfaced');
  // caption PUT response drives the toast (published_updated / publish_note)
  assert.match(src, /published_updated/, 'caption save reports publication update');
});
