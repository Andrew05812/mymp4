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
  assert.match(src, /\(rc && rc\.html\)/, 'preview uses rendered_caption.html');
  // 3.15.7: the instant cached paint may see a list row WITHOUT
  // rendered_caption — the access must stay null-guarded (the browser QA
  // stand caught the unguarded TypeError this guard now prevents).
  assert.match(src, /var rc = d\.rendered_caption \|\| null/, 'cached paint guards rendered_caption');
  assert.doesNotMatch(src, /esc\(d\.rendered_caption\.text\)/, 'no unguarded rendered_caption access');
  // jump to BOTH the source message and the published message
  assert.match(src, /Исходник ↗/);
  assert.match(src, /data-ext/);
  // a DELIVERED post leads with the delivery fact; the plan is collapsed
  assert.match(src, /loadRoutePlan\(sheet, d\.id, d\.published, d\.route_plan\)/);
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

// -- 3.15.7 owner batch: preview latency + frame error honesty -----------------
test('3.15.7 preview is instant and the refine is ONE round-trip', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // the detail call folds route plan + forward history + frame state
  assert.match(src, /'\/api\/posts\/' \+ postId \+ '\?include=route,forwarded'/,
    'preview detail asks for the bundled payload');
  // cached list row paints immediately, before the network answers
  assert.match(src, /if \(cached\) paintPreview\(cached, false\);/, 'instant cached paint');
  // the route plan uses the prefetched payload when present
  assert.match(src, /if \(prefetched !== undefined\)/, 'route plan skips the extra call');
  assert.match(src, /d\.forwarded !== undefined/, 'forward history skips the extra call');
  assert.match(src, /d\.frame_state !== undefined/, 'frame state skips the extra call');
  // the frame-state probe must NOT fire on the network-free instant paint
  // (only _applyFrameState(refine) adopts/patches a running generation)
  assert.match(src, /function _applyFrameState\(sheet, d, refine\) \{\s*\n\s*var fr = sheet\.querySelector\(\x27\[data-act="frame"\]\x27\);\s*\n\s*if \(!fr \|\| !refine/,
    'frame probe only on the refine pass');
});

test('3.15.7 refine patches the already-painted preview instead of rebuilding it', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // browser E2E caught a race: the refine innerHTML replace destroyed a
  // native <video> that had already got its ticket (streaming) — patch mode.
  assert.match(src, /sheet\.getAttribute\(\x27data-painted\x27\) === String\(d\.id\)/,
    'refine detects the sheet already painted for this post');
  assert.match(src, /sheet\.setAttribute\(\x27data-painted\x27, String\(d\.id\)\)/,
    'full paint marks the sheet');
  assert.match(src, /function _previewCaptionHtml\(d\)/, 'caption editor shared by paint + patch');
  assert.match(src, /function _previewRowHtml\(d\)/, 'links row shared by paint + patch');
  assert.match(src, /function _paintForwarded\(sheet, d\)/, 'forward ledger shared');
  assert.match(src, /if \(sh\) sh\.removeAttribute\(\x27data-painted\x27\)/,
    'closing the preview resets the marker');
});

test('3.15.7 list thumbnails are lazy (viewport-driven)', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /new IntersectionObserver/, 'viewport observer exists');
  assert.match(src, /rootMargin: '250px 0px'/, 'cards near the viewport preload');
  assert.match(src, /_observeThumb\(el, post, pos\)/, 'list thumbs go through the observer');
  // legacy browsers without IO fall back to the eager path
  assert.match(src, /typeof IntersectionObserver === 'undefined'/, 'no-IO fallback');
});

test('3.15.7 frame errors are honest: 10-min poll, 409 resumes, no fake success', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /pollLeft\(400\)/, 'polls ~10 minutes for big videos');
  assert.match(src, /st\.state === 'generating'/, 'explicit generating state');
  assert.match(src, /Генерация прервана/, 'vanished task never claims success');
  assert.doesNotMatch(src, /Кадр уже обновлён — обновляю карточку/,
    'the dishonest idle message is gone');
});

test('3.15.8 frame status polls tolerate transient route failures', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // prod finding 26.12: one 25s api() timeout during a Worker/Funnel
  // brown-out toasted «ошибка связи» while the server kept generating.
  const retries = src.match(/fails \+= 1;/g) || [];
  assert.equal(retries.length, 2,
    'both poll loops (fresh + resumed) retry transient failures');
  assert.match(src, /fails <= 5 && n > 0/, 'retries are bounded');
  assert.match(src, /pollLeft\(400, 0\)/, 'the fail budget resets per poll');
});

test('3.17.0 local ASR describe action exists and polls honestly', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /data-act="describe"/, 'menu has the describe button');
  assert.match(src, /Описание видео \(нейросеть\)/, 'button is labelled');
  assert.match(src, /function tgvDescribe/, 'describe handler exists');
  assert.match(src, /describe-status/, 'status is polled, never faked');
  assert.match(src, /не распознана/, 'empty transcript is honest');
});

test('3.18.0 frame gallery list/select/delete actions exist', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /data-act="frames"/, 'menu has the gallery button');
  assert.match(src, /function tgvFrames/, 'gallery handler exists');
  assert.match(src, /\/frames\/select/, 'select calls the API');
  assert.match(src, /Удалить этот вариант кадра/, 'delete confirms honestly');
});

test('3.19.0 preview exposes gallery + description + ASR actions', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /data-act="gallery"/, 'preview has the gallery button');
  assert.match(src, /data-act="asr"/, 'preview has the describe button');
  assert.match(src, /descBlock/, 'generated description is visible');
});

test('3.20.0 gallery thumbnails load authenticated; description is a friendly panel', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  // the bare <img src=/api/frames/...> 401'd (no X-Init-Data on <img>): the
  // owner saw «кадры не отображаются». Thumbnails now go through the authed
  // blob fetch, same as the post thumbs.
  assert.match(src, /function _frameThumb/, 'authenticated frame fetch exists');
  assert.match(src, /data-fimg/, 'thumbnails render through the fetch');
  assert.doesNotMatch(src, /<img src="\/api\/frames/, 'no bare frame <img> left');
  // tap-a-cell selection + per-cell delete
  assert.match(src, /data-fk/, 'cells open the viewer');
  assert.match(src, /✓ текущий/, 'the current frame is marked');
  // the description panel replaces the cryptic toast
  assert.match(src, /function _showDescriptionPanel/, 'description panel exists');
  assert.match(src, /Повторить/, 'panel offers a retry');
  assert.match(src, /_previewDescBlock/, 'one desc block builder for paint AND refine');
});

test('3.21.0 frame viewer + live transcription stages', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  const ops = readFileSync('app/api/ops.py', 'utf8');
  const framesMod = readFileSync('app/core/frames.py', 'utf8');
  // full-size viewer with actions (owner: «красивый, удобный, многофункциональный»)
  assert.match(src, /tgvFrameViewer/, 'full-size viewer exists');
  assert.match(src, /Сделать текущим/, 'viewer can select');
  assert.match(src, /⏳/, 'visible loading state instead of a black square');
  // honest stages: the slow part is the one-time download, not the ASR
  assert.match(src, /_DESC_STAGES/, 'stage texts exist');
  assert.match(src, /_liveDescribePanel/, 'live panel exists');
  assert.match(ops, /"stage".*"stage"|\["stage"\] =/, 'backend reports stages');
  assert.match(ops, /_describe_state\[post_id\]\["stage"\] = "transcribing"/);
  // prefix pool moments stay INSIDE the fetched bytes
  assert.match(framesMod, /total: float \| None = None/,
    'extract_pool accepts a covered-seconds budget');
  assert.match(ops, /total=_at/,
    'the prefix caller passes the covered moment');
  assert.match(framesMod, /_MIN_POOL_COVER_S/,
    'meaningless tiny pools are skipped');
});

test('3.22.0 fast description = audio of the first minutes only', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('static/ui-posts.js', 'utf8');
  const ops = readFileSync('app/api/ops.py', 'utf8');
  // UI: mode picker with an HONEST fast/full choice
  assert.match(src, /_descChoicePanel/, 'mode picker exists');
  assert.match(src, /data-dmode="fast"/);
  assert.match(src, /data-dmode="full"/);
  assert.match(src, /_startDescribe\(postId, b\.getAttribute\('data-dmode'\)\)/,
    'picker launches the chosen mode');
  assert.match(src, /\{ mode: mode \}/,
    'the POST carries the chosen mode');
  assert.match(src, /prefix: '/, 'a distinct fast stage text exists');
  assert.match(src, /_showDescriptionPanel\(postId, st\.description \|\| '', st\.mode/,
    'result panel knows how the description was produced');
  assert.match(src, /data-dfull/, 'fast result offers the full upgrade');
  // backend: fast mode really fetches a PREFIX instead of the whole file
  assert.match(ops, /fast: bool = False/, 'describe accepts fast mode');
  assert.match(ops, /fetch_prefix_cached\(\s*client, _dv, _frames\.PREFIX_CAP_BYTES,/,
    'fast mode uses the cached range fetch, not the whole download');
  assert.match(ops, /prefix cache hit/, 'repeated fast runs log the zero-network hit');
  assert.match(ops, /tmp_fast\.unlink\(\)/,
    'the scratch prefix file is always cleaned up');
  assert.match(ops, /descmode:/, 'the mode of a saved description is persisted');
  assert.match(ops, /"mode": st\.get\("mode"\)/,
    'describe-status reports the mode');
  assert.match(ops, /does not contain any stream/,
    'no-audio clips are an honest EMPTY result, not an error');
});

test('3.22.4 window title carries the build; frame thumbs are retryable', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync('index.html', 'utf8');
  const posts = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(src, /document\.title = 'mymp4 · v' \+ TGV_BUILD/,
    'the version lives in the window title (Telegram top bar)');
  assert.match(src, /закрыт экспорт — открываю посты внутри приложения/,
    'the in-app fallback toasts WHY instead of being silent');
  assert.match(posts, /data-fretry/, 'a failed frame thumb offers a retry');
  assert.match(posts, /delete _furl\[rn\]/, 'retry drops the failed cache entry');
});

test('3.22.5 frame thumbs are data URLs (blob: does not render in the owner WebView)', async () => {
  const { readFileSync } = await import('node:fs');
  const posts = readFileSync('static/ui-posts.js', 'utf8');
  assert.match(posts, /fr\.readAsDataURL\(b\)/, 'frame thumbs decode via data: URL');
  assert.match(posts, /img\.addEventListener\('error'/,
    'a render failure restores the retry placeholder, never a broken icon');
  assert.match(posts, /im\.onerror = function/, 'the viewer image is guarded too');
});
