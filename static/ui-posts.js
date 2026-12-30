/* mymp4 — 3.7.0 content-management UI (tgvPosts).
 *
 * Post preview + actions (edit description, send, forward, delete), the
 * previous-posts list with select & forward, cross-navigation (source -> posts
 * -> original), the multi-account section, and the password-gate auth screen.
 *
 * Pure extension: it only adds elements/endpoints and reuses the existing
 * `api`, `toast`, and (when present) `tgvOps` helpers. The queue/history
 * navigation is wired by augmenting tgvOps row builders where available; the
 * source "посты" button is injected into source cards at render time.
 */
(function () {
  'use strict';
  var state = { sourceId: null, posts: [], allPosts: [], selected: new Set(), previewPost: null, lastSource: {} };

  function el(html) { var d = document.createElement('div'); d.innerHTML = html.trim(); return d.firstElementChild; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function fmtDate(ts) { if (!ts) return ''; var d = new Date(ts * 1000); return d.toLocaleString(); }
  function toast(m, kind) { if (window.tgvUI && tgvUI.toast) tgvUI.toast(m, kind); else console.warn(m); }

  var KIND_ICON = { photo: '📷', video: '🎬', album: '🖼️', document: '📄', link: '🔗', text: '📝' };
  var KIND_LABEL = { photo: 'Фото', video: 'Видео', album: 'Альбом', document: 'Док.', link: 'Ссылка', text: 'Текст' };
  function kindInfo(k) { return { icon: KIND_ICON[k] || '▪️', label: KIND_LABEL[k] || k || '—' }; }

  // -- api helper (matches the app's global) ---------------------------------
  // 3.11.0: optional opts { signal, timeoutMs }. A caller-supplied signal lets
  // a newer request cancel an outdated in-flight one; every request gets a
  // timeout by default so a stuck connection can never wedge the UI (the
  // 2026-12-12 freeze was aggravated by requests with no timeout at all).
  var _API_TIMEOUT_MS = 25000;
  function api(url, method, body, opts) {
    opts = opts || {};
    var timeoutMs = opts.timeoutMs || _API_TIMEOUT_MS;
    var ctrl = null, timer = null, timedOut = false;
    if (typeof AbortController !== 'undefined') {
      ctrl = new AbortController();
      timer = setTimeout(function () { timedOut = true; ctrl.abort(); }, timeoutMs);
      if (opts.signal) {
        if (opts.signal.aborted) ctrl.abort();
        else opts.signal.addEventListener('abort', function () { ctrl.abort(); });
      }
    }
    // 3.22.5 (owner screenshot: a source showed «Нет прошедших постов»
    // while the server had 26): the Telegram WebView may serve a STALE
    // cached GET even without explicit cache headers. Every API GET is now
    // cache: 'no-store' AND carries a unique _r= buster.
    if ((method || 'GET').toUpperCase() === 'GET') {
      url += (url.indexOf('?') === -1 ? '?' : '&') + '_r=' + Date.now();
    }
    return fetch(url, { method: method || 'GET', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-Init-Data': initData() },
      body: body == null ? undefined : JSON.stringify(body),
      signal: ctrl ? ctrl.signal : opts.signal }).then(function (r) {
      if (timer) clearTimeout(timer);
      // FR-10 (product-completion): MID-SESSION auth loss must be surfaced,
      // not swallowed. 401 = initData expired; 403 = grant expired/revoked.
      // WITHOUT this the app latched `authChecked` forever and every action
      // then failed with a raw English error while the gate was never re-shown.
      // Only access-related 403s trigger it — "owner only"/"not owner" are
      // permission errors, not credential loss.
      if ((r.status === 401 || r.status === 403) && !opts.noAuthGate) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          var d = (j && j.detail) || '';
          if (r.status === 401 || /access expired|not granted/i.test(d)) {
            _handleAuthLoss(r.status, d);
          }
          throw new Error(d || ('HTTP ' + r.status));
        });
      }
      return r.json().then(function (j) {
        if (!r.ok) throw new Error((j && j.detail) || ('HTTP ' + r.status));
        return j;
      });
    }, function (err) {
      if (timer) clearTimeout(timer);
      if (err && err.name === 'AbortError' && timedOut)
        throw new Error('timeout');
      throw err;
    });
  }
  // -- 3.7.5 private media: authorized fetch -> per-document Blob URL --------
  // The media endpoints are now access-gated (valid initData + allow-list +
  // grant). A plain <img src> can't send the auth header, so the browser loads
  // each asset via fetch (with X-Init-Data) into an object URL. Each asset is
  // fetched ONCE and cached here; the cache is capped and revoked on teardown
  // so we never accumulate unbounded Blob URLs or re-download the same file.
  var _mediaCache = new Map();   // "post:pos" -> { url, ok, settled, imgs:[] }
  var _MEDIA_MAX = 200;
  function mediaUrl(postId, pos) {
    return '/api/posts/' + encodeURIComponent(postId) + '/media?pos=' + (pos || 1);
  }
  function _showMediaIcon(imgEl, gone) {
    imgEl.style.display = 'none';
    var ph = imgEl.parentElement && imgEl.parentElement.querySelector('.ph');
    if (ph) {
      ph.style.display = 'flex'; ph.classList.add('unavailable');
      // 2026-12-11: honest state — 410 means the source message was deleted
      // in Telegram ("удалено"), anything else is a load failure ("недоступно").
      if (gone) ph.classList.add('gone');
    }
  }
  function _abortableFetch(url, timeoutMs) {
    // 3.11.0: every media fetch is now bounded in time and cancellable.
    var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, timeoutMs) : null;
    var done = function () { if (timer) clearTimeout(timer); };
    return fetch(url, { headers: { 'X-Init-Data': initData() },
      signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) { done(); return r; }, function (err) { done(); throw err; });
  }
  var _LOAD_TIMEOUT_MS = 20000;
  function loadMedia(postId, pos, imgEl) {
    var key = postId + ':' + (pos || 1);
    var e = _mediaCache.get(key);
    if (e) {
      e.imgs.push(imgEl);
      if (e.settled) { if (e.ok) { imgEl.src = e.url; imgEl.style.display = 'block'; } else { _showMediaIcon(imgEl, e.gone); } }
      return e.promise;
    }
    e = { url: null, ok: false, settled: false, gone: false, imgs: [imgEl] };
    e.promise = _abortableFetch(mediaUrl(postId, pos), _LOAD_TIMEOUT_MS)
      .then(function (r) {
        if (!r.ok) { var err = new Error('http ' + r.status); err.status = r.status; throw err; }
        return r.blob();
      })
      .then(function (b) {
        e.url = URL.createObjectURL(b); e.ok = true; e.settled = true;
        e.imgs.forEach(function (el) {
          el.src = e.url; el.style.display = 'block';
          var ph = el.parentElement && el.parentElement.querySelector('.ph');
          if (ph) ph.style.display = 'none';
        });
      })
      .catch(function (err) {
        e.ok = false; e.settled = true;
        e.gone = !!(err && err.status === 410);
        e.imgs.forEach(function (el) { _showMediaIcon(el, e.gone); });
      });
    _mediaCache.set(key, e);
    _trimMediaCache();
    return e.promise;
  }
  function _trimMediaCache() {
    if (_mediaCache.size <= _MEDIA_MAX) return;
    var it = _mediaCache.keys();
    while (_mediaCache.size > _MEDIA_MAX) {
      var k = it.next().value; if (k === undefined) break;
      var old = _mediaCache.get(k);
      if (old && old.url) { try { URL.revokeObjectURL(old.url); } catch (x) { /* noop */ } }
      _mediaCache.delete(k);
    }
  }
  // -- 3.11.0: card thumbnails (small JPEGs, never full-size assets) ---------
  // List cards must NEVER fetch full-size media: that was the freeze root
  // cause (a card list pulled hundreds of MB of Blobs, one cached video is
  // 617 MB). data-thumb="1" elements fetch the compact /thumb endpoint
  // instead. Own bounded cache; per-request timeout + abort; 410 marks the
  // source as deleted; any failure just keeps the card icon (never fatal).
  var _thumbCache = new Map();  // "post:pos" -> { url, ok, settled, gone, imgs[] }
  // 3.16.4: video cards whose frame is still generating 404 once; the
  // server now schedules generation from /thumb itself, so ONE delayed
  // retry per post per page-load fills the card in without a manual
  // refresh (owner: «всё ещё не вижу в посте просмотр кадра»).
  var _thumbRetried = new Set();
  var _THUMB_MAX = 300;
  var _THUMB_TIMEOUT_MS = 15000;
  function thumbUrl(postId, pos) {
    return '/api/posts/' + encodeURIComponent(postId) + '/thumb?pos=' + (pos || 1);
  }
  // Paint EVERY element bound to this cache entry. Before 3.15.1 only the
  // FIRST caller's imgEl was captured, so a second simultaneously rendered
  // card (source modal + «Все посты» tab) stayed an icon until the DOM was
  // rebuilt — the same multi-element pattern _mediaCache already uses.
  function _paintThumb(e) {
    for (var i = 0; i < e.imgs.length; i++) {
      var img = e.imgs[i];
      if (e.ok) {
        img.src = e.url; img.style.display = 'block';
        var ph = img.parentElement && img.parentElement.querySelector('.ph');
        if (ph) ph.style.display = 'none';
      } else {
        _showMediaIcon(img, e.gone);
      }
    }
  }
  function loadThumb(postId, pos, imgEl) {
    var key = postId + ':' + (pos || 1);
    var e = _thumbCache.get(key);
    if (!e) {
      e = { url: null, ok: false, settled: false, gone: false, imgs: [] };
      _thumbCache.set(key, e);
      _trimThumbCache();
      _abortableFetch(thumbUrl(postId, pos), _THUMB_TIMEOUT_MS)
        .then(function (r) {
          if (!r.ok) { var err = new Error('http ' + r.status); err.status = r.status; throw err; }
          return r.blob();
        })
        .then(function (b) {
          e.url = URL.createObjectURL(b); e.ok = true; e.settled = true;
          _paintThumb(e);
        })
        .catch(function (err) {
          e.settled = true;
          var _st = err && err.status;
          e.gone = !!(err && err.status === 410);
          if (_st === 404 && (pos || 1) === 1 && !_thumbRetried.has(key)) {
            _thumbRetried.add(key);
            setTimeout(function () {
              _thumbCache.delete(key);
              loadThumb(postId, pos, imgEl);
            }, 8000);
          }
          _paintThumb(e);
        });
    }
    if (e.imgs.indexOf(imgEl) === -1) e.imgs.push(imgEl);
    if (e.settled) _paintThumb(e);
  }
  function _trimThumbCache() {
    if (_thumbCache.size <= _THUMB_MAX) return;
    var it = _thumbCache.keys();
    while (_thumbCache.size > _THUMB_MAX) {
      var k = it.next().value; if (k === undefined) break;
      var old = _thumbCache.get(k);
      if (old && old.url) { try { URL.revokeObjectURL(old.url); } catch (x) { /* noop */ } }
      _thumbCache.delete(k);
    }
  }
  // 3.13.0 T6.2: drop one cached card thumbnail (the blob is revoked, so the
  // next loadThumb fetches the NEW asset — used after frame regeneration,
  // where the cached JPEG is the OLD frame).
  function invalidateThumb(postId, pos) {
    var key = postId + ':' + (pos || 1);
    var e = _thumbCache.get(key);
    if (e) {
      if (e.url) { try { URL.revokeObjectURL(e.url); } catch (x) { /* noop */ } }
      _thumbCache.delete(key);
    }
  }
  // 3.15.7 (owner: «список постов грузится долго»): a 100-card list used to
  // fire 100 parallel /thumb requests through the Worker at once. Only the
  // cards near the viewport are fetched now; the rest wait for the scroll
  // (IntersectionObserver, 250px margin). No IO support -> the old eager
  // behaviour (never a blank card).
  var _thumbObserver = null;
  var _thumbWait = new Map();   // observed target element -> [imgEl, post, pos]…
  function _observeThumb(el, post, pos) {
    if (typeof IntersectionObserver === 'undefined') { loadThumb(post, pos, el); return; }
    // The <img> itself starts display:none (no layout box -> never
    // intersects!) — watch its visible wrapper instead: .mwrap, or the
    // parent element. (Browser QA caught the deadlock: 4 thumbs never loaded.)
    var target = el.closest ? (el.closest('.mwrap') || el.parentElement || el) : el;
    if (!_thumbObserver) {
      _thumbObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) {
          if (!en.isIntersecting) return;
          var t = en.target;
          _thumbObserver.unobserve(t);
          var waiters = _thumbWait.get(t) || [];
          _thumbWait.delete(t);
          waiters.forEach(function (w) {
            if (!w.el.isConnected) return;
            w.el.removeAttribute('data-thumb-wait');
            loadThumb(w.post, w.pos, w.el);
          });
        });
      }, { root: null, rootMargin: '250px 0px' });
    }
    var list = _thumbWait.get(target) || [];
    list.push({ el: el, post: post, pos: pos });
    _thumbWait.set(target, list);
    el.setAttribute('data-thumb-wait', '1');
    if (list.length === 1) _thumbObserver.observe(target);
  }
  function _pruneThumbWait() {
    if (_thumbWait.size <= 300) return;
    _thumbWait.forEach(function (ws, target) {
      if (!target.isConnected) {
        try { _thumbObserver.unobserve(target); } catch (x) { /* noop */ }
        _thumbWait.delete(target);
      }
    });
  }
  // Call after setting innerHTML that contains .mreal[data-post] media elements.
  // data-thumb="1" -> compact thumbnail endpoint (lazy, viewport-driven);
  // otherwise -> full media.
  function hydrateMedia(container) {
    if (!container) return;
    _pruneThumbWait();
    container.querySelectorAll('.mreal[data-post]').forEach(function (el) {
      var post = Number(el.getAttribute('data-post'));
      var pos = Number(el.getAttribute('data-pos') || 1);
      if (el.getAttribute('data-thumb') === '1') _observeThumb(el, post, pos);
      else loadMedia(post, pos, el);
    });
  }
  // FR-04 (product-completion): after a frame regeneration the cached blob is
  // dropped (invalidateThumb) but the ALREADY RENDERED <img> elements keep the
  // stale object URL forever. Re-run hydration for every visible thumbnail of
  // this post so the operator really SEES the new frame, and refresh the open
  // catalogs (card grids are rebuilt from fresh API data).
  function rehydratePostThumbs(postId) {
    document.querySelectorAll('.mreal[data-post="' + postId + '"][data-thumb="1"]').forEach(function (el) {
      try { el.removeAttribute('src'); } catch (x) { /* noop */ }
      el.style.display = 'none';
      var ph = el.parentElement && el.parentElement.querySelector('.ph');
      if (ph) ph.style.display = '';
      loadThumb(postId, Number(el.getAttribute('data-pos') || 1), el);
    });
  }
  function refreshPostCatalogs() {
    try { if (state.sourceId) refreshPosts(); } catch (x) { /* noop */ }
    try { if (allPostsTabActive()) loadAllPostsData(0, false); } catch (x) { /* noop */ }
  }
  function revokeMedia() {
    _mediaCache.forEach(function (e) { if (e.url) { try { URL.revokeObjectURL(e.url); } catch (x) { /* noop */ } } });
    _mediaCache.clear();
    _thumbCache.forEach(function (e) { if (e.url) { try { URL.revokeObjectURL(e.url); } catch (x) { /* noop */ } } });
    _thumbCache.clear();
  }
  // <img> placeholder for private media: the icon shows until the authorized
  // fetch fills in a Blob URL (or stays if it fails / is absent).
  // 2026-12-11: video cards NEVER auto-fetch the full file (a Blob download of
  // an 88 MB video in the card list is impractical on mobile WebView). A
  // single video with a generated frame renders that frame as an <img> (the
  // media endpoint serves the frame JPEG for pos=1); without a frame the card
  // shows only the type icon. Actual playback happens in the preview, where a
  // native <video> streams the bytes progressively via a short-lived ticket.
  // listMode=true (cards in lists): emits data-thumb="1" so hydrateMedia
  // fetches the compact thumbnail endpoint, never the full-size asset. In
  // listMode, documents/animations render icon-only -- their full files must
  // never be pulled for a card (preview still shows them on demand).
  function mediaImg(post, pos, icon, mtype, listMode) {
    var i = esc(icon || '▪️');
    var kind = mtype || (pos === 1 ? post.kind : '') || '';
    var attrs = ' class="mreal" data-post="' + esc(post.id) + '" data-pos="' + (pos || 1) + '" ' +
      (listMode ? 'data-thumb="1" ' : '');
    if (kind.indexOf('video') === 0) {
      if (pos === 1 && post.frame_path) {
        return '<div class="mwrap"><img' + attrs + 'alt="' + i + '" style="display:none">' +
          '<div class="ph" style="display:flex">' + i + '</div></div>';
      }
      return '<div class="mwrap"><div class="ph" style="display:flex">' + i + '</div></div>';
    }
    if (listMode && (kind.indexOf('document') === 0 || kind.indexOf('animation') === 0)) {
      return '<div class="mwrap"><div class="ph" style="display:flex">' + i + '</div></div>';
    }
    return '<div class="mwrap"><img' + attrs + 'alt="' + i + '" style="display:none">' +
      '<div class="ph" style="display:flex">' + i + '</div>' +
      '</div>';
  }

  // -- 2026-12-11 native video streaming (ticket URL) -------------------------
  // <video src> cannot send X-Init-Data, so the preview asks the API for a
  // short-lived ticket bound to (post,pos) and points <video> at the media
  // endpoint with it. The server answers with real bytes + HTTP Range (206),
  // so Telegram WebView / Android Chrome streams progressively and plays with
  // sound -- no full-file Blob wait. Honest states: a status line while the
  // server prepares/buffers, an explicit retry on failure -- never a silent
  // "недоступно" and never a fake success.
  function videoPlayerHtml(post, pos) {
    // 3.15.3 poster-first: раньше <video> монтировался (и начинал стримить
    // тикет+Range от Telegram) САМ при рендере — список постов открывал
    // десятки параллельных потоков (зависания Mini App) и «грузил сразу».
    // Теперь при рендере показывается маленький кадр (тот же /thumb), а байты
    // поток начинается только после первого нажатия на «▶».
    return '<div class="mwrap vwrap">' +
      '<img class="mreal vposter" data-post="' + esc(post.id) + '" data-pos="' + (pos || 1) + '" data-thumb="1" alt="" style="display:none">' +
      '<div class="ph" style="display:flex">🎬</div>' +
      '<button type="button" class="vplay" aria-label="Воспроизвести видео">▶</button>' +
      '<video class="vplayer" style="display:none" controls playsinline preload="metadata" data-post="' + esc(post.id) + '" data-pos="' + (pos || 1) + '"></video>' +
      '<div class="vstate" style="display:none"></div>' +
      '</div>';
  }
  // 3.14.1: ONE shared remount-with-resume path for every recovery route
  // (ticket reissue, network auto-retry, manual «Повторить») — a Range GET
  // is idempotent, so re-mounting never duplicates an operation, and the
  // user's position survives every recovery.
  function _remountResuming(v, at) {
    v.removeAttribute('src');
    v.load();
    var resume = function () {
      v.removeEventListener('loadedmetadata', resume);
      try { if (at > 0 && isFinite(at)) v.currentTime = at; } catch (e) {}
    };
    v.addEventListener('loadedmetadata', resume);
    mountVideoPlayer(v);
  }
  function _vstate(v, text, retry) {
    var box = v.parentElement && v.parentElement.querySelector('.vstate');
    if (!box) return;
    if (!text) { box.style.display = 'none'; box.innerHTML = ''; return; }
    box.style.display = 'flex';
    box.innerHTML = '';
    var span = document.createElement('span');
    span.textContent = text;
    box.appendChild(span);
    if (retry) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = 'Повторить';
      btn.onclick = function (ev) {
        ev.stopPropagation();
        var at = v.currentTime || 0;
        v.dataset.tRetry = '';
        _remountResuming(v, at);
      };
      box.appendChild(btn);
    }
  }
  function mountVideoPlayer(v) {
    var postId = Number(v.getAttribute('data-post'));
    var pos = Number(v.getAttribute('data-pos') || 1);
    _vstate(v, 'Загрузка видео…', false);
    api('/api/posts/' + postId + '/media-ticket?pos=' + pos, 'POST')
      .then(function (t) {
        if (!t || !t.ticket) throw new Error('нет тикета');
        v.dataset.t = t.ticket;     // 3.12.0: track the live ticket + expiry
        v.dataset.texp = t.exp;
        v.src = mediaUrl(postId, pos) + '&exp=' + encodeURIComponent(t.exp) +
                '&ticket=' + encodeURIComponent(t.ticket);
        v.load();
      })
      .catch(function (e) { _vstate(v, 'Не удалось загрузить видео', true); });
  }
  function mountVideoPlayers(container) {
    if (!container) return;
    container.querySelectorAll('video.vplayer[data-post]').forEach(function (v) {
      // 3.14.0 stall watchdog: a server/Telegram transfer can die WITHOUT a
      // media error event (the connection just stops) — the element then
      // sits in `waiting` forever (the "video freezes" symptom). After 25s
      // of no progress the state becomes honest + offers a retry.
      var stallTimer = null;
      function clearStall() {
        if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; }
      }
      v.onwaiting = function () {
        if (v.readyState >= 3) return;
        _vstate(v, 'Загрузка видео…', false);
        if (!stallTimer) {
          stallTimer = setTimeout(function () {
            stallTimer = null;
            if (v.readyState < 3 && v.isConnected) {
              if (window.tgvDiag) window.tgvDiag.push(
                { t: Date.now(), kind: 'media', d: 'post ' + v.getAttribute('data-post') + ' stall', s: '-', ms: 0 });
              _vstate(v, 'Поток остановлен — нет данных', true);
            }
          }, window.__tgvStallMs || 25000);  // test hook: browser trials shrink this
        }
      };
      v.onplaying = function () { clearStall(); _vstate(v, '', false); };
      v.oncanplay = function () { clearStall(); _vstate(v, '', false); };
      v.onerror = function () {
        clearStall();
        // 3.12.0: the player keeps firing ordinary Range requests with the
        // ticket from setSrc; if that ticket has expired (a sheet open for
        // ~the 15-minute TTL) it is reissued EXACTLY ONCE automatically, then
        // the honest error state with a manual «Повторить» remains.
        if (v.dataset.t && v.dataset.texp &&
            Date.now() / 1000 > Number(v.dataset.texp) - 10 &&
            !v.dataset.tRetry) {
          v.dataset.tRetry = '1';
          // 3.14.2: this branch used to re-mount manually and LOSE the
          // playback position. It now shares the one resume-preserving path
          // with the network-error and manual-retry branches (_remountResuming):
          // reissue the ticket, then continue from the same currentTime.
          if (window.tgvDiag) window.tgvDiag.push(
            { t: Date.now(), kind: 'media', d: 'post ' + v.getAttribute('data-post') + ' ticket-expired->reissue', s: '-', ms: 0 });
          _remountResuming(v, v.currentTime || 0);
          return;
        }
        // 3.14.0: ONE automatic recovery for a plain network error (the
        // server aborts a truncated stream on purpose so the player can
        // resume): re-fetch a ticket and continue from the same position.
        // Idempotent by construction — a GET Range is a read, never a
        // duplicate operation.
        if (!v.dataset.tNetRetry && v.isConnected) {
          v.dataset.tNetRetry = '1';
          if (window.tgvDiag) window.tgvDiag.push(
            { t: Date.now(), kind: 'media', d: 'post ' + v.getAttribute('data-post') + ' error->recover', s: '-', ms: 0 });
          _remountResuming(v, v.currentTime || 0);
          return;
        }
        _vstate(v, 'Не удалось загрузить видео', true);
      };
      // 3.15.3 poster-first: байты НЕ грузятся при рендере. Первый тап по
      // «▶» скрывает кадр и монтирует player (дальше — вся штатная логика
      // тикета/восстановлений выше).
      var wrap = v.parentElement;
      var playBtn = wrap && wrap.querySelector('.vplay');
      if (playBtn && !v.dataset.tapBound) {
        v.dataset.tapBound = '1';
        playBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          var poster = wrap.querySelector('.vposter');
          if (poster) poster.style.display = 'none';
          var ph = wrap.querySelector('.ph');
          if (ph) ph.style.display = 'none';
          playBtn.style.display = 'none';
          v.style.display = 'block';
          mountVideoPlayer(v);
        });
      }
    });
  }
  function initData() {
    // The app's global `tg` (ui-logic/index.html) holds the signed init data —
    // the same source the core api() uses. Fall back to TELEGRAM.WebApp.
    try { if (window.tg && window.tg.initData) return window.tg.initData; } catch (e) {}
    if (window.TELEGRAM && TELEGRAM.WebApp && TELEGRAM.WebApp.initData) return TELEGRAM.WebApp.initData;
    try { if (window.Telegram && Telegram.WebApp && Telegram.WebApp.initData) return Telegram.WebApp.initData; } catch (e) {}
    var m = document.cookie.match(/(?:^|; )init=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  function setInit(v) { try { if (window.tgvLogic && tgvLogic.setInitData) { tgvLogic.setInitData(v); return; } } catch (e) {} }

  // -- previous-posts list ---------------------------------------------------
  function openPosts(sourceId) {
    state.sourceId = sourceId;
    state.selected = new Set();
    var src = ((window.tgvState && window.tgvState.sources) || []).find(function (x) { return x.id === sourceId; });
    if (src) state.lastSource = src;
    var modal = byId('postsModal');
    if (byId('postsTitle')) byId('postsTitle').textContent = 'Посты: ' + (src ? src.title : sourceId);
    byId('postsList').innerHTML = '<div style="padding:16px;color:var(--hint)">Загрузка…</div>';
    modal.classList.add('open');
    refreshPosts();
  }

  function refreshPosts() {
    if (!state.sourceId) return;
    api('/api/posts?source_id=' + encodeURIComponent(state.sourceId) + '&limit=50' +
        (allPostsState.published ? '&published_only=1' : ''))
      .then(function (j) { state.posts = j.posts || []; renderPosts(j.count); })
      .catch(function (e) { toast('Ошибка: ' + e.message, 'error'); byId('postsList').innerHTML = '<div style="padding:16px;color:var(--hint)">' + esc(e.message) + '</div>'; });
  }

  // 3.13.0 T10.2 (FR-07): refresh WHATEVER catalog view is open. The old
  // code only refreshed when a source filter was active, so edits made from
  // the "Все посты" tab silently stayed stale until the next navigation.
  function refreshCatalog() {
    if (state.sourceId) refreshPosts();
    if (allPostsTabActive()) loadAllPostsData(0, false);
  }

  function postThumb(p) {
    // Prefer a REAL asset (photo/document/animation thumbnail, or the video
    // frame). Fall back to the content-type icon only when there is no real
    // media to show.
    if (p.items && p.items.length && p.items[0].file_id) return mediaImg(p, 1, kindInfo(p.kind).icon, p.items[0].media_type, true);
    var ki = kindInfo(p.kind); return ki.icon;
  }
  function postTitle(p) {
    if (p.items && p.items.length) { var t = p.items[0].caption; if (t) return t; }
    if (p.caption) return p.caption;
    var ki = kindInfo(p.kind); return ki.label + ' #' + p.origin_msg_id;
  }

  // Shared card markup + wiring so the per-source modal and the global
  // "Previous Posts" tab render identical rows and reuse the same preview/menu
  // (both resolve by post id).
  function postCardHtml(p) {
    var ki = kindInfo(p.kind);
    var n = p.items && p.items.length ? ' · ' + p.items.length + ' фото' : '';
    // 3.15.3: честные гиперпереходы — ссылка на ОРИГИНАЛ в Telegram (↗)
    // (публичные — t.me/<username>, приватные супергруппы — t.me/c/, куда
    // заходят участники) и бейдж «опубликован» (вердиккт самой очереди).
    var links = '';
    if (p.src_link && p.src_link.url) {
      links += '<a data-ext href="' + esc(p.src_link.url) + '" ' +
        'title="Открыть оригинал в Telegram">↗</a> ';
    }
    if (p.published) {
      links += '<span class="kindtag" title="Опубликовано (доставлено)">опубл.</span> ';
    }
    return '<div class="postcard" data-post="' + p.id + '" tabindex="0">' +
      '  <label class="pcheck" data-pcheck="' + p.id + '" title="Выбрать" aria-label="Выбрать">' + (state.selected.has(p.id) ? '✓' : '') + '</label>' +
      '  <div class="pthumb">' + postThumb(p) + '</div>' +
      '  <div class="pbody"><div class="ptitle">' + esc(postTitle(p)) + '</div>' +
      '    <div class="pmeta"><span class="kindtag">' + ki.label + n + '</span><span>' + esc(fmtDate(p.ts)) + '</span>' + links + '</div></div>' +
      '  <button type="button" class="pmenu" data-pmenu="' + p.id + '" aria-label="Действия">⋯</button>' +
      '</div>';
  }
  function wirePostCard(card, p) {
    card.addEventListener('click', function (e) {
      if (e.target.closest('[data-pcheck]') || e.target.closest('[data-pmenu]') ||
          e.target.closest('a')) return;
      openPreview(p.id);
    });
    card.querySelector('[data-pcheck]').addEventListener('click', function (e) {
      e.stopPropagation();
      var id = Number(e.currentTarget.getAttribute('data-pcheck'));
      if (state.selected.has(id)) state.selected.delete(id); else state.selected.add(id);
      e.currentTarget.textContent = state.selected.has(id) ? '✓' : '';
      e.currentTarget.classList.toggle('on', state.selected.has(id));
      updateForwardBar();
    });
    card.querySelector('[data-pmenu]').addEventListener('click', function (e) { e.stopPropagation(); openPostMenu(p.id, e.currentTarget); });
  }
  function renderPostsInto(box, posts) {
    box.innerHTML = '';
    if (!posts.length) { box.innerHTML = '<div style="padding:16px;color:var(--hint);text-align:center">Нет прошедших постов</div>'; return; }
    posts.forEach(function (p) { var card = el(postCardHtml(p)); wirePostCard(card, p); box.appendChild(card); });
    hydrateMedia(box);
  }
  function renderPosts(count) {
    renderPostsInto(byId('postsList'), state.posts);
    updateForwardBar();
  }

  // -- FR-09: global "Предыдущие посты" tab ----------------------------------
  // 3.15.3: published=true по умолчанию — владелец хочет видеть сначала
  // реально доставленные посты; галочка в панели фильтров снимается.
  var allPostsState = { q: '', source_id: null, kind: '', offset: 0, total: 0,
                        loading: false, published: true };
  var ALL_PAGE = 100;
  function loadAllPosts() {
    var pane = byId('ops-posts'); if (!pane) return;
    pane.innerHTML =
      '<div class="panehead"><b>Предыдущие посты</b>' +
      '<button type="button" class="iconbtn" data-oprefresh="posts" aria-label="Обновить" title="Обновить">⟳</button></div>' +
      '<div class="panebar" style="display:flex;gap:6px;flex-wrap:wrap;padding:4px 0">' +
      '  <input type="search" id="allQ" placeholder="Поиск по тексту / № / ссылке поста" value="' + esc(allPostsState.q) + '" style="flex:1;min-width:130px">' +
      '  <select id="allSrc" aria-label="Источник" style="max-width:150px"><option value="">Все источники</option></select>' +
      '  <select id="allKind" aria-label="Тип" style="max-width:130px">' +
      '    <option value="">Все типы</option><option value="video">Видео</option>' +
      '    <option value="photo">Фото</option><option value="album">Альбом</option>' +
      '    <option value="document">Документ</option><option value="link">Ссылка</option>' +
      '    <option value="text">Текст</option></select>' +
      '  <label class="tgv-chk" style="display:flex;align-items:center;gap:6px;font-size:13px;flex-basis:100%">' +
      '    <input type="checkbox" id="allPub"' + (allPostsState.published ? ' checked' : '') + '>Только опубликованные</label>' +
      '</div>' +
      '<div id="allMeta" style="font-size:12px;color:var(--hint);padding:6px 2px"></div>' +
      '<div id="allList"></div>' +
      '<div style="text-align:center;padding:10px"><button type="button" class="btn plain" id="allMore" style="display:none">Загрузить ещё</button></div>';
    var ssel = byId('allSrc');
    ((window.tgvState && window.tgvState.sources) || []).forEach(function (s) {
      var o = document.createElement('option'); o.value = s.id; o.textContent = (s.title || ('#' + s.id)); ssel.appendChild(o);
    });
    ssel.value = allPostsState.source_id || '';
    byId('allKind').value = allPostsState.kind || '';
    var q = byId('allQ'), st = null;
    q.addEventListener('input', function () { clearTimeout(st); st = setTimeout(function () { allPostsState.q = q.value; loadAllPostsData(0, false); }, 350); });
    ssel.addEventListener('change', function () { allPostsState.source_id = ssel.value ? Number(ssel.value) : null; loadAllPostsData(0, false); });
    byId('allKind').addEventListener('change', function () { allPostsState.kind = this.value; loadAllPostsData(0, false); });
    byId('allPub').addEventListener('change', function () { allPostsState.published = this.checked; loadAllPostsData(0, false); });
    byId('allMore').addEventListener('click', function () { loadAllPostsData(allPostsState.offset, true); });
    loadAllPostsData(0, false);
  }
  // 3.11.0: request lifecycle. The old code dropped every request that
  // arrived while one was in flight (`if (loading) return;`) -- a fast search
  // silently lost queries and the list never reflected the newest text. Now
  // each request gets a sequence number and its own AbortController: a newer
  // request cancels the outdated in-flight one, and stale responses are
  // ignored instead of overwriting fresher results (same pattern as load()).
  var _allSeq = 0;
  var _allCtrl = null;
  function loadAllPostsData(offset, append) {
    if (_allCtrl) { try { _allCtrl.abort(); } catch (x) { /* noop */ } }
    _allCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var seq = ++_allSeq;
    allPostsState.loading = true;
    var list = byId('allList');
    var params = 'limit=' + ALL_PAGE + '&offset=' + offset;
    if (allPostsState.source_id) params += '&source_id=' + allPostsState.source_id;
    if (allPostsState.kind) params += '&kind=' + encodeURIComponent(allPostsState.kind);
    if (allPostsState.q) params += '&q=' + encodeURIComponent(allPostsState.q);
    if (allPostsState.published) params += '&published_only=1';
    if (!append) list.innerHTML = '<div style="padding:16px;color:var(--hint)">Загрузка…</div>';
    api('/api/posts?' + params, 'GET', null, { signal: _allCtrl ? _allCtrl.signal : undefined })
      .then(function (j) {
        if (seq !== _allSeq) return;  // a newer request superseded this one
        allPostsState.loading = false;
        var rows = j.posts || [];
        allPostsState.total = j.count || 0;
        allPostsState.offset = offset + rows.length;
        state.allPosts = append ? state.allPosts.concat(rows) : rows;
        if (append) {
          rows.forEach(function (p) { var c = el(postCardHtml(p)); wirePostCard(c, p); list.appendChild(c); });
          hydrateMedia(list);
        } else { renderPostsInto(list, state.allPosts); }
        byId('allMeta').textContent = allPostsState.total + ' пост(ов) · показано ' + state.allPosts.length;
        byId('allMore').style.display = state.allPosts.length < allPostsState.total ? 'inline-block' : 'none';
        updateForwardBar();
      }).catch(function (e) {
        if (seq !== _allSeq) return;  // stale/cancelled -- a newer request owns the UI
        allPostsState.loading = false;
        if (e && (e.name === 'AbortError' || /aborted/i.test(String(e.message)))) return;
        list.innerHTML = '<div style="padding:16px;color:var(--hint)">' + esc(e.message) + '</div>';
      });
  }
  function allPostsTabActive() { var el = byId('ops-posts'); return !!(el && !el.hidden); }

  // floating forward bar (reuses bulkbar pattern)
  function updateForwardBar() {
    var bar = byId('forwardBar');
    if (!bar) return;
    var n = state.selected.size;
    bar.style.display = n ? 'flex' : 'none';
    if (byId('forwardCount')) byId('forwardCount').textContent = n;
  }

  // -- post menu (simple action sheet) ---------------------------------------
  function openPostMenu(postId, anchor) {
    var existing = byId('pmenuSheet');
    if (existing) {
      // 3.15.3: повторное нажатие на «⋯» ЗАКРЫВАЕТ меню того же поста
      // (раньше оно просто перерисовывалось и «не скрывалось»).
      var same = existing.getAttribute('data-post') === String(postId);
      existing.remove();
      if (same) return;
    }
    // resolve the post from EITHER catalog list (per-source modal or the
    // global «Все посты» tab) so the kind-conditional actions work everywhere.
    var p = state.posts.find(function (x) { return x.id === postId; });
    if (!p && state.allPosts) {
      p = state.allPosts.find(function (x) { return x.id === postId; });
    }
    var sheet = el(
      '<div id="pmenuSheet" class="tsheet" style="position:fixed;left:50%;bottom:84px;transform:translateX(-50%);z-index:220;width:calc(100% - 28px);max-width:300px;max-height:none;padding:6px">' +
      '  <button type="button" class="btn" data-act="preview" style="width:100%;margin:3px 0">Просмотр</button>' +
      '  <button type="button" class="btn" data-act="edit" style="width:100%;margin:3px 0">Редактировать описание</button>' +
      (p && p.kind === 'video'
        ? '  <button type="button" class="btn" data-act="frame" style="width:100%;margin:3px 0" title="Сгенерировать новый случайный кадр для видео">Новый кадр</button>'
          + '  <button type="button" class="btn" data-act="frames" style="width:100%;margin:3px 0" title="Все уже сгенерированные кадры поста: выбрать, удалить">🖼 Кадры поста</button>'
          + '  <button type="button" class="btn" data-act="describe" style="width:100%;margin:3px 0" title="Нейросеть расшифрует речь в видео и добавит текст первым блоком в описание поста. Работает локально, без интернета">🎙 Описание видео (нейросеть)</button>'
        : '') +
      '  <button type="button" class="btn" data-act="send" style="width:100%;margin:3px 0">Переслать</button>' +
      '  <button type="button" class="btn" data-act="open" style="width:100%;margin:3px 0">Открыть в Telegram</button>' +
      '  <button type="button" class="btn" data-act="delete" style="width:100%;margin:3px 0;background:var(--dest);color:#fff">Удалить</button>' +
      '</div>');
    sheet.setAttribute('data-post', String(postId));
    document.body.appendChild(sheet);
    sheet.addEventListener('click', function (e) {
      var b = e.target.closest('[data-act]'); if (!b) return;
      var act = b.getAttribute('data-act');
      sheet.remove();
      if (act === 'preview') openPreview(postId);
      else if (act === 'edit') openEditor(postId);
      else if (act === 'frame') {
        // FR-04 (product-completion): the regen action is reachable straight
        // from the card menu (not only inside the preview); the visible card
        // image really updates (rehydrate + catalog refresh).
        // 3.15.6: the same async contract as the preview button — poll
        // /frame-status instead of a false instant «Кадр обновлён».
        tgvRegenFrame(postId, b, null, { menu: true });
        return;
      }
      else if (act === 'describe') { tgvDescribe(postId); return; }
      else if (act === 'frames') { tgvFrames(postId); return; }
      else if (act === 'send') { state.selected = new Set([postId]); openForward(); }
      else if (act === 'open') { api('/api/posts/' + postId).then(function (d) { if (d.link && d.link.url) { var ol = window.tgvOpenLink || (window.TGV_LOGIC && window.TGV_LOGIC.tgvOpenLink); (ol ? ol(d.link.url) : window.open(d.link.url, '_blank')); } else toast('Ссылка недоступна', 'error'); }); }
      else if (act === 'delete') {
        // 3.13.0 T10.3 (FR-07): honest deletion flow — first check the queue:
        // active tasks for this post would fail after the row is gone, so the
        // operator explicitly decides (cancel the tasks too, or keep them and
        // refuse the delete). The confirm text names exactly what happens.
        api('/api/posts/' + postId + '/queue-tasks', 'GET').then(function (qt) {
          var active = ((qt && qt.items) || []).filter(function (t) {
            return t.status === 'pending' || t.status === 'processing' ||
                   t.status === 'sending' || t.status === 'retry_wait';
          });
          if (active.length) {
            var ids = active.map(function (t) { return t.id; }).join(', ');
            if (!confirm('У поста #' + postId + ' есть активные задачи в очереди (' +
              active.length + ', #' + ids + '). Они останутся без поста и будут ошибаться.\n\nOK — отменить задачи и удалить пост; Отмена — не удалять.')) return;
            api('/api/posts/' + postId + '/delete', 'POST', { cancel_tasks: true })
              .then(function () { toast('Пост удалён, ' + active.length + ' задач отменено'); refreshCatalog(); })
              .catch(function (e) { toast(e.message, 'error'); });
            return;
          }
          if (!confirm('Удалить пост #' + postId + '? Пост исчезнет из каталога (отправка уже доставленных копий не откатывается, история остаётся).')) return;
          api('/api/posts/' + postId + '/delete', 'POST')
            .then(function () { toast('Пост удалён'); refreshCatalog(); })
            .catch(function (e) { toast(e.message, 'error'); });
        }).catch(function () {
          // queue check unavailable -> fall back to the plain delete
          if (!confirm('Удалить пост #' + postId + '?')) return;
          api('/api/posts/' + postId + '/delete', 'POST')
            .then(function () { toast('Пост удалён'); refreshCatalog(); })
            .catch(function (e) { toast(e.message, 'error'); });
        });
      }
    });
  }

  // -- preview ---------------------------------------------------------------
  function openPreview(postId) {
    // 3.15.7 (owner: «переход к просмотру поста долгий»): open the preview
    // INSTANTLY from the list entry already in memory — the list payload
    // carries the same fields minus capture meta — then refine when the
    // detail round-trip lands. One slow Worker→Funnel RTT no longer gates
    // the whole screen.
    var cached = state.posts.find(function (x) { return x.id === postId; })
      || (state.allPosts || []).find(function (x) { return x.id === postId; })
      || null;
    if (cached) paintPreview(cached, false);
    // 3.15.7: ONE refine round-trip carries everything the preview shows
    // (detail + route plan + forward history + frame state) — previously
    // three sequential Worker→Funnel calls after this one.
    api('/api/posts/' + postId + '?include=route,forwarded').then(function (d) {
      paintPreview(d, true);
    }).catch(function (e) {
      if (!cached) toast('Ошибка: ' + e.message, 'error');
    });
  }
  // 3.20.0: the 🎙 description block is built in ONE place, so the full
  // paint AND the in-place refine patch show the same thing (the refine
  // path used to drop the description silently).
  function _previewDescBlock(d) {
    return d.description
      ? '<div style="padding:6px 8px;margin:0 0 6px;border-left:3px solid #8b5cf6;' +
        'background:rgba(139,92,246,.08);border-radius:6px;font-size:13px">' +
        '<b style="color:#8b5cf6">🎙 Описание (озвучка видео):</b> ' + esc(d.description) + '</div>'
      : '';
  }
  function paintPreview(d, refine) {
      var sheet = byId('previewSheet');
      // 3.15.7 (browser E2E caught a race): the refine response for the sheet
      // that is ALREADY painted for this post must NOT rebuild the DOM — the
      // user may have already tapped ▶ (the native <video> got its ticket
      // and is streaming); a whole-sheet innerHTML replace would destroy the
      // live player. Patch the text blocks in place instead.
      if (refine && sheet && state.previewPost && state.previewPost.id === d.id
          && sheet.getAttribute('data-painted') === String(d.id)) {
        state.previewPost = d;
        var capEl0 = sheet.querySelector('.pcaption');
        if (capEl0) capEl0.innerHTML = _previewDescBlock(d) + _previewCaptionHtml(d);
        var rowEl0 = sheet.querySelector('.prow');
        if (rowEl0) rowEl0.innerHTML = _previewRowHtml(d);
        var h3 = sheet.querySelector('.theader h3');
        if (h3) h3.textContent = kindInfo(d.kind).label + ' · ' + ((d.source && d.source.title) || '');
        var backEl = sheet.querySelector('[data-act="back"]');
        if (backEl) backEl.onclick = function () { closePreview(); navigateToSource(d.source && d.source.channel_id); };
        loadRoutePlan(sheet, d.id, d.published, d.route_plan);
        _paintForwarded(sheet, d);
        _applyFrameState(sheet, d, true);
        return;
      }
      state.previewPost = d;
      var ki = kindInfo(d.kind);
      var media;
      if (d.kind === 'album' && d.items && d.items.length > 1) {
        // A real album: show every item's actual asset (or its icon if absent).
        // Video items get a native streaming player (2026-12-11), photos and
        // documents keep the authorized Blob fetch.
        media = '<div class="album">' + d.items.map(function (it) {
          var icon = kindIcon(it.media_type);
          var inner;
          if (!it.file_id) inner = '<div class="ph">' + icon + '</div>';
          else if ((it.media_type || '').indexOf('video') === 0) inner = videoPlayerHtml(d, it.pos);
          else inner = mediaImg(d, it.pos, icon, it.media_type);
          // 3.13.0 T9.2: each album item links to its ORIGINAL message (the
          // server builds the link for item.origin_msg_id; private sources
          // get the honest "no link" note instead of a dead URL).
          var linkHtml = '';
          if (d.item_links && d.item_links[it.pos - 1]) {
            var il = d.item_links[it.pos - 1];
            linkHtml = il.url
              ? ' <a class="alitem-link" data-ext href="' + esc(il.url) + '" title="Открыть оригинал">↗</a>'
              : (il.reason ? ' <span class="alitem-nolink" title="' + esc(il.reason) + '">✉</span>' : '');
          }
          return '<div class="acell">' + inner + linkHtml + '</div>';
        }).join('') + '</div>';
      } else if (d.kind === 'video' && d.items && d.items.length && d.items[0].file_id) {
        // Single video: a native <video> streaming player (ticket URL + HTTP
        // Range). Plays with sound in Telegram WebView / mobile browsers and
        // does NOT wait for the whole file (2026-12-11 fix).
        media = videoPlayerHtml(d, 1);
      } else if (d.items && d.items.length && d.items[0].file_id) {
        // Single photo / document: real asset, icon fallback.
        media = mediaImg(d, 1, ki.icon, (d.items[0] && d.items[0].media_type) || d.kind);
      } else if (d.kind === 'document') {
        var it0 = (d.items && d.items[0]) || {};
        media = '<div class="docfile">' + ki.icon +
          '<div class="docinfo"><div class="docname">' + esc(it0.file_name || 'Документ') + '</div>' +
          (it0.file_size ? '<div class="docsize">' + esc(fmtBytes(it0.file_size)) + '</div>' : '') + '</div></div>';
      } else {
        media = '<div class="ph" style="height:120px">' + ki.icon + '</div>';
      }
      // 3.15.4: серверный safe-HTML (**жирный**, ссылки, …) вместо литерального
      // маркдауна; при отсутствии поля — прежний esc(text). 3.15.7: обе ветки
      // под защитой — кеш-отрисовка может встретить запись без rendered_caption
      // (браузерный прогон поймал TypeError здесь).
      var cap = _previewCaptionHtml(d);
      // 3.19.0 (owner: «не вижу сгенерированных описаний»): the locally
      // generated ASR description is VISIBLE in the preview, first block.
      var descBlock = _previewDescBlock(d);
      var links = _previewLinksHtml(d);
      sheet.innerHTML =
        '<div class="theader"><h3>' + esc(ki.label) + ' · ' + esc(d.source && d.source.title || '') + '</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
        '<div class="pmedia">' + media + '</div>' +
        '<div class="pcaption">' + descBlock + cap + '</div>' +
        '<div class="prow"><span>' + esc(fmtDate(d.ts)) + '</span><span>№' + d.origin_msg_id + '</span>' + links + '</div>' +
        '<div class="proute" data-testid="post-route-plan"><span class="hint">Предполагаемое назначение: загрузка…</span></div>' +
        '<div class="pfwd" data-testid="post-forward-history"><span class="hint">История ручных отправок: загрузка…</span></div>' +
        '<div class="pactions">' +
        '  <button type="button" class="btn" data-act="edit">Описание</button>' +
        '  <button type="button" class="btn" data-act="send">Переслать</button>' +
        (d.kind === 'video'
          ? '  <input type="number" id="frameWinInput" min="0" step="5" placeholder="окно, сек" style="width:88px;font-size:12px" title="3.23.0: суммарное окно вокруг ТЕКУЩЕГО кадра — назад и вперёд (напр. 30 = ±15 сек). Пусто — как раньше.">'
            + '  <input type="number" id="frameCountInput" min="1" step="1" max="8" placeholder="1 кадр" style="width:66px;font-size:12px" title="Сколько кадров создать сразу — интервалы ОДИНАКОВЫЕ внутри окна (укажите окно в секундах), максимум 8.">'
            + '  <button type="button" class="btn plain" data-act="frame">Новый кадр</button>'
            + '  <button type="button" class="btn plain" data-act="gallery" title="Все сгенерированные кадры поста: нажмите на кадр, чтобы сделать его основным, ✕ удаляет вариант">🖼 Кадры</button>'
            + '  <button type="button" class="btn plain" data-act="asr" title="' + (d.description ? 'Показать сохранённое описание видео' : 'Нейросеть расшифрует речь в видео и добавит текст первым блоком в описание поста. Работает локально, без интернета') + '">' + (d.description ? '🎙 Описание ✓' : '🎙 Создать описание') + '</button>' : '') +
        '  <button type="button" class="btn plain" data-act="back">К источнику</button>' +
        '</div>';
      sheet.setAttribute('data-painted', String(d.id));
      byId('previewModal').classList.add('open');
      hydrateMedia(sheet);
      mountVideoPlayers(sheet);
      // FR-06 (product-completion): «Предполагаемое назначение» — the PLANNED
      // route from the REAL backend routing engine (route_topics/rules.evaluate
      // — the same logic the auto-send uses), kept strictly separate from the
      // actual delivery history below it. Only on the refine paint — the
      // instant cached paint must not fire extra round-trips (that is the
      // latency we are removing).
      if (refine) loadRoutePlan(sheet, d.id, d.published, d.route_plan);
      // 3.13.0 T8.3: manual-forward delivery history (who/when, with an
      // honest note for unknown deliveries) — same ledger the forward dialog
      // pre-checks, so the operator sees the full picture in the preview.
      // 3.15.7: the detail response already carries the ledger when asked
      // with include=forwarded — no second round-trip; an older server
      // (absent key) still falls back to the standalone GET.
      if (refine) _paintForwarded(sheet, d);
      sheet.querySelector('[data-close]').onclick = closePreview;
      sheet.querySelector('[data-act="edit"]').onclick = function () { closePreview(); openEditor(d.id); };
      sheet.querySelector('[data-act="send"]').onclick = function () { closePreview(); state.selected = new Set([d.id]); openForward(); };
      var back = sheet.querySelector('[data-act="back"]'); if (back) back.onclick = function () { closePreview(); navigateToSource(d.source && d.source.channel_id); };
      var fr = sheet.querySelector('[data-act="frame"]'); if (fr) {
        fr.onclick = function () {
          // 3.23.0: window (total seconds around the CURRENT frame) +
          // optional batch count with equal spacing.
          var winEl = sheet.querySelector('#frameWinInput');
          var cntEl = sheet.querySelector('#frameCountInput');
          var w = winEl && winEl.value !== '' ? +winEl.value : null;
          var k = cntEl && cntEl.value !== '' ? Math.max(1, Math.min(8, +cntEl.value)) : 1;
          if (k > 1 && !(w && w > 0)) {
            toast('Для нескольких кадров укажите окно в секундах', 'error');
            return;
          }
          tgvRegenFrame(d.id, fr, null, { window_s: w, count: k });
        };
        _applyFrameState(sheet, d, refine);
      }
      var gal = sheet.querySelector('[data-act="gallery"]');
      if (gal) gal.onclick = function () { tgvFrames(d.id); };
      var asr = sheet.querySelector('[data-act="asr"]');
      if (asr) asr.onclick = function () { tgvDescribe(d.id); };
  }
  function _previewCaptionHtml(d) {
    var rc = d.rendered_caption || null;
    return (rc && rc.html) || (rc && esc(rc.text)) || esc(d.caption)
      || '<span style="color:var(--hint)">— (без текста) —</span>';
  }
  function _previewLinksHtml(d) {
    var links = '';
    // 3.15.7: the list row calls the source link «src_link», the detail «link»
    // — the instant paint (cached row) must show the same link.
    var lnk = d.link || d.src_link || null;
    if (lnk && lnk.url) links += '<a data-ext href="' + esc(lnk.url) + '" title="Открыть исходный пост в Telegram">Исходник ↗</a> ';
    if (lnk && !lnk.url) links += '<span>Оригинал: приватный — только в приложении</span>';
    // 3.15.3: переход к ОПУБЛИКОВАННОМУ сообщению (вердикт очереди +
    // delivered_msg_id). Без подтверждённого id ссылка честно не рисуется.
    if (d.published && d.dest_link && d.dest_link.url) {
      links += '<a data-ext href="' + esc(d.dest_link.url) + '" title="Открыть опубликованное сообщение">Опубликовано ↗</a> ';
    } else if (d.published) {
      links += '<span title="Доставлено (id сообщения не подтверждён)">Опубликовано ✓</span> ';
    }
    return links;
  }
  function _previewRowHtml(d) {
    return '<span>' + esc(fmtDate(d.ts)) + '</span><span>№' + d.origin_msg_id + '</span>' + _previewLinksHtml(d);
  }
  function _paintForwarded(sheet, d) {
    var _fwdP = (d.forwarded !== undefined)
      ? Promise.resolve(d.forwarded)
      : api('/api/posts/' + d.id + '/forwarded', 'GET');
    _fwdP.then(function (f) {
      var el = sheet.querySelector('.pfwd');
      if (!el) return;
      var items = (f && f.items) || [];
      if (!items.length) { el.innerHTML = ''; return; }
      var destTitle = function (x) {
        if (x.dest_topic) return 'Топик #' + x.dest_topic + ' (чат ' + x.dest_chat + ')';
        return 'Канал ' + x.dest_chat;
      };
      el.innerHTML = '<span class="hint">История ручных отправок:</span> ' +
        items.map(function (x) {
          var when = new Date(Number(x.ts) * 1000).toLocaleString();
          var state = x.delivered_msg_id
            ? 'msg ' + x.delivered_msg_id
            : '<span class="hint">(доставка не подтверждена — проверьте в Telegram)</span>';
          return '<div>· ' + esc(destTitle(x)) + ' — ' + esc(when) + ', ' + state + '</div>';
        }).join('');
    }).catch(function () {
      var el = sheet.querySelector('.pfwd');
      if (el) el.innerHTML = '';
    });
  }
  // 3.15.7: adopt an already-running frame generation instead of offering a
  // doomed retry that would 409. The detail response carries the in-memory
  // frame state — no extra /frame-status round-trip; only an older server
  // (absent key) is probed, and only on the refine paint.
  function _applyFrameState(sheet, d, refine) {
    var fr = sheet.querySelector('[data-act="frame"]');
    if (!fr || !refine || fr.dataset.frameAdopted === '1') return;
    if (d.frame_state !== undefined) {
      if (d.frame_state && d.frame_state.state === 'generating') {
        fr.dataset.frameAdopted = '1';
        fr.disabled = true; fr.textContent = 'Генерация…';
        tgvRegenFrameResume(d.id, fr);
      }
    } else {
      resumeFramePollIfGenerating(d.id, fr);
    }
  }
  function tgvRegenFrameResume(postId, fr) {
    function done(msg, isError) {
      toast(msg, isError ? 'error' : 'success');
      fr.disabled = false; fr.textContent = 'Новый кадр';
      invalidateThumb(postId, 1);
      rehydratePostThumbs(postId);
      openPreview(postId); refreshPostCatalogs();
    }
    function pollLeft(n, fails) {
      fails = fails || 0;
      api('/api/posts/' + postId + '/frame-status').then(function (st) {
        if (st.state === 'done') {
          var note = st.publish_note ? ' · ' + st.publish_note : '';
          done('Кадр обновлён' + note, !!st.publish_note);
        } else if (st.state === 'error') {
          done('Кадр: ' + (st.detail || 'ошибка'), true);
        } else if (st.state === 'generating') {
          if (n === 240) { fr.textContent = 'Скачивание видео…'; }
          if (n <= 0) {
            done('Кадр ещё генерируется — откройте пост чуть позже', true);
          } else {
            setTimeout(function () { pollLeft(n - 1, 0); }, 1500);
          }
        } else {
          // 3.15.7: the task vanished (restart) — never poll forever, never
          // claim a success that did not happen.
          done('Генерация прервана (сервер перезапускался) — запустите «Новый кадр» ещё раз', true);
        }
      }).catch(function () {
        // 3.15.8 (owner: «постоянно какая-то ошибка» при живой генерации):
        // one flaky route hiccup (25s api timeout during a Worker/Funnel
        // brown-out) used to toast an error instantly while the server kept
        // generating. A status-poll failure is TRANSIENT: retry a bounded
        // number of times before ever telling the owner it failed.
        fails += 1;
        if (fails <= 5 && n > 0) {
          setTimeout(function () { pollLeft(n - 1, fails); }, 3000);
        } else {
          done('Кадр: ошибка связи со статусом', true);
        }
      });
    }
    pollLeft(400, 0);
  }

  // 3.15.5 owner batch: regeneration is a LONG operation (download + ffmpeg).
  // The endpoint returns 202 {started:true} at once; we poll /frame-status so
  // the owner never sees a scary timeout error while the server works. When
  // the post is already published, the server re-publishes the album with the
  // new frame and reports the honest outcome in publish_note.
  // 3.18.0 (owner: «возможность просмотра/выбора всех уже сгенерированных
  // кадров и удаления»): the POOL of frames extracted at intake IS the
  // gallery. Select switches the post's current frame; delete removes the
  // slot (the current one is protected server-side).
  // 3.20.0 (owner: «кадры не отображаются, доработай»): two real fixes.
  // 1) The thumbnails used a bare <img> pointing straight at /api/frames/…
  //    — that route requires the X-Init-Data header, so EVERY picture was a
  //    broken image.
  //    Frames now load through the authenticated blob fetch (same as the
  //    post thumbs). 2) The list became a visual 2-column grid: tap a cell
  //    to select that frame, ✕ deletes a non-current slot, the current one
  //    is clearly marked.
  function _frameThumb(name, cb) {
    // 3.22.5 (owner screenshots, 29.12: v3.22.4 running, server verified to
    // return a valid image/jpeg with 200 — yet the <img> showed a broken
    // icon): blob: object URLs do NOT render in the owner's Telegram
    // WebView. A data: URL decodes in every context and has no policy
    // surface; thumbs are small (20-60 KB), so base64 is cheap.
    _abortableFetch('/api/frames/' + encodeURIComponent(name), _LOAD_TIMEOUT_MS)
      .then(function (r) { if (!r.ok) throw new Error('http ' + r.status); return r.blob(); })
      .then(function (b) {
        var fr = new FileReader();
        fr.onload = function () { cb(fr.result); };
        fr.onerror = function () { cb(null); };
        fr.readAsDataURL(b);
      })
      .catch(function () { cb(null); });
  }
  function tgvFrames(postId) {
    api('/api/posts/' + postId + '/frames').then(function (d) {
      var old = document.getElementById('tgvFramesSheet');
      if (old) old.remove();
      var frames = (d && d.frames) || [];
      var _furl = {};   // name -> blob URL, cached for the whole session
      function frameUrl(name, cb) {
        if (_furl[name]) { cb(_furl[name]); return; }
        _frameThumb(name, function (url) {
          if (url) _furl[name] = url;
          cb(url);
        });
      }
      function afterChange(msg) {
        invalidateThumb(postId, 1);
        rehydratePostThumbs(postId);
        refreshCatalog();
        toast(msg, 'success');
      }
      function viewer(idx) {
        var f = frames[idx];
        if (!f) return;
        var oldV = document.getElementById('tgvFrameViewer');
        if (oldV) oldV.remove();
        var lbl = f.at_seconds != null ? (Math.round(f.at_seconds) + ' с от начала') : 'момент ' + (idx + 1);
        var v = el(
          '<div id="tgvFrameViewer" style="position:fixed;inset:0;z-index:260;background:rgba(0,0,0,.82);' +
          'display:flex;align-items:center;justify-content:center;padding:14px">' +
          '  <div style="background:var(--sec,#1c1c1e);border-radius:16px;max-width:420px;width:100%;padding:12px">' +
          '    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">' +
          '      <b style="font-size:14px">🖼 Кадр · ' + lbl + (f.current ? ' · <span style="color:#34c759">текущий</span>' : '') + '</b>' +
          '      <button type="button" class="ghost" data-vclose style="min-height:32px;padding:4px 10px">✕</button>' +
          '    </div>' +
          '    <div data-vph style="width:100%;aspect-ratio:16/9;display:flex;align-items:center;justify-content:center;background:#101010;border-radius:10px;color:#888;font-size:12px">⏳ Загрузка…</div>' +
          '    <img data-vimg alt="Кадр поста" hidden style="width:100%;border-radius:10px;display:block">' +
          '    <div style="display:flex;gap:8px;margin-top:10px">' +
          (f.current ? '' :
            '      <button type="button" class="btn" data-vsel style="flex:1">Сделать текущим</button>' +
            '      <button type="button" class="btn" data-vdel style="flex:1;color:#ff6b6b">Удалить</button>') +
          '    </div>' +
          '  </div>' +
          '</div>');
        document.body.appendChild(v);
        frameUrl(f.name, function (url) {
          var ph = v.querySelector('[data-vph]');
          var im = v.querySelector('[data-vimg]');
          if (url) {
            im.onerror = function () {
              im.hidden = true;
              if (ph) { ph.remove(); }
              var ph2 = el('<div data-vph style="width:100%;aspect-ratio:16/9;display:flex;align-items:center;justify-content:center;background:#101010;border-radius:10px;color:#888;font-size:12px">🖼 Превью недоступно</div>');
              var holder = im.parentElement;
              if (holder) holder.insertBefore(ph2, im);
            };
            im.src = url; im.hidden = false; if (ph) ph.remove();
          }
          else if (ph) { ph.textContent = '🖼 Превью недоступно'; }
        });
        v.addEventListener('click', function (e) {
          if (e.target.closest('[data-vclose]') || e.target === v) { v.remove(); return; }
          if (e.target.closest('[data-vsel]')) {
            api('/api/posts/' + postId + '/frames/select', 'POST', { name: f.name })
              .then(function () { v.remove(); afterChange('Этот кадр теперь основной'); tgvFrames(postId); })
              .catch(function (err) { toast(err.message, 'error'); });
            return;
          }
          if (e.target.closest('[data-vdel]')) {
            if (!confirm('Удалить этот вариант кадра?')) return;
            api('/api/posts/' + postId + '/frames/' + encodeURIComponent(f.name), 'DELETE')
              .then(function () { v.remove(); afterChange('Кадр удалён'); tgvFrames(postId); })
              .catch(function (err) { toast(err.message, 'error'); });
          }
        });
      }
      var cells = frames.map(function (f, i) {
        var name = esc(f.name);
        var lbl = f.at_seconds != null ? (Math.round(f.at_seconds) + ' с') : 'момент ' + (i + 1);
        return '<div data-fk="' + i + '" style="position:relative;border:2px solid ' +
          (f.current ? '#34c759' : 'rgba(127,127,127,.25)') + ';border-radius:12px;' +
          'overflow:hidden;cursor:pointer;background:#101010">' +
          '<div data-fph="' + i + '" style="width:100%;aspect-ratio:16/9;display:flex;' +
            'align-items:center;justify-content:center;color:#888;font-size:12px">⏳</div>' +
          '<img data-fimg="' + name + '" data-fki="' + i + '" alt="Кадр ' + lbl + '" hidden ' +
            'style="width:100%;aspect-ratio:16/9;object-fit:cover;display:block">' +
          '<div style="position:absolute;left:0;right:0;bottom:0;padding:4px 8px;font-size:11px;' +
            'background:rgba(0,0,0,.55);color:#fff;pointer-events:none">' +
            (f.current ? '✓ текущий · ' : '') + lbl + '</div>' +
          '</div>';
      }).join('');
      var rows = cells
        ? '<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px">' + cells + '</div>' +
          '<div style="font-size:11px;opacity:.65;margin-top:8px">Нажмите на кадр — большое превью, выбор основным и удаление. Каждый «Новый кадр» ДОБАВЛЯЕТ вариант сюда — старые кадры не пропадают.</div>'
        : '<div style="padding:10px 8px;font-size:13px">Кадров пока нет. Нажмите «Новый кадр» ' +
          'в просмотре поста — грузится только нужный фрагмент видео, а каждый ' +
          'следующий кадр ДОБАВЛЯЕТ вариант в эту галерею (старые не пропадают). ' +
          'Поле «окно, сек» задаёт область вокруг текущего кадра, «N кадров» — ' +
          'сколько создать сразу на одинаковом расстоянии.</div>';
      var sheet = el(
        '<div id="tgvFramesSheet" class="tsheet" style="position:fixed;left:50%;bottom:84px;transform:translateX(-50%);z-index:230;width:calc(100% - 24px);max-width:380px;padding:12px;max-height:64vh;overflow:auto">' +
        '  <div style="font-weight:600">🖼 Кадры поста #' + postId + (frames.length ? ' · ' + frames.length + ' шт.' : '') + '</div>' +
        rows +
        '  <button type="button" class="btn" data-fclose style="width:100%;margin-top:10px">Закрыть</button>' +
        '</div>');
      document.body.appendChild(sheet);
      // authenticated thumbnails (a bare <img> has no X-Init-Data) with an
      // honest ⏳ → картинка / «нет превью» flow instead of a black square
      sheet.querySelectorAll('[data-fimg]').forEach(function (img) {
        img.addEventListener('error', function () {
          // render failed even though the fetch succeeded — restore the
          // retry placeholder instead of a broken-image icon
          img.hidden = true;
          var pe = sheet.querySelector('[data-fph="' + img.getAttribute('data-fki') + '"]');
          if (pe) pe.innerHTML = '🖼 не загрузилось · <b data-fretry="' +
            img.getAttribute('data-fimg') + '" style="text-decoration:underline;cursor:pointer">тап — повторить</b>';
        });
        frameUrl(img.getAttribute('data-fimg'), function (url) {
          if (url) {
            img.src = url; img.hidden = false;
            var ph = sheet.querySelector('[data-fph="' + img.getAttribute('data-fki') + '"]');
            if (ph) ph.remove();
          } else {
            // 3.22.4: a failed thumb is RETRYABLE, not a dead end — the
            // owner taps the cell and the fetch runs again.
            var p2 = sheet.querySelector('[data-fph="' + img.getAttribute('data-fki') + '"]');
            if (p2) p2.innerHTML = '🖼 не загрузилось · <b data-fretry="' + name +
              '" style="text-decoration:underline;cursor:pointer">тап — повторить</b>';
          }
        });
      });
      sheet.addEventListener('click', function (e) {
        var retry = e.target.closest('[data-fretry]');
        if (retry) {
          e.stopPropagation();
          var rn = retry.getAttribute('data-fretry');
          delete _furl[rn];   // drop the failed cache entry, refetch all
          tgvFrames(postId);
          return;
        }
        var cell = e.target.closest('[data-fk]');
        if (cell) { viewer(+cell.getAttribute('data-fk')); return; }
        if (e.target.closest('[data-fclose]') || e.target === sheet) sheet.remove();
      });
    }).catch(function (err) { toast(err.message || 'Не удалось загрузить кадры', 'error'); });
  }

  // 3.21.0 (owner: «сделай красивый интерфейс, удобным и многофункциональным»):
  // the transcription panel shows the HONEST stage live (загрузка → извлечение
  // звука → расшифровка) and turns into the result panel when done — no more
  // a long silent wait and cryptic toasts.
  var _DESC_STAGES = {
    prefix: '⚡ Берю только начало видео (несколько МБ вместо всего файла)…',
    downloading: '⬇ Загружаю видео с Telegram… (только при первом запуске — дальше кеш)',
    extracting: '🎞 Извлекаю звуковую дорожку…',
    transcribing: '🧠 Расшифровываю речь локальной нейросетью… (без интернета)'
  };
  function tgvDescribe(postId, mode) {
    api('/api/posts/' + postId + '/describe-status').then(function (st) {
      if (st && st.state === 'done') {
        _showDescriptionPanel(postId, st.description || '', st.mode || '');
        return;
      }
      if (st && st.state === 'running') {
        _liveDescribePanel(postId, st.stage || '', st.mode || '');
        return;
      }
      // 3.22.0 (owner: «не грузить всё видео, а только звук»): pick the
      // mode — fast transcribes the audio of the FIRST minutes from a
      // few-MB prefix (seconds), full downloads the whole file once.
      if (mode) { _startDescribe(postId, mode); return; }
      _descChoicePanel(postId);
    }).catch(function () { toast('Статус недоступен', 'error'); });
  }

  function _startDescribe(postId, mode) {
    api('/api/posts/' + postId + '/describe', 'POST', { mode: mode })
      .then(function () { _liveDescribePanel(postId, '', mode); })
      .catch(function (e) { toast(e.message || 'Не удалось запустить', 'error'); });
  }

  function _descChoicePanel(postId) {
    var sheet = _descPanelShell(postId);
    sheet.querySelector('[data-dbody]').innerHTML =
      '<div style="font-size:12px;opacity:.75;margin-bottom:8px">Как сделать описание? Расшифровка идёт локально, без интернета.</div>' +
      '<button type="button" class="btn" data-dmode="fast" style="width:100%;margin-bottom:6px;padding:10px">⚡ Быстро — по звуку из начала видео' +
      '<div style="font-size:11px;opacity:.7;font-weight:400">несколько МБ, без загрузки всего файла — обычно хватает</div></button>' +
      '<button type="button" class="btn plain" data-dmode="full" style="width:100%;padding:10px">🐌 Полное — всё видео' +
      '<div style="font-size:11px;opacity:.7;font-weight:400">скачает файл один раз, дальше — мгновенно из кеша</div></button>';
    sheet.querySelector('[data-dactions]').innerHTML =
      '<button type="button" class="btn" data-dclose style="flex:1">Закрыть</button>';
    sheet.addEventListener('click', function (e) {
      var b = e.target.closest('[data-dmode]');
      if (b) { sheet.remove(); _startDescribe(postId, b.getAttribute('data-dmode')); return; }
      if (e.target.closest('[data-dclose]') || e.target === sheet) sheet.remove();
    });
  }

  function _descPanelShell(postId) {
    var old = document.getElementById('tgvDescSheet');
    if (old) old.remove();
    var sheet = el(
      '<div id="tgvDescSheet" class="tsheet" style="position:fixed;left:50%;bottom:84px;transform:translateX(-50%);z-index:230;width:calc(100% - 24px);max-width:380px;padding:12px">' +
      '  <div style="font-weight:600;margin-bottom:6px">🎙 Описание поста #' + postId + '</div>' +
      '  <div data-dbody></div>' +
      '  <div style="display:flex;gap:8px;margin-top:10px" data-dactions></div>' +
      '</div>');
    document.body.appendChild(sheet);
    return sheet;
  }

  function _liveDescribePanel(postId, stage, mode) {
    var sheet = _descPanelShell(postId);
    sheet.querySelector('[data-dbody]').innerHTML =
      (mode === 'fast' ? '<div style="font-size:11px;margin-bottom:4px">⚡ быстрый режим</div>'
        : mode === 'full' ? '<div style="font-size:11px;margin-bottom:4px">🐌 полный режим</div>' : '') +
      '<div data-dstage style="font-size:13px;line-height:1.5;padding:8px 10px;' +
      'background:rgba(139,92,246,.10);border-left:3px solid #8b5cf6;border-radius:6px">' +
      (_DESC_STAGES[stage] || '⚙ Запуск…') + '</div>' +
      '<div style="font-size:11px;opacity:.65;margin-top:6px">Можно закрыть — результат сам появится в описании поста.</div>';
    sheet.querySelector('[data-dactions]').innerHTML =
      '<button type="button" class="btn" data-dclose style="flex:1">Закрыть</button>';
    sheet.addEventListener('click', function (e) {
      if (e.target.closest('[data-dclose]') || e.target === sheet) sheet.remove();
    });
    var tries = 0;
    (function tick() {
      if (tries++ > 150) return;   // ~10 minutes, then stay silent
      setTimeout(function () {
        if (!document.getElementById('tgvDescSheet')) return;  // closed
        api('/api/posts/' + postId + '/describe-status').then(function (st) {
          if (!st) { tick(); return; }
          if (st.state === 'done' || st.state === 'error') {
            _showDescriptionPanel(postId, (st.state === 'done' && st.description) || '',
                                  st.mode || mode || '');
            if (st.state === 'done') { refreshCatalog(); _repaintPreview(postId); }
            else toast(st.error || 'Не удалось расшифровать', 'error');
            return;
          }
          var stEl = sheet.querySelector('[data-dstage]');
          if (stEl) stEl.textContent = _DESC_STAGES[st.stage] || '⚙ Обрабатываю…';
          tick();
        }).catch(function () { tick(); });
      }, 4000);
    })();
  }

  function _repaintPreview(postId) {
    var pv = document.getElementById('previewModal');
    var psh = document.getElementById('previewSheet');
    if (pv && pv.classList.contains('open') && psh &&
        String(psh.getAttribute('data-painted') || '') === String(postId)) {
      try { openPreview(postId); } catch (e) { /* noop */ }
    }
  }

  function _showDescriptionPanel(postId, text, mode) {
    var sheet = _descPanelShell(postId);
    var badge = mode === 'fast'
      ? '<div style="font-size:11px;margin-bottom:4px">⚡ получено быстро — звук из начала видео. Нужно полное? кнопка ниже.</div>'
      : mode === 'full' ? '<div style="font-size:11px;margin-bottom:4px">🐌 полная расшифровка всего видео</div>' : '';
    var body = text
      ? badge +
        '<div style="white-space:pre-wrap;font-size:13px;line-height:1.45;padding:8px 10px;' +
        'background:rgba(139,92,246,.10);border-left:3px solid #8b5cf6;border-radius:6px;max-height:32vh;overflow:auto">' +
        esc(text) + '</div>' +
        '<div style="font-size:11px;opacity:.7;margin-top:6px">Этот текст добавляется первым блоком в описание поста при пересылке.</div>'
      : badge +
        '<div style="font-size:13px;padding:6px 2px">В этом видео речь не распознана — ' +
        'возможно, голосовой дорожки нет или она шумная. Можно попробовать ' +
        'полный режим — он слышит речь со всех минут.</div>';
    sheet.querySelector('[data-dbody]').innerHTML = body;
    sheet.querySelector('[data-dactions]').innerHTML =
      '<button type="button" class="btn" data-dclose style="flex:1">Закрыть</button>' +
      (mode === 'fast'
        ? '<button type="button" class="btn plain" data-dfull style="flex:1">🐌 Полное</button>'
        : '<button type="button" class="btn plain" data-dredo style="flex:1">Повторить</button>');
    sheet.addEventListener('click', function (e) {
      if (e.target.closest('[data-dfull]')) {
        sheet.remove(); _startDescribe(postId, 'full'); return;
      }
      if (e.target.closest('[data-dredo]')) {
        sheet.remove(); _startDescribe(postId, 'full'); return;
      }
      if (e.target.closest('[data-dclose]') || e.target === sheet) sheet.remove();
    });
  }

  function tgvRegenFrame(postId, fr, atSeconds, opts) {
    var menu = !!(opts && opts.menu);
    fr.disabled = true; fr.textContent = 'Генерация…';
    function done(msg, isError) {
      toast(msg, isError ? 'error' : 'success');
      fr.disabled = false; fr.textContent = 'Новый кадр';
      invalidateThumb(postId, 1);
      rehydratePostThumbs(postId);
      if (menu) refreshCatalog();
      else { openPreview(postId); refreshPostCatalogs(); }
    }
    // 3.15.7 (owner: «постоянно какая-то ошибка»): big videos download
    // through MTProxy for MINUTES — the old 3-minute give-up turned a slow
    //-but-working generation into a scary error, and the retry then hit the
    // server-side 409 «уже генерируется». Now: poll up to ~10 minutes with
    // an honest progress message, and a 409 RESUMES the poll instead of
    // reporting failure.
    function pollLeft(n, fails) {
      fails = fails || 0;
      api('/api/posts/' + postId + '/frame-status').then(function (st) {
        if (st.state === 'done') {
          var note = st.publish_note ? ' · ' + st.publish_note : '';
          done('Кадр обновлён' + note, !!st.publish_note);
        } else if (st.state === 'error') {
          done('Кадр: ' + (st.detail || 'ошибка'), true);
        } else if (st.state === 'generating') {
          if (n === 240) { fr.textContent = 'Скачивание видео…'; }
          if (n <= 0) {
            done('Кадр ещё генерируется — откройте пост чуть позже', true);
          } else {
            setTimeout(function () { pollLeft(n - 1, 0); }, 1500);
          }
        } else {
          // 3.15.7: the server no longer knows this task (e.g. the service
          // restarted while generating). Never claim the frame was updated —
          // the refreshed card shows the real state; offer the retry instead.
          done('Генерация прервана (сервер перезапускался) — запустите «Новый кадр» ещё раз', true);
        }
      }).catch(function () {
        // 3.15.8: a transient route failure must NOT abort the wait while
        // the server is still generating — bounded retries first (see
        // tgvRegenFrameResume for the rationale).
        fails += 1;
        if (fails <= 5 && n > 0) {
          setTimeout(function () { pollLeft(n - 1, fails); }, 3000);
        } else {
          done('Кадр: ошибка связи со статусом', true);
        }
      });
    }
    // 3.15.6: optional exact second; 3.23.0: window_s = total seconds
    // around the current frame, count>1 = batch at equal spacing.
    var body = {};
    if (opts && opts.window_s != null) body.window_s = opts.window_s;
    if (opts && opts.count != null && opts.count > 1) body.count = opts.count;
    if (atSeconds != null && !isNaN(atSeconds)) body.at_seconds = atSeconds;
    api('/api/posts/' + postId + '/regenerate-frame', 'POST', body)
      .then(function () { pollLeft(400, 0); })  // up to ~10 minutes
      .catch(function (e) {
        // 409 = already generating (an earlier attempt is still running):
        // resume polling instead of reporting an error the owner cannot act on.
        api('/api/posts/' + postId + '/frame-status').then(function (st) {
          if (st && st.state === 'generating') pollLeft(400);
          else if (st && st.state === 'done') {
            var note = st.publish_note ? ' · ' + st.publish_note : '';
            done('Кадр обновлён' + note, !!st.publish_note);
          } else done(e.message, true);
        }).catch(function () { done(e.message, true); });
      });
  }
  // 3.15.7: when the preview opens while a generation is already running
  // (previous attempt, another tab…), adopt its state so the button does
  // not offer a doomed retry.
  function resumeFramePollIfGenerating(postId, fr) {
    api('/api/posts/' + postId + '/frame-status').then(function (st) {
      if (st && st.state === 'generating' && fr && fr.isConnected) {
        fr.disabled = true; fr.textContent = 'Генерация…';
        tgvRegenFrameResume(postId, fr);
      }
    }).catch(function () { /* silent: the button simply stays usable */ });
  }

  function kindIcon(k) { return KIND_ICON[k] || '▪️'; }

  // FR-06 (product-completion): planned-destination block inside the post
  // preview. Uses ONLY the server's routing verdict (POST
  // /api/topics/route-preview — route_topics + rules.evaluate, the same
  // engine as the send path); the client never re-derives a route.
  function loadRoutePlan(sheet, postId, published, prefetched) {
    var el = sheet.querySelector('.proute');
    if (!el) return;
    // 3.15.4 owner batch: a DELIVERED post must never lead with a hypothetical
    // «не подходит под фильтры» plan (owner: «висит галочка что опубликовано,
    // но написано что не подходит под фильтр»). The FACT of delivery goes
    // first; the plan becomes a collapsed supplementary details block.
    var deliveredLine = published
      ? '<div style="font-size:13px" data-testid="route-delivered">✓ Уже опубликовано — фактическая доставка подтверждена</div>'
      : '';
    function applyRoute(r) {
      if (!sheet.querySelector('.proute')) return;
      var html = '<b style="font-size:13px">Предполагаемое назначение</b>';
      // FR-06 (data-integrity pass): honest reporting — an album element
      // refused by the file filters, or metadata that never arrived, must
      // never render as a confident ✓.
      if (r.album_violation) {
        var av = r.album_violation;
        html += '<div style="font-size:13px;color:var(--warn,#e0a030)" '
          + 'data-testid="route-album-violation">⚠ Альбом отклонён: элемент №'
          + esc(String(av.pos)) + (av.msg_id != null ? ' (сообщение '
            + esc(String(av.msg_id)) + ')' : '') + ': '
          + esc(av.reason || 'фильтр не пройден') + '</div>';
      }
      if (r.routing_mode === 'topics') {
        // FR-06 (correctness pass): THREE honest states, never collapsed.
        // COMPATIBLE = зелёная галочка; UNKNOWN = «Совместимость не
        // подтверждена» (потенциальное назначение, без галочки); INCOMPATIBLE
        // = ✕ с конкретной причиной. Отсутствие данных НЕ доказывает
        // несовместимость — и НЕ подтверждает её.
        var route_all = r.route || [];
        // Use the BACKEND's computed state (single source of truth) — the
        // client must never re-derive compatibility (final blocker closure:
        // a record can be BOTH proven-incompatible AND have unknown fields;
        // re-deriving from reason+fields masks the proven violation).
        function _bucket(x) {
          if (x.state) return x.state;
          if (x.reason != null) return 'incompatible';
          if ((x.meta_unverified_fields || []).length) return 'unknown';
          return 'compatible';
        }
        var route = route_all.filter(function (x) {
          return _bucket(x) === 'compatible'; });
        var unknown = route_all.filter(function (x) {
          return _bucket(x) === 'unknown'; });
        var rejected = route_all.filter(function (x) {
          return _bucket(x) === 'incompatible'; });
        if (!route.length && !unknown.length && !rejected.length) {
          html += '<div style="font-size:13px;color:var(--warn,#e0a030)" data-testid="route-undetermined">Маршрут не определён: включённых Topics нет.</div>';
        } else if (!route.length && !unknown.length) {
          html += '<div style="font-size:13px;color:var(--warn,#e0a030)" data-testid="route-incompatible">Не подходит под фильтры: ни один Topic не принимает этот пост.</div>';
        } else {
          html += route.map(function (x) {
            var tname = x.topic_name || (r.topic_names || {})[x.topic_id] || ('Топик #' + x.topic_id);
            var where = x.chat_id != null
              ? 'чат ' + x.chat_id + (x.topic_forum_id != null ? ' · топик ' + x.topic_forum_id : '')
              : 'целевой канал';
            return '<div style="font-size:13px" data-testid="route-compatible">✓ ' + esc(tname) + ' · ' + esc(where) + ' · совместимость подтверждена</div>';
          }).join('');
          html += unknown.map(function (x) {
            var tname = x.topic_name || (r.topic_names || {})[x.topic_id] || ('Топик #' + x.topic_id);
            var where = x.chat_id != null
              ? 'чат ' + x.chat_id + (x.topic_forum_id != null ? ' · топик ' + x.topic_forum_id : '')
              : 'целевой канал';
            return '<div style="font-size:13px;color:var(--warn,#e0a030)" data-testid="route-unknown">⚠ ' + esc(tname)
              + ' · ' + esc(where) + ' — совместимость не подтверждена (потенциально): нет данных (' + esc((x.meta_unverified_fields || []).join(', ')) + ')</div>';
          }).join('');
        }
        rejected.forEach(function (x) {
          var tname = x.topic_name || (r.topic_names || {})[x.topic_id] || ('Топик #' + x.topic_id);
          var extra = (x.meta_unverified_fields || []).length
            ? ' (кроме того, не проверено: '
              + esc((x.meta_unverified_fields || []).join(', ')) + ')' : '';
          html += '<div class="hint" style="font-size:12px" data-testid="route-incompatible">✕ ' + esc(tname) + ': ' + esc(x.reason) + extra + '</div>';
        });
      } else {
        var tgt = r.legacy || {};
        html += '<div style="font-size:13px">Режим legacy · целевой канал: ' +
          (tgt.target_chat != null ? esc(String(tgt.target_chat)) : 'не определён') + '</div>';
        if (tgt.allowed === true) {
          html += '<div style="font-size:13px" data-testid="route-compatible">✓ совместим с правилами (подтверждено)</div>';
        } else if (tgt.allowed === false) {
          html += '<div style="font-size:13px;color:var(--warn,#e0a030)" data-testid="route-incompatible">Не подходит под фильтры: ' + esc(tgt.reason || 'причина не указана') + '</div>';
        } else {
          html += '<div class="hint" style="font-size:12px;color:var(--warn,#e0a030)" data-testid="route-unknown">Совместимость не подтверждена (потенциально): ' + esc(tgt.reason || 'совместимость неизвестна') + '</div>';
        }
      }
      html += '<div class="hint" style="font-size:11px;margin-top:4px">Планируемый маршрут; фактические доставки — ниже. Найденный маршрут НЕ означает успешную доставку.</div>';
      if (published) {
        el.innerHTML = deliveredLine
          + '<details style="margin-top:4px"><summary class="hint" ' +
          'style="font-size:11px;cursor:pointer">Предполагаемый маршрут (справочно)</summary>'
          + html + '</details>';
      } else {
        el.innerHTML = html;
      }
    }
    function failRoute(e) {
      if (!sheet.querySelector('.proute')) return;
      el.innerHTML = '<b style="font-size:13px">Предполагаемое назначение</b>' +
        '<div class="hint" style="font-size:12px">Маршрут не определён: не удалось получить данные (' + esc(e.message) + ')</div>';
    }
    // 3.15.7 (owner: «просмотр поста грузится долго»): the preview detail may
    // ALREADY carry the route plan (?include=route) — use it without a second
    // Worker→Funnel round-trip. Only an ABSENT key (older server / plain
    // detail call) falls back to the standalone endpoint.
    if (prefetched !== undefined) {
      if (prefetched) applyRoute(prefetched);
      else failRoute({ message: 'сервер не вернул маршрут' });
      return;
    }
    api('/api/topics/route-preview', 'POST', { post_id: postId })
      .then(applyRoute).catch(failRoute);
  }
  function fmtBytes(n) { if (!n) return ''; if (n < 1024) return n + ' Б';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' КБ';
    if (n < 1073741824) return (n / 1048576).toFixed(1) + ' МБ';
    return (n / 1073741824).toFixed(2) + ' ГБ'; }
  function closePreview() {
    // Stop any streaming video when the preview closes (2026-12-11): audio
    // must never keep playing from a hidden sheet.
    try {
      byId('previewModal').querySelectorAll('video.vplayer').forEach(function (v) { v.pause(); });
    } catch (e) { /* noop */ }
    byId('previewModal').classList.remove('open');
    // 3.15.7: the next open must repaint from scratch (the refine pass only
    // patches a sheet this session painted for the same post).
    var sh = byId('previewSheet');
    if (sh) sh.removeAttribute('data-painted');
  }

  // -- editor ----------------------------------------------------------------
  function openEditor(postId) {
    api('/api/posts/' + postId).then(function (d) {
      var hasTpl = !!(d.caption_template && String(d.caption_template).trim());
      // 3.13.0 T1.1: "Оригинал" restores the CAPTURE-TIME original caption
      // (caption_original, preserved across edits) — not the last-saved text.
      var original = d.caption_original || d.caption || (d.rendered_caption && d.rendered_caption.text) || '';
      var caption = hasTpl ? d.caption_template : (d.caption || original);
      var sheet = byId('editorSheet');
      sheet.innerHTML =
        '<div class="theader"><h3>Описание</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
        '<textarea id="edText" aria-label="Текст описания">' + esc(caption) + '</textarea>' +
        '<div class="emode">' +
        '  <button type="button" class="btn" data-mode="replace">Заменить</button>' +
        '  <button type="button" class="btn" data-mode="prepend">В начало</button>' +
        '  <button type="button" class="btn" data-mode="append">В конец</button>' +
        '  <button type="button" class="btn" data-mode="remove">Удалить</button>' +
        '  <button type="button" class="btn" data-mode="original">Оригинал</button>' +
        '  <button type="button" class="btn" data-mode="tpl">Маска</button>' +
        '  <button type="button" class="btn" id="edRules" title="Вернуть авто-описание по правилам канала/источника">По правилам</button>' +
        '</div>' +
        '<p id="edTplHint" style="display:none;font-size:12px;color:var(--hint);margin:6px 0">' +
        'Переменные: {source_title} {source_username} {date} {time} {category} {original_caption} {source_link}. Рендерится тем же механизмом, что и отправка.</p>' +
        '<div class="wlimit" id="edLimit"></div>' +
        '<div class="previewbox"><span>Предпросмотр (будет отправлено):</span><div class="pv" id="edPreview"></div></div>' +
        '<p style="font-size:11px;color:var(--hint);margin:4px 0 0">Форматирование Telegram поддерживается: <b>жирный</b>, ' +
        '<i>курсив</i>, <u>подчёркнутый</u>, ~~зачёркнутый~~, `код`, <a data-ext href="https://t.me/">ссылка</a> — ' +
        'пишите **жирный**, *курсив*, [текст](https://ссылка). В опубликованном посте это отформатируется.</p>' +
        '<div class="pactions" style="margin-top:14px">' +
        '  <button type="button" class="btn" id="edSave">Сохранить</button>' +
        '  <button type="button" class="btn plain" id="edCancel">Отмена</button>' +
        '</div>';
      byId('editorModal').classList.add('open');
      var textarea = byId('edText'), mode = hasTpl ? 'tpl' : 'replace';
      // FR-05 (product-completion): the preview is SERVER-RENDERED — the same
      // function the send path uses (POST /api/posts/{id}/caption-preview).
      // The old client-side applyTemplate stayed only as an OFFLINE fallback;
      // the server answer always wins when it arrives. Debounced 300ms.
      var _srvPreview = { text: null, limit: null, seq: 0 };
      var _pvTimer = null;
      function draftBody() {
        var text = textarea.value;
        if (mode === 'tpl') return { caption: text, mode: 'replace', template: text };
        if (mode === 'original') return { caption: original, mode: 'keep', template: null };
        if (mode === 'prepend' || mode === 'append')
          return { caption: original, mode: mode, template: text };
        if (mode === 'remove') return { caption: original, mode: 'remove', template: null };
        return { caption: text, mode: 'replace', template: null };
      }
      function paintLimit(len, limit) {
        var over = limit != null ? len > limit : false;
        byId('edLimit').textContent = len + ' / ' + (limit || 4096) + ' символов';
        byId('edLimit').classList.toggle('over', over);
        return over;
      }
      function compute() {
        // instant client paint (advisory), server paint replaces it on arrival
        var rendered = applyTemplate(textarea.value, d);
        var pvNow = byId('edPreview');
        if (pvNow) pvNow.textContent = _srvPreview.text != null ? _srvPreview.text : (rendered || '—');
        var len = Array.from(rendered).length;
        var over = paintLimit(len, _srvPreview.limit);
        if (_srvPreview.text != null) {
          len = Array.from(_srvPreview.text).length;
          over = paintLimit(len, _srvPreview.limit);
        }
        if (_pvTimer) clearTimeout(_pvTimer);
        var seq = ++_srvPreview.seq;
        var body = draftBody();
        _pvTimer = setTimeout(function () {
          api('/api/posts/' + d.id + '/caption-preview', 'POST', body)
            .then(function (r) {
              if (seq !== _srvPreview.seq) return; // a newer draft exists
              var rr = r.rendered || {};
              _srvPreview.text = rr.text != null ? rr.text : null;
              _srvPreview.limit = rr.limit || null;
              // 3.15.4: серверный safe-HTML — предпросмотр показывает
              // реальное форматирование, а не литеральный маркдаун.
              var pv = byId('edPreview');
              if (rr.html != null && pv) pv.innerHTML = rr.html;
              else if (pv) pv.textContent = _srvPreview.text || '—';
              paintLimit(Array.from(_srvPreview.text || '').length, _srvPreview.limit);
            })
            .catch(function () { /* offline / older server: client fallback stands */ });
        }, 300);
        return { rendered: rendered, over: over, length: len };
      }
      textarea.addEventListener('input', compute);
      function setMode(m) { mode = m;
        if (m === 'original') textarea.value = original;
        if (m === 'prepend') textarea.value = '';
        if (m === 'append') textarea.value = '';
        var hint = byId('edTplHint');
        if (hint) hint.style.display = (m === 'tpl' || m === 'prepend' || m === 'append') ? 'block' : 'none';
        compute();
        sheet.querySelectorAll('[data-mode]').forEach(function (b) { b.classList.toggle('plain', b.getAttribute('data-mode') !== mode); }); }
      sheet.querySelectorAll('[data-mode]').forEach(function (b) { b.onclick = function () { setMode(b.getAttribute('data-mode')); }; });
      byId('edSave').onclick = function () {
        var r = compute();
        var limit = _srvPreview.limit || 4096;
        var checkLen = _srvPreview.text != null
          ? Array.from(_srvPreview.text).length : r.length;
        if (checkLen > limit) {
          toast('Текст длиннее ' + limit + ' — Telegram не примет такую подпись', 'error');
          return;
        }
        // FR-05 (product-completion): the body matches the server preview EXACTLY
        // (same mode/template mapping the caption-preview endpoint rendered).
        api('/api/posts/' + d.id + '/caption', 'PUT', draftBody())
          .then(function (r) {
            // 3.15.5 owner batch: an edited caption is propagated to the
            // ALREADY published message; report the honest outcome.
            closeEditor(); refreshCatalog();
            if (r && r.published_updated) toast('Сохранено и обновлено в опубликованном посте');
            else if (r && r.publish_note) toast(r.publish_note, 'error');
            else toast('Сохранено');
          })
          .catch(function (e) { toast(e.message, 'error'); });
      };
      byId('edCancel').onclick = closeEditor;
      // 3.13.0 T1.1: return the post to the rules (caption_explicit=0) —
      // auto-send re-renders the caption from the source/category rules.
      byId('edRules').onclick = function () {
        api('/api/posts/' + d.id + '/caption', 'PUT',
            { caption: original, mode: 'keep', template: null, reset_to_rules: true })
          .then(function (r) {
            closeEditor(); refreshCatalog();
            if (r && r.published_updated) toast('Описание снова по правилам — публикация обновлена');
            else if (r && r.publish_note) toast(r.publish_note, 'error');
            else toast('Описание снова по правилам');
          })
          .catch(function (e) { toast(e.message, 'error'); });
      };
      sheet.querySelector('[data-close]').onclick = closeEditor;
      setMode('replace');
    }).catch(function (e) { toast('Ошибка: ' + e.message, 'error'); });
  }
  // Template variable substitution IDENTICAL to the server renderer
  // (rules.render_template: {var} placeholders, unknown vars -> ''). The
  // live preview is advisory; what gets sent is rendered by the SAME server
  // function (post_render.render_post_caption), so preview == send (FR-05.4).
  // 3.13.0 T1.5: the old client used a private {{TITLE}} lexicon that the
  // server never understood — a "mask" was saved as a literal string with
  // {{TITLE}} intact and delivered that way. Now the mask uses the server's
  // variables: {source_title} {source_username} {date} {time} {category}
  // {original_caption} {source_link}.
  function applyTemplate(text, d) {
    var s = text || '';
    var ts = (d && d.ts) ? new Date(d.ts * 1000) : null;
    var pad = function (n) { return (n < 10 ? '0' : '') + n; };
    var date = (ts && !isNaN(ts.getTime())) ?
      ts.getDate() + '.' + pad(ts.getMonth() + 1) + '.' + ts.getFullYear() : '';
    var time = (ts && !isNaN(ts.getTime())) ?
      pad(ts.getHours()) + ':' + pad(ts.getMinutes()) : '';
    var src = (d && d.source) || {};
    var map = {
      source_title: src.title || '',
      source_username: src.username || '',
      date: date,
      time: time,
      category: (d && d.category_name) || '',
      original_caption: (d && d.caption) || '',
      source_link: src.username ? ('https://t.me/' + src.username) : ''
    };
    return s.replace(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g, function (m, k) {
      return (k in map && map[k] != null) ? map[k] : '';
    });
  }
  function closeEditor() { byId('editorModal').classList.remove('open'); }

  // -- forward (send selected to a channel or a Topic) -----------------------
  function openForward() {
    var body = byId('forwardBody');
    body.innerHTML = '<p style="font-size:13px;color:var(--hint)">' + state.selected.size + ' пост(ов) выбрано. Выберите назначение (канал или Topic):</p>' +
      '<div id="fwdSelPreview" data-testid="fwd-selected-preview"><div class="hint">Загрузка выбранных постов…</div></div>' +
      '<select id="fwdDest" aria-label="Назначение"></select>' +
      '<div class="emode" style="margin-top:12px">' +
      '  <label style="font-size:13px;display:flex;align-items:flex-start;gap:8px;min-height:44px"><input type="checkbox" id="fwdUseCaption" style="margin-top:3px" checked> <span><b>Переслать с описанием поста.</b> Используется описание из редактора (рассчитывается тем же механизмом, что предпросмотр).</span></label>' +
      '</div>' +
      '<p style="font-size:12px;color:var(--hint);margin-top:8px">Если снять галочку — честная пересылка оригинала (сохраняется авторство и исходный текст).</p>' +
      '<div id="fwdDupWarn" style="display:none;margin-top:12px"></div>' +
      '<div class="pactions" style="margin-top:14px"><button type="button" class="btn" id="fwdGo">Переслать</button><button type="button" class="btn plain" id="fwdCancel">Отмена</button></div>';
    byId('forwardModal').classList.add('open');
    // populate destinations: channels from sources + enabled Topics (3.10.1).
    var dest = byId('fwdDest');
    ((window.tgvState && window.tgvState.sources) || []).forEach(function (s) {
      if (s.kind === 'channel') { var o = document.createElement('option'); o.value = 'ch:' + s.id; o.textContent = s.title + ' (ID ' + s.id + ')'; dest.appendChild(o); }
    });
    api('/api/topics', 'GET').then(function (tj) {
      var topics = (tj && tj.topics) ? tj.topics : (Array.isArray(tj) ? tj : []);
      var grp = topics.filter(function (t) { return t.enabled; });
      if (!grp.length) return;
      var og = document.createElement('optgroup'); og.label = 'Topics';
      grp.forEach(function (t) {
        var o = document.createElement('option');
        o.value = 'tp:' + t.id;
        var place = (t.topic_id != null) ? 'топик ' + t.topic_id : (t.chat_id != null ? 'чат ' + t.chat_id : 'цель по умолчанию');
        o.textContent = 'Топик: ' + t.name + ' (' + place + ')';
        og.appendChild(o);
      });
      dest.appendChild(og);
      // 3.13.0 T8.2 (FR-08/FR-09): compatibility check with the SAME
      // evaluate() the send path uses — every selected post is routed
      // server-side; a Topic that would reject any of the selected posts is
      // disabled in the dropdown with the honest reason.
      var ids = Array.from(state.selected);
      Promise.all(ids.map(function (pid) {
        return api('/api/topics/route-preview', 'POST', { post_id: pid })
          .catch(function () { return null; });
      })).then(function (results) {
        var rejected = {}; // topic_id -> "reason (post #id)"
        results.forEach(function (r) {
          if (!r || !Array.isArray(r.route)) return;
          r.route.forEach(function (x) {
            if (x.reason && !rejected[x.topic_id]) {
              rejected[x.topic_id] = x.reason + ' (пост #' + r.post_id + ')';
            }
          });
        });
        Object.keys(rejected).forEach(function (tid) {
          var opt = dest.querySelector('option[value="tp:' + tid + '"]');
          if (opt) {
            opt.disabled = true;
            opt.textContent += ' — ' + rejected[tid];
          }
        });
      });
    }).catch(function () { /* Topics tab optional; channels stay */ });
    byId('fwdCancel').onclick = closeForward;
    // FR-09 (product-completion): the preview must cover EVERY selected post —
    // no hidden cap, no swallowed load errors. Batched loading with a
    // generation guard (a selection change can never render a stale result),
    // visible per-post errors with retry/remove, and the send is blocked until
    // every post's content is confirmed. The send loop uses the PREVIEWED ids
    // (a snapshot), never a set that drifted from what the operator saw.
    var fwdEntries = [];
    state.fwdGen = (state.fwdGen || 0) + 1;
    var fwdGen = state.fwdGen;

    function fwdPending() {
      return fwdEntries.filter(function (e) { return e.status !== 'ok'; }).length;
    }
    function fwdRenderPreview() {
      var box = byId('fwdSelPreview');
      if (!box || state.fwdGen !== fwdGen) return;
      var okN = fwdEntries.length - fwdPending();
      var head = '<b style="font-size:13px">Будут отправлены:</b> ' +
        okN + ' из ' + fwdEntries.length + ' загружено';
      var rows = fwdEntries.map(function (e) {
        if (e.status === 'loading') {
          return '<div class="statrow" style="font-size:13px;padding:6px 0;border-bottom:1px solid var(--line)">' +
            '<b>#' + e.id + '</b> · <span class="hint">загрузка…</span></div>';
        }
        if (e.status === 'error') {
          return '<div class="statrow" style="font-size:13px;padding:6px 0;border-bottom:1px solid var(--line)" data-fwd-entry="' + e.id + '">' +
            '<b>#' + e.id + '</b> · <span style="color:var(--err,#e05555)">не загружено: ' + esc(e.err || 'ошибка') + '</span>' +
            '<div class="pactions" style="margin-top:4px">' +
            '<button type="button" class="ghost" data-fwd-retry="' + e.id + '">Повторить</button> ' +
            '<button type="button" class="ghost" data-fwd-drop="' + e.id + '">Убрать из выборки</button></div></div>';
        }
        var p = e.post || {};
        var cap = (p.rendered_caption && p.rendered_caption.text) || p.caption || '';
        cap = String(cap);
        var capShort = Array.from(cap).slice(0, 90).join('');
        var src = (p.source && p.source.title) ? p.source.title : ('ID ' + (p.source_id || '?'));
        var itemsCount = Array.isArray(p.items) ? p.items.length : 0;
        var date = p.ts ? fmtDate(p.ts) : '';
        var kind = p.kind || '?';
        // FR-09 (data-integrity pass): REAL VISUAL cards — the operator sees
        // the actual media the forward will deliver: photo/video thumbnails
        // (compact endpoint, LRU blob cache with revocation), EVERY album
        // item in order, and honest document details (name / ext / MIME /
        // size) from the stored metadata. No decorative icon standing in
        // for real media.
        var visItems = (p.items && p.items.length) ? p.items : [{ pos: 1, media_type: kind }];
        var metaItems = (p.meta && Array.isArray(p.meta.items)) ? p.meta.items : [];
        var vis = visItems.map(function (it, idx) {
          var pos = it.pos || (idx + 1);
          var mtype = it.media_type || kind;
          var ki = kindInfo(mtype);
          var mi = metaItems[idx] || {};
          var doc = '';
          if (String(mtype).indexOf('document') === 0) {
            var fn = it.file_name || mi.file_name || '';
            var ext = (fn.indexOf('.') >= 0) ? fn.split('.').pop().toLowerCase() : '';
            var sz = (it.file_size != null) ? it.file_size : mi.size;
            doc = '<div class="hint" style="font-size:11px;word-break:break-all">' +
              esc(fn || '(имя файла неизвестно)') +
              (ext ? ' · .' + esc(ext) : '') +
              (mi.mime ? ' · ' + esc(mi.mime) : '') +
              (sz != null ? ' · ' + esc(fmtBytes(sz) || String(sz)) : '') + '</div>';
          }
          var lab = visItems.length > 1
            ? '<div class="hint" style="font-size:11px">эл. ' + esc(String(pos)) +
              (it.origin_msg_id != null ? ' · msg ' + esc(String(it.origin_msg_id)) : '') + '</div>'
            : '';
          return '<div style="flex:0 0 auto;width:104px">' +
            mediaImg(p, pos, ki.icon, mtype, true) + lab + doc + '</div>';
        }).join('');
        var linkLine = (p.link && p.link.url)
          ? '<a data-ext href="' + esc(p.link.url) + '" style="font-size:12px">Открыть в Telegram</a>'
          : '';
        return '<div class="statrow" style="font-size:13px;padding:6px 0;border-bottom:1px solid var(--line)" data-fwd-entry="' + e.id + '" data-fwd-post="' + esc(String(p.id != null ? p.id : e.id)) + '">' +
          '<b>#' + p.id + '</b> · ' + esc(kind) +
          (p.kind === 'album' && itemsCount ? ' · ' + itemsCount + ' эл.' : '') +
          ' · ' + esc(src) + (date ? ' · ' + esc(date) : '') +
          '<div style="display:flex;gap:8px;align-items:flex-start;margin-top:4px" data-testid="fwd-visual">' + vis + '</div>' +
          (linkLine ? '<div style="margin-top:2px">' + linkLine + '</div>' : '') +
          (capShort ? '<div class="hint" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' + esc(capShort) + '</div>' : '') +
          (cap.length > 90 ? '<details style="font-size:12px"><summary class="hint">полный текст</summary><div class="hint" style="white-space:pre-wrap">' + esc(cap) + '</div></details>' : '') +
          '</div>';
      }).join('');
      var warn = fwdPending() > 0
        ? '<div class="hint" style="color:var(--err,#e05555);margin-top:6px" data-testid="fwd-preview-incomplete">' +
          'Предпросмотр не завершён: пересылка заблокирована, пока все посты не загружены.</div>'
        : '<div class="hint" style="margin-top:6px" data-testid="fwd-preview-complete">Предпросмотр полный: ' + okN + ' пост(ов).</div>';
      box.innerHTML = head + (rows || '<div class="hint">Нет выбранных постов</div>') + warn;
      // FR-09: hydrate the visual thumbnails (compact endpoint, LRU blob
      // cache with revocation — shared with the history tab).
      hydrateMedia(box);
    }
    function fwdFetchEntry(e) {
      return api('/api/posts/' + e.id).then(function (p) {
        if (state.fwdGen !== fwdGen) return;
        e.post = p; e.status = 'ok'; e.err = null;
      }).catch(function (err) {
        if (state.fwdGen !== fwdGen) return;
        e.status = 'error'; e.err = (err && err.message) || 'ошибка загрузки';
      });
    }
    (function loadAllSelected() {
      var box = byId('fwdSelPreview');
      if (!box) return;
      fwdEntries = Array.from(state.selected).map(function (pid) {
        return { id: pid, status: 'loading', err: null, post: null };
      });
      var BATCH = 15;
      var i = 0;
      function step() {
        if (state.fwdGen !== fwdGen || !byId('fwdSelPreview')) return;
        var chunk = fwdEntries.slice(i, i + BATCH);
        i += BATCH;
        if (!chunk.length) { fwdRenderPreview(); return; }
        Promise.all(chunk.map(fwdFetchEntry)).then(function () {
          fwdRenderPreview();
          if (i < fwdEntries.length) step();
        });
      }
      fwdRenderPreview();
      step();
      box.addEventListener('click', function (ev) {
        var rb = ev.target.closest('[data-fwd-retry]');
        if (rb) {
          var e1 = fwdEntries.find(function (x) { return x.id === Number(rb.dataset.fwdRetry); });
          if (e1) { e1.status = 'loading'; e1.err = null; fwdRenderPreview();
            fwdFetchEntry(e1).then(fwdRenderPreview); }
          return;
        }
        var dbtn = ev.target.closest('[data-fwd-drop]');
        if (dbtn) {
          var id = Number(dbtn.dataset.fwdDrop);
          fwdEntries = fwdEntries.filter(function (x) { return x.id !== id; });
          state.selected.delete(id);
          var c = document.querySelector('[data-pcheck="' + id + '"]');
          if (c) { c.textContent = ''; c.classList.remove('on'); }
          try { updateForwardBar(); } catch (x) { /* noop */ }
          fwdRenderPreview();
        }
      });
    })();
    // 3.13.0 FR-09.3: warn BEFORE sending if the selected posts were already
    // forwarded to the chosen destination (server resolves it the same way
    // forward_post does). The operator can still override with a checkbox.
    function fwdDestPayload() {
      var raw = byId('fwdDest').value;
      if (!raw) return null;
      var isTopic = raw.indexOf('tp:') === 0;
      var destId = Number(raw.split(':')[1]);
      if (!destId) return null;
      var pl = { post_ids: Array.from(state.selected), dest_channel: destId,
                 mode: byId('fwdUseCaption').checked ? 'custom' : 'original' };
      if (isTopic) pl.dest_topic = destId;
      return pl;
    }
    function checkForwarded() {
      var warn = byId('fwdDupWarn');
      var pl = fwdDestPayload();
      if (!warn || !pl) { if (warn) warn.style.display = 'none'; return; }
      warn.style.display = 'none';
      api('/api/forward-check', 'POST', pl).then(function (d) {
        var dups = (d && d.duplicates) ? d.duplicates : [];
        if (!dups.length) { warn.style.display = 'none'; return; }
        var names = dups.map(function (x) {
          return 'Пост #' + x.post_id +
            (x.delivered_msg_id ? ' (msg ' + x.delivered_msg_id + ')' : '');
        }).join('; ');
        warn.innerHTML = '<div style="font-size:13px;padding:10px;border:1px solid var(--warn,#e0a030);border-radius:8px;background:rgba(224,160,48,.08)" data-testid="fwd-dup-warn">' +
          '<b>Уже пересланы сюда:</b> ' + names +
          '<label style="display:flex;gap:8px;align-items:center;margin-top:8px;font-size:13px"><input type="checkbox" id="fwdAllowDup"> Переслать дубликаты всё равно</label>' +
          '</div>';
        warn.style.display = 'block';
      }).catch(function () { /* check is advisory; the server 409 is final */ });
    }
    byId('fwdDest').addEventListener('change', checkForwarded);
    byId('fwdUseCaption').addEventListener('change', checkForwarded);
    checkForwarded();
    byId('fwdGo').onclick = function () {
      // FR-09: the send is blocked until EVERY previewed post is confirmed —
      // the operator may never send a set whose content was not seen.
      if (fwdPending() > 0) {
        toast('Предпросмотр не завершён: ' + fwdPending() + ' пост(ов) без подтверждения содержимого. Повторите загрузку или уберите проблемные посты.', 'error');
        return;
      }
      var raw = byId('fwdDest').value;
      if (!raw) { toast('Выберите назначение', 'error'); return; }
      var isTopic = raw.indexOf('tp:') === 0;
      var destId = Number(raw.split(':')[1]);
      if (!destId) { toast('Выберите назначение', 'error'); return; }
      byId('fwdGo').disabled = true;
      // 3.13.0 FR-09.3: if the pre-check found duplicates, the operator must
      // explicitly confirm the re-send (the server enforces the same rule).
      var allowDup = false;
      var allowBox = byId('fwdAllowDup');
      if (allowBox && allowBox.checked) {
        allowDup = true;
      } else if (allowBox) {
        toast('Назначение уже получало эти посты. Отметьте «Всё равно», чтобы переслать дубликаты.', 'error');
        byId('fwdGo').disabled = false;
        return;
      }
      // forward each SELECTED post to the destination via the API. FR-09:
      // the ids are the PREVIEWED snapshot — exactly the set the operator
      // saw in full, never a drifted state.selected.
      var ids = fwdEntries.map(function (e) { return e.id; });
      if (!ids.length) { toast('Нет выбранных постов', 'error'); return; }
      var results = []; // {id, state: ok|unknown|error, detail}
      (function next(i) {
        if (i >= ids.length) { byId('fwdGo').disabled = false; state.selected = new Set();
          if (state.sourceId) refreshPosts();
          if (allPostsTabActive()) loadAllPostsData(0, false);
          var okN = results.filter(function (r) { return r.state === 'ok'; }).length;
          var unkN = results.filter(function (r) { return r.state === 'unknown'; }).length;
          var errN = results.length - okN - unkN;
          // HONEST per-post outcome (FR-08): a panel replaces the bare toast —
          // the operator sees WHICH post succeeded, which is unconfirmed and
          // which failed, and why. A 200 {ok:false, delivery_unknown} is NEVER
          // counted as delivered.
          var panel = '<div data-testid="fwd-results"><b>Результат пересылки</b>' +
            results.map(function (r) {
              var tone = r.state === 'ok' ? '' : (r.state === 'unknown' ? 'var(--warn,#e0a030)' : 'var(--err,#e05555)');
              var label = r.state === 'ok' ? 'доставлено' : (r.state === 'unknown' ? 'доставка не подтверждена — проверьте в Telegram' : 'ошибка');
              return '<div class="statrow" style="font-size:13px;padding:6px 0;border-bottom:1px solid var(--line)">' +
                '<b>#' + r.id + '</b> · <span style="color:' + tone + '">' + label + '</span>' +
                (r.detail ? '<div class="hint">' + esc(String(r.detail).slice(0, 160)) + '</div>' : '') +
                '</div>';
            }).join('') +
            '<div style="margin-top:8px;font-size:13px">Итого: ' + okN + ' ок' +
            (unkN ? ', ' + unkN + ' не подтверждено' : '') +
            (errN ? ', ' + errN + ' ошиб.' : '') + '</div>' +
            '<div class="pactions" style="margin-top:12px"><button type="button" class="btn" data-fwd-close>Закрыть</button></div></div>';
          var bEl = byId('forwardBody');
          if (bEl) {
            bEl.innerHTML = panel;
            var cb = bEl.querySelector('[data-fwd-close]');
            if (cb) cb.onclick = closeForward;
          }
          if (unkN || errN) {
            toast('Пересылка завершена с замечаниями — смотрите результаты', 'error');
          } else {
            toast('Переслано ' + okN);
            closeForward();
          }
          return; }
        var mode = byId('fwdUseCaption').checked ? 'custom' : 'original';
        var payload = { post_id: ids[i], dest_channel: destId, mode: mode };
        if (isTopic) payload.dest_topic = destId; // server resolves chat/forum
        if (allowDup) payload.allow_duplicate = true;
        api('/api/forward-post', 'POST', payload)
          .then(function (r) {
            if (r && r.ok === false) {
              results.push({ id: ids[i], state: 'unknown', detail: r.status || r.reason || '' });
            } else {
              results.push({ id: ids[i], state: 'ok', detail: '' });
            }
          }).catch(function (e) {
            results.push({ id: ids[i], state: 'error', detail: e.message });
          })
          .then(function () { next(i + 1); });
      })(0);
    };
  }
  function closeForward() { byId('forwardModal').classList.remove('open'); }

  // -- cross-navigation: source -> posts, post -> source ---------------------
  function navigateToSource(sourceId) {
    // FR-01 (product-completion): honest navigation to the Sources tab —
    // switch, scroll the source card into view and briefly highlight it.
    // (The old «mark selected via window.state» block referenced a global
    // that never existed — dead code that pretended to select.)
    if (window.TG_APP && TG_APP.show) { try { TG_APP.show('srcs'); } catch (e) {} }
    var tab = byId('tab-srcs'); if (tab) tab.click();
    var srcEl = document.querySelector('.src select[data-assign="' + sourceId + '"]');
    if (srcEl && srcEl.closest('.src')) {
      var card = srcEl.closest('.src');
      card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      var prev = card.style.outline;
      card.style.outline = '2px solid var(--accent, #4a9eff)';
      setTimeout(function () { card.style.outline = prev || ''; }, 1600);
    }
  }

  // -- accounts section (real runtime: connect / QR login / status / pause) --
  function loadAccounts() {
    var box = byId('accList'); if (!box) return;
    // Merge the static list with the LIVE runtime status so a row being
    // 'active' is never shown as connected unless its client really is.
    Promise.all([api('/api/accounts'), api('/api/accounts/live').catch(function () { return { accounts: [] }; })])
      .then(function (res) {
        var accounts = res[0].accounts || [];
        var live = {};
        (res[1].accounts || []).forEach(function (a) { live[a.id] = a; });
        if (byId('accInfo')) byId('accInfo').textContent = accounts.length + ' аккаунт(ов)';
        box.innerHTML = '';
        accounts.forEach(function (a) {
          var lv = live[a.id] || {};
          var rs = lv.runtime_status || 'disconnected';
          var connected = !!lv.connected;
          var paused = !!lv.paused;
          var ini = ((a.username || '•').replace('@', '')).charAt(0).toUpperCase();
          var statusText, dot;
          if (a.is_primary) { statusText = 'основной' + (connected ? ' · подключён' : ''); dot = connected ? 'ok' : 'off'; }
          else if (paused) { statusText = 'пауза'; dot = 'warn'; }
          else if (connected) { statusText = 'подключён'; dot = 'ok'; }
          else if (rs === 'error') { statusText = 'ошибка'; dot = 'err'; }
          else if (rs === 'unauthenticated') { statusText = 'нужна авторизация'; dot = 'warn'; }
          else { statusText = 'не подключён'; dot = 'off'; }
          var err = lv.last_error ? '<div class="aerr">' + esc(lv.last_error) + '</div>' : '';
          // action buttons differ by state
          var acts = '';
          if (!a.is_primary) {
            if (!connected) {
              acts += '<button type="button" class="btn" data-act="connect">Подключить</button>' +
                      '<button type="button" class="btn plain" data-act="login">Войти по QR</button>';
            } else {
              acts += '<button type="button" class="btn plain" data-act="toggle">' + (paused ? 'Вкл' : 'Пауза') + '</button>' +
                      '<button type="button" class="btn plain" data-act="disconnect">Отключить</button>';
            }
            acts += '<button type="button" class="btn" data-act="remove" style="background:var(--dest);color:#fff">Удалить</button>';
          }
          // 3.13.0 T5.1 (FR-11): per-account source import — merges this
          // account's dialogs into the unified catalog (dedup by channel id).
          if (connected) {
            acts += '<button type="button" class="btn plain" data-act="import">Импорт источников</button>';
          }
          var node = el(
            '<div class="account" data-acc="' + a.id + '">' +
            '  <div class="aic">' + esc(ini) + '</div>' +
            '  <div class="ainfo"><b>' + esc(a.username || ('аккаунт ' + a.id)) + '</b>' +
            '    <span><i class="sdot ' + dot + '"></i>' + esc(statusText) +
            ' · ' + esc(a.user_id ? ('TG ' + a.user_id) : 'нет TG-id') +
            ' · источников: ' + (a.source_count != null ? a.source_count : 0) + '</span>' + err + '</div>' +
            '  <div class="aacts">' + acts + '</div></div>');
          var cbtn = node.querySelector('[data-act="connect"]');
          if (cbtn) cbtn.onclick = function () { cbtn.disabled = true; cbtn.textContent = '…';
            api('/api/accounts/' + a.id + '/connect', 'POST').then(function (r) { toast(r.connected ? 'Подключён' : 'Не удалось: ' + (r.runtime_status || ''), r.connected ? 'ok' : 'error'); loadAccounts(); }).catch(function (e) { toast(e.message, 'error'); cbtn.disabled = false; cbtn.textContent = 'Подключить'; }); };
          var lbtn = node.querySelector('[data-act="login"]');
          if (lbtn) lbtn.onclick = function () { startLogin(a.id); };
          var t = node.querySelector('[data-act="toggle"]');
          if (t) t.onclick = function () { api('/api/accounts/' + a.id + '/' + (paused ? 'enable' : 'disable'), 'POST').then(loadAccounts).catch(function (e) { toast(e.message, 'error'); }); };
          var dbtn = node.querySelector('[data-act="disconnect"]');
          if (dbtn) dbtn.onclick = function () { api('/api/accounts/' + a.id + '/disconnect', 'POST').then(loadAccounts).catch(function (e) { toast(e.message, 'error'); }); };
          var rm = node.querySelector('[data-act="remove"]');
          if (rm) rm.onclick = function () {
            // `connected` (live runtime state) is in closure scope from the
            // forEach above; the server disconnects the live session before
            // removing regardless — the warning is UI honesty, not a gate.
            if (!confirm('Удалить аккаунт?' + (connected ? '\n\nВНИМАНИЕ: аккаунт подключён — активное Telegram-соединение будет разорвано.' : '')
              + '\n\nЕго источники и задачи очереди будут переназначены на основной аккаунт. История и доставленный контент не затрагиваются.')) return;
            api('/api/accounts/' + a.id + '/remove', 'POST').then(loadAccounts).catch(function (e) { toast(e.message, 'error'); });
          };
          var ib = node.querySelector('[data-act="import"]');
          if (ib) ib.onclick = function () { ib.disabled = true; ib.textContent = 'Импорт…';
            api('/api/accounts/' + a.id + '/refresh', 'POST').then(function (r) {
              toast('Импорт источников: всего ' + r.total + ', новых ' + r.added, 'ok');
              loadAccounts();
            }).catch(function (e) { toast(e.message, 'error'); });
            ib.disabled = false; ib.textContent = 'Импорт источников'; };
          box.appendChild(node);
        });
      })
      .catch(function (e) { box.innerHTML = '<div style="padding:16px;color:var(--hint)">' + esc(e.message) + '</div>'; });
  }

  // QR login flow: request the QR, show it in a modal, poll until authorized.
  function startLogin(accountId) {
    api('/api/accounts/' + accountId + '/login', 'POST').then(function (r) {
      if (!r.ok) { toast('Не удалось начать вход: ' + (r.error || ''), 'error'); return; }
      showLoginModal(accountId, r.qr_png);
    }).catch(function (e) { toast(e.message, 'error'); });
  }
  function showLoginModal(accountId, qrPng) {
    var modal = el('<div class="modal" id="loginModal"><div class="sheet" style="max-width:360px">' +
      '<div class="theader"><h3>Подключение аккаунта</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
      '<div class="loginbody">' +
      (qrPng ? '<img src="data:image/png;base64,' + qrPng + '" alt="QR" style="width:220px;height:220px;image-rendering:pixelated;margin:0 auto;display:block;border:8px solid #fff;box-shadow:0 2px 12px rgba(0,0,0,.3)">' : '') +
      '<p style="font-size:13px;color:var(--hint);margin-top:14px;text-align:center">Откройте Telegram → Настройки → Устройства → <b>Добавить устройство</b> и отсканируйте QR.</p>' +
      '<p id="loginStatus" style="font-size:13px;text-align:center;min-height:18px">Ожидание…</p>' +
      '</div></div></div>');
    document.body.appendChild(modal);
    var poll = setInterval(function () {
      api('/api/accounts/' + accountId + '/login')
        .then(function (s) {
          var st = byId('loginStatus'); if (st) st.textContent = s.status === 'authorized' ? 'Готово!' : (s.status === 'error' ? 'Ошибка' : 'Ожидание…');
          if (s.status === 'authorized') { clearInterval(poll); setTimeout(function () { modal.remove(); loadAccounts(); toast('Аккаунт подключён', 'ok'); }, 700); }
          else if (s.status === 'error') { clearInterval(poll); }
        }).catch(function () { /* keep polling */ });
    }, 2000);
    modal.querySelector('[data-close]').onclick = function () { clearInterval(poll); modal.remove(); };
  }
  function addAccount() {
    var uname = prompt('Юзернейм или @username нового аккаунта (или ID):');
    if (uname == null) return;
    api('/api/accounts', 'POST', { username: uname.trim() }).then(function () { toast('Аккаунт добавлен'); loadAccounts(); })
      .catch(function (e) { toast(e.message, 'error'); });
  }

  // -- 3.7.5 access management (owner-only) ---------------------------------
  function accessStateLabel(st) {
    return ({ owner: 'Владелец', allowed: 'Доступен',
              awaiting_first_login: 'Ожидает входа', blocked: 'Заблокирован',
              revoked: 'Отозван', not_allowed: 'Не разрешён' }[st] || st);
  }
  function renderAccessUser(u) {
    var name = u.name || u.username || ('ID ' + u.user_id);
    var sub = [];
    if (u.username) sub.push('@' + u.username);
    sub.push('ID ' + u.user_id);
    if (u.last_login_at) sub.push('вход: ' + fmtDate(u.last_login_at));
    if (u.expires_at && u.state === 'allowed') sub.push('доступ до: ' + fmtDate(u.expires_at));
    var acts = u.state === 'revoked'
      ? '<button type="button" class="btn plain" data-ac="allow">Разрешить</button>'
      : '<button type="button" class="btn plain" data-ac="revoke">Отозвать</button>';
    var node = el('<div class="accrow" data-uid="' + u.user_id + '">' +
      '<div class="aic">' + esc((name.charAt(0) || 'U').toUpperCase()) + '</div>' +
      '<div class="ainfo"><b>' + esc(name) + '</b><div class="ameta">' + esc(sub.join(' · ')) + '</div>' +
      '<span class="abadge ' + esc(u.state) + '">' + esc(accessStateLabel(u.state)) + '</span></div>' +
      '<div class="aacts">' + acts + '</div></div>');
    var rb = node.querySelector('[data-ac="revoke"]');
    if (rb) rb.onclick = function () {
      var reason = prompt('Причина отзыва (необязательно):'); if (reason === null) return;
      api('/api/access/users/' + u.user_id + '/revoke', 'POST', { reason: reason || null })
        .then(function () { toast('Доступ отозван'); loadAccess(); })
        .catch(function (e) { toast(e.message, 'error'); });
    };
    var ab = node.querySelector('[data-ac="allow"]');
    if (ab) ab.onclick = function () {
      if (!confirm('Разрешить доступ пользователю ' + u.user_id + '? Ему придётся войти заново.')) return;
      api('/api/access/users/' + u.user_id + '/allow', 'POST', {})
        .then(function () { toast('Доступ разрешён'); loadAccess(); })
        .catch(function (e) { toast(e.message, 'error'); });
    };
    return node;
  }
  var _accTimer = null;
  function loadAccess() {
    var box = byId('accessList'); if (!box) return;
    renderAccessPwdBox();
    var q = (byId('accessSearch') || {}).value || '';
    box.innerHTML = '<div style="padding:16px;color:var(--hint)">Загрузка…</div>';
    api('/api/access/users' + (q ? '?q=' + encodeURIComponent(q) : ''))
      .then(function (j) {
        box.innerHTML = '';
        (j.users || []).forEach(function (u) { box.appendChild(renderAccessUser(u)); });
        if (!(j.users || []).length) box.innerHTML = '<div style="padding:16px;color:var(--hint);text-align:center">Пока никто не разрешён</div>';
      })
      .catch(function (e) { box.innerHTML = '<div style="padding:16px;color:var(--hint)">' + esc(e.message) + '</div>'; });
  }
  function accessAdd() {
    var input = byId('accessAddId'); if (!input) return;
    var id = parseInt(input.value, 10);
    if (!id || id <= 0) { toast('Введите числовой Telegram ID', 'error'); return; }
    api('/api/access/users', 'POST', { user_id: id })
      .then(function () { input.value = ''; toast('Пользователь разрешён'); loadAccess(); })
      .catch(function (e) { toast(e.message, 'error'); });
  }

  // -- 3.14.0 / FR-10 §3.1: owner password-gate management (Mini App) --------
  // Settings → Доступ → «Парольный доступ». Every destructive action asks
  // for an explicit confirmation and explains the consequences BEFORE the
  // request; the server independently requires confirm flags (defence in
  // depth) and is owner-gated. The password is only ever sent in a JSON
  // body, never a URL, never echoed back.
  function renderAccessPwdBox() {
    var box = byId('accessPwd'); if (!box) return;
    box.innerHTML = '<div style="padding:12px 14px;color:var(--hint)">Загрузка…</div>';
    api('/api/auth/settings').then(function (s) {
      var gate = s.gate_enabled ? 'включена' : 'ОТКЛЮЧЕНА';
      var pwd = s.password_configured ? 'задан' : 'НЕ задан';
      var html = '<div class="accrow" style="align-items:flex-start">' +
        '<div class="aic" aria-hidden="true">🔒</div>' +
        '<div class="ainfo"><b>Парольный доступ</b>' +
        '<div class="ameta">Защита: ' + esc(gate) + ' · пароль: ' + esc(pwd) +
        ' · срок доступа: ' + esc(String(s.access_days)) + ' дн · пользовател: ' +
        esc(String(s.user_count)) + ' (активных сесс: ' + esc(String(s.active_grants)) + ')</div>' +
        '<div class="ameta" style="margin-top:4px">' + (s.gate_enabled
          ? 'Новые пользователи входят по общему паролю.'
          : 'ВНИМАНИЕ: все разрешённые пользователи входят без пароля (по идентичности Telegram). Авторизация Telegram и права владельца продолжают действовать.') + '</div>' +
        '<div class="pactions" style="margin-top:8px">' +
        (s.password_configured
          ? '<button type="button" class="btn plain" data-pw="change">Сменить пароль</button>'
          : '<button type="button" class="btn" data-pw="set">Задать пароль</button>') +
        (s.password_configured
          ? (s.gate_enabled
            ? '<button type="button" class="btn plain" data-pw="off">Выключить защиту</button>'
            : '<button type="button" class="btn" data-pw="on">Включить защиту</button>')
          : '') +
        '<button type="button" class="btn plain" data-pw="revoke-others">Отозвать всех, кроме меня</button>' +
        '</div>' +
        '<div class="pactions" style="margin-top:6px;display:flex;gap:6px;align-items:center">' +
        'Срок доступа: <input type="number" id="accessDaysInput" min="1" max="365" ' +
        'value="' + esc(String(s.access_days)) + '" style="width:70px"> дн ' +
        '<button type="button" class="btn plain" data-pw="days">Сохранить срок</button>' +
        '<span style="color:var(--hint);font-size:12px">(действует на новые выдачи)</span>' +
        '</div></div></div>';
      box.innerHTML = html;
      var b;
      b = box.querySelector('[data-pw="days"]');
      if (b) b.onclick = function () {
        var inp = document.getElementById('accessDaysInput');
        var v = parseInt(inp && inp.value, 10);
        if (isNaN(v) || v < 1 || v > 365) { toast('Срок: целое число от 1 до 365 дней', 'error'); return; }
        api('/api/auth/access-days', 'POST', { days: v })
          .then(function () { toast('Срок доступа: ' + v + ' дн'); loadAccess(); })
          .catch(function (e) { toast(e.message, 'error'); });
      };
      b = box.querySelector('[data-pw="set"]');
      if (b) b.onclick = function () { openSetPwdModal(); };
      b = box.querySelector('[data-pw="change"]');
      if (b) b.onclick = function () { openChangePwdModal(); };
      b = box.querySelector('[data-pw="off"]');
      if (b) b.onclick = function () {
        if (!confirm('Выключить парольную защиту?\n\nВсе разрешённые пользователи смогут входить БЕЗ пароля (по авторизации Telegram). Вы всегда сохраняете доступ. Пароль не удаляется — защиту можно вернуть в один шаг.')) return;
        api('/api/auth/gate', 'POST', { enabled: false, confirm: true })
          .then(function () { toast('Защита выключена'); loadAccess(); })
          .catch(function (e) { toast(e.message, 'error'); });
      };
      b = box.querySelector('[data-pw="on"]');
      if (b) b.onclick = function () {
        if (!confirm('Включить парольную защиту? Новые и истёкшие сессии снова потребуют общий пароль.')) return;
        api('/api/auth/gate', 'POST', { enabled: true, confirm: true })
          .then(function () { toast('Защита включена'); loadAccess(); })
          .catch(function (e) { toast(e.message, 'error'); });
      };
      b = box.querySelector('[data-pw="revoke-others"]');
      if (b) b.onclick = function () {
        if (!confirm('Отозвать доступ у ВСЕХ пользователей, кроме вас? Они должны будут войти заново.')) return;
        api('/api/auth/revoke-others', 'POST', { confirm: true })
          .then(function (r) { toast('Отозвано сессий: ' + (r.revoked_grants || 0)); loadAccess(); })
          .catch(function (e) { toast(e.message, 'error'); });
      };
    }).catch(function (e) {
      box.innerHTML = '<div style="padding:12px 14px;color:var(--hint)">' + esc(e.message) + '</div>';
    });
  }
  function openSetPwdModal() {
    // 3.14.1 §2: FIRST-TIME password set (or owner reset) straight from the
    // settings — the server endpoint is owner-identity-gated (bootstrap or
    // reset), hashes with argon2id, clears any active lockout.
    var modal = el('<div class="modal" id="spwModal"><div class="sheet" style="max-width:380px">' +
      '<div class="theader"><h3>Пароль доступа</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
      '<div style="display:flex;flex-direction:column;gap:10px;padding:4px 2px 10px">' +
      '<p style="font-size:12px;color:var(--hint);margin:0">Пароль станет общим ключом входа для всех разрешённых пользователей. Минимум 8 символов. Пароль хранится только в виде хеша.</p>' +
      '<input type="password" id="spwNew" placeholder="Пароль" autocomplete="new-password" style="padding:10px">' +
      '<input type="password" id="spwConfirm" placeholder="Повторите пароль" autocomplete="new-password" style="padding:10px">' +
      '<div class="pactions"><button type="button" class="btn" id="spwGo">Задать пароль</button> <button type="button" class="btn plain" data-close>Отмена</button></div>' +
      '</div></div></div>');
    document.body.appendChild(modal);
    modal.querySelectorAll('[data-close]').forEach(function (b) { b.onclick = function () { modal.remove(); }; });
    modal.querySelector('#spwGo').onclick = function () {
      var newP = modal.querySelector('#spwNew').value;
      var conf = modal.querySelector('#spwConfirm').value;
      if (newP.length < 8) { toast('Пароль: минимум 8 символов', 'error'); return; }
      if (newP !== conf) { toast('Пароли не совпадают', 'error'); return; }
      var go = modal.querySelector('#spwGo'); go.disabled = true;
      api('/api/auth/set-password', 'POST', { password: newP })
        .then(function () {
          modal.remove();
          toast('Пароль задан');
          loadAccess();
        })
        .catch(function (e) { go.disabled = false; toast(e.message, 'error'); });
    };
    modal.querySelector('#spwNew').focus();
  }
  function openChangePwdModal() {
    var modal = el('<div class="modal" id="cpwModal"><div class="sheet" style="max-width:380px">' +
      '<div class="theader"><h3>Смена пароля</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
      '<div style="display:flex;flex-direction:column;gap:10px;padding:4px 2px 10px">' +
      '<p style="font-size:12px;color:var(--hint);margin:0">Текущий пароль нужен для подтверждения. Новый пароль — минимум 8 символов, не должен совпадать со старым.</p>' +
      '<input type="password" id="cpwOld" placeholder="Текущий пароль" autocomplete="current-password" style="padding:10px">' +
      '<input type="password" id="cpwNew" placeholder="Новый пароль" autocomplete="new-password" style="padding:10px">' +
      '<input type="password" id="cpwConfirm" placeholder="Повторите новый пароль" autocomplete="new-password" style="padding:10px">' +
      '<label style="display:flex;gap:8px;align-items:flex-start;font-size:13px"><input type="checkbox" id="cpwRevoke" checked style="margin-top:3px"> <span>Отозвать сессии всех остальных пользователей (войдут по новому паролю)</span></label>' +
      '<div class="pactions"><button type="button" class="btn" id="cpwGo">Сменить</button> <button type="button" class="btn plain" data-close>Отмена</button></div>' +
      '</div></div></div>');
    document.body.appendChild(modal);
    modal.querySelectorAll('[data-close]').forEach(function (b) { b.onclick = function () { modal.remove(); }; });
    modal.querySelector('#cpwGo').onclick = function () {
      var oldP = modal.querySelector('#cpwOld').value;
      var newP = modal.querySelector('#cpwNew').value;
      var conf = modal.querySelector('#cpwConfirm').value;
      var revoke = modal.querySelector('#cpwRevoke').checked;
      if (!oldP) { toast('Введите текущий пароль', 'error'); return; }
      if (newP.length < 8) { toast('Новый пароль: минимум 8 символов', 'error'); return; }
      if (newP !== conf) { toast('Пароли не совпадают', 'error'); return; }
      var go = modal.querySelector('#cpwGo'); go.disabled = true;
      api('/api/auth/change-password', 'POST',
           { old_password: oldP, new_password: newP, confirm: conf, revoke_grants: revoke })
        .then(function (r) {
          modal.remove();
          toast('Пароль изменён' + (r.revoked_grants ? ' · отозвано сессий: ' + r.revoked_grants : ''));
          loadAccess();
        })
        .catch(function (e) { go.disabled = false; toast(e.message, 'error'); });
    };
    modal.querySelector('#cpwOld').focus();
  }
  function setAccessTabVisible(owner) {
    var tab = byId('tab-access'); if (tab) tab.hidden = !owner;
  }

  // -- auth gate -------------------------------------------------------------
  var authChecked = false;
  function _showAuthForm(which) {
    var scr = byId('authScreen'); if (!scr) return;
    scr.classList.add('show');
    ['verifyForm', 'bootForm', 'noticeForm'].forEach(function (id) {
      var f = byId(id); if (f) f.style.display = (id === which) ? '' : 'none';
    });
  }
  function checkAuth() {
    if (authChecked) return Promise.resolve(true);
    return api('/api/auth/status', 'GET', null, { noAuthGate: true }).then(function (st) {
      authChecked = true;
      setAccessTabVisible(!!st.is_owner);
      // Open mode (gate off, no password): nothing to gate, just open.
      if (!st.password_configured && !st.auth_required) return true;
      // Gate on but no password set yet: the owner bootstraps it; others wait.
      if (!st.password_configured) {
        if (st.is_owner) { _showAuthForm('bootForm'); if (byId('bootPwd')) byId('bootPwd').focus(); }
        else { byId('noticeMsg').textContent = 'Пароль доступа ещё не задан. Обратитесь к владельцу.'; _showAuthForm('noticeForm'); }
        return false;
      }
      // Gate on + password set: authenticated users pass, others verify or are
      // told they have no (or a revoked) access.
      if (st.authenticated) return true;
      if (st.state === 'not_allowed' || st.state === 'revoked') {
        byId('noticeMsg').textContent = st.state === 'revoked'
          ? 'Доступ отозван. Обратитесь к владельцу.'
          : 'Ваш Telegram не в списке доступа. Обратитесь к владельцу.';
        _showAuthForm('noticeForm');
        return false;
      }
      showAuthScreen(st.locked, st.lockout_remaining);
      return false;
    }).catch(function (e) {
      // NOTE: do NOT latch authChecked on a failed status probe — the next
      // action re-checks instead of permanently assuming "open". The UI still
      // opens (the SERVER enforces the gate on every request either way).
      return true; /* no auth wired / probe failed -> open, server enforces */
    });
  }
  // FR-10 (product-completion): mid-session re-auth prompt. Debounced so a
  // burst of 401/403 responses shows the gate exactly once.
  var _authLossPrompted = false;
  function _handleAuthLoss(status, detail) {
    if (_authLossPrompted) return;
    _authLossPrompted = true;
    setTimeout(function () { _authLossPrompted = false; }, 5000);
    authChecked = false;
    var msg = status === 401
      ? 'Сессия Telegram истекла. Откройте Mini App заново из чата с ботом.'
      : 'Доступ истёк или отозван. Введите пароль для повторного входа.';
    try {
      if (status === 401) {
        var nm = byId('noticeMsg');
        if (nm) { nm.textContent = msg; _showAuthForm('noticeForm'); return; }
      } else {
        showAuthScreen(false, 0);
        var ae = byId('authErr'); if (ae) ae.textContent = msg;
        return;
      }
    } catch (x) { /* fall through to toast */ }
    try { toast(msg, 'error'); } catch (y) { /* noop */ }
  }
  function showAuthScreen(locked, remaining) {
    _showAuthForm('verifyForm');
    if (byId('authSubmit')) byId('authSubmit').disabled = !!locked;
    if (locked && byId('authLock')) byId('authLock').textContent = 'Слишком много попыток. Повторите через ' + Math.ceil((remaining || 0) / 60) + ' мин.';
    if (byId('authErr')) byId('authErr').textContent = '';
    if (byId('authPwd')) byId('authPwd').focus();
  }
  function submitAuth() {
    var pwd = byId('authPwd').value;
    var btn = byId('authSubmit'); if (btn) btn.disabled = true;
    api('/api/auth/verify', 'POST', { password: pwd }).then(function (r) {
      // 3.13.0 T4.3 (FR-10): the password field is cleared on EVERY outcome
      // (success, wrong password, lockout, not-authorized) — never lingers.
      byId('authPwd').value = '';
      if (r.ok) { byId('authScreen').classList.remove('show'); toast('Доступ выдан'); handleDeepLink(); }
      else if (r.status === 'locked') { showAuthScreen(true, r.lockout_remaining); }
      else if (r.status === 'not_authorized') { byId('noticeMsg').textContent = r.message || 'Ваш Telegram не в списке доступа.'; _showAuthForm('noticeForm'); }
      else { byId('authErr').textContent = 'Неверный пароль (' + r.remaining + ' попыток)'; }
    }).catch(function (e) { byId('authErr').textContent = e.message; byId('authPwd').value = ''; if (btn) btn.disabled = false; });
  }
  function submitBootstrap() {
    var p1 = byId('bootPwd').value, p2 = byId('bootPwd2').value, btn = byId('bootSubmit');
    if (p1.length < 8) { byId('bootErr').textContent = 'Пароль должен быть не короче 8 символов'; return; }
    if (p1 !== p2) { byId('bootErr').textContent = 'Пароли не совпадают'; return; }
    if (btn) btn.disabled = true;
    api('/api/auth/set-password', 'POST', { password: p1 }).then(function () {
      // Owner-gated creation succeeded; now authenticate to get a grant, open.
      return api('/api/auth/verify', 'POST', { password: p1 }).then(function () {
        byId('authScreen').classList.remove('show');
        byId('bootPwd').value = ''; byId('bootPwd2').value = '';
        toast('Пароль установлен, доступ выдан');
        handleDeepLink();
      });
    }).catch(function (e) { byId('bootErr').textContent = e.message; byId('bootPwd').value = ''; byId('bootPwd2').value = ''; if (btn) btn.disabled = false; });
  }

  // -- source card "посты" button -------------------------------------------
  function augmentSourceCards() {
    // Inject a "посты" button into each rendered source card's .act. The card
    // has no data-src of its own, so the source id comes from the card's
    // select[data-assign] (fallback: the check button's data-sel).
    document.querySelectorAll('.src .act').forEach(function (act) {
      if (act.querySelector('[data-act="posts"]')) return;
      var sel = act.querySelector('select[data-assign]');
      var src = act.closest('.src');
      var chk = src ? src.querySelector('[data-sel]') : null;
      var id = sel ? sel.getAttribute('data-assign') : (chk ? chk.getAttribute('data-sel') : null);
      if (!id) return;
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'btn plain'; b.setAttribute('data-act', 'posts');
      b.textContent = 'Посты';
      b.addEventListener('click', function (e) { e.stopPropagation(); openPosts(Number(id)); });
      act.appendChild(b);
    });
  }
  // observe the sources list to inject buttons after each render
  function watchSourceList() {
    var list = byId('sourcesList');
    if (!list) return;
    new MutationObserver(function () { augmentSourceCards(); }).observe(list, { childList: true, subtree: true });
    augmentSourceCards();
  }

  function byId(id) { return document.getElementById(id); }

  // -- cross-navigation: queue/history -> catalog post -----------------------
  // 3.10.1 FR-01: queue/history rows link to the catalog post. Switch to the
  // global "Посты" tab and open the post's preview directly (openPreview is
  // id-based, so no need to find the post in the current page first).
  function openPost(postId) {
    var tab = byId('tab-posts');
    if (tab) tab.click();
    openPreview(Number(postId));
  }

  // -- deep link (3.11.1) ------------------------------------------------------
  // Open one post directly by its Telegram number (e.g. №58837) after the auth
  // gate, without paging through the catalog. Sources: URL hash "#post-58837"
  // / "#58837", or a Telegram startapp param ("post-58837" / "58837").
  // Resolution reuses the existing numeric q-search, which also matches
  // origin_msg_id (posts store). Post data is never modified.
  var _deepLinkDone = false;
  function handleDeepLink() {
    if (_deepLinkDone) return;
    var num = null;
    try {
      var sp = (window.tg && window.tg.initDataUnsafe && window.tg.initDataUnsafe.start_param) || '';
      num = (typeof parsePostDeepLink === 'function')
        ? parsePostDeepLink({ hash: location.hash, search: location.search, startParam: sp })
        : null;
    } catch (e) { num = null; }
    if (!num) return;
    _deepLinkDone = true;
    try { history.replaceState(null, '', location.pathname + location.search); } catch (e) {}
    api('/api/posts?q=' + num + '&limit=50').then(function (r) {
      var posts = (r && r.posts) || [];
      var p = null, i;
      for (i = 0; i < posts.length; i++) {
        if (posts[i].origin_msg_id === num) { p = posts[i]; break; }
      }
      if (!p) for (i = 0; i < posts.length; i++) {
        if (posts[i].id === num) { p = posts[i]; break; }
      }
      if (p) openPost(p.id);
      else toast('Публикация №' + num + ' не найдена', 'error');
    }).catch(function (e) { toast('Не удалось открыть публикацию: ' + e.message, 'error'); });
  }

  // -- public API ------------------------------------------------------------
  if (typeof window !== 'undefined') {
    window.tgvPosts = {
      openPosts: openPosts, refreshPosts: refreshPosts, openPreview: openPreview,
      openPost: openPost,
      openEditor: openEditor, navigateToSource: navigateToSource, loadAccounts: loadAccounts,
      checkAuth: checkAuth, addAccount: addAccount, loadAllPosts: loadAllPosts,
      loadAccess: loadAccess, accessAdd: accessAdd, setAccessTabVisible: setAccessTabVisible,
    };
  }

  // -- boot ------------------------------------------------------------------
  function boot() {
    // forward bar (floating) — created dynamically
    var bar = el('<div id="forwardBar" class="bulkbar" style="display:none"><span class="cnt" id="forwardCount">0</span><button type="button" class="btn" id="fwdOpen">Переслать</button><button type="button" class="btn plain" id="fwdClear">Снять</button></div>');
    document.body.appendChild(bar);
    if (byId('fwdOpen')) byId('fwdOpen').onclick = openForward;
    if (byId('fwdClear')) byId('fwdClear').onclick = function () { state.selected = new Set(); document.querySelectorAll('[data-pcheck]').forEach(function (c) { c.textContent = ''; c.classList.remove('on'); }); updateForwardBar(); };
    // modal close on backdrop click — FR-06: closing the PREVIEW via backdrop
    // must also stop its video players (the ✕ button already did; backdrop
    // silently left the audio running).
    ['previewModal', 'editorModal', 'postsModal', 'forwardModal'].forEach(function (id) {
      var m = byId(id); if (!m) return;
      m.addEventListener('click', function (e) {
        if (e.target !== m) return;
        if (id === 'previewModal') {
          try { m.querySelectorAll('video.vplayer').forEach(function (v) { v.pause(); }); } catch (x) { /* noop */ }
          var sh = byId('previewSheet'); if (sh) sh.removeAttribute('data-painted');
        }
        m.classList.remove('open');
      });
    });
    if (byId('postsClose')) byId('postsClose').onclick = function () { byId('postsModal').classList.remove('open'); };
    // 3.7.5: revoke all private-media Blob URLs when the posts view is torn
    // down. A MutationObserver catches every close path (backdrop click AND the
    // close button) so object URLs are released and never accumulate.
    (function () {
      var m = byId('postsModal'); if (!m) return;
      var obs = new MutationObserver(function () {
        if (!m.classList.contains('open')) revokeMedia();
      });
      obs.observe(m, { attributes: true, attributeFilter: ['class'] });
    })();
    if (byId('forwardClose')) byId('forwardClose').onclick = closeForward;
    // accounts tab wiring
    var tabAcc = byId('tab-accounts');
    if (tabAcc) tabAcc.addEventListener('click', function () { loadAccounts(); });
    // 3.9.0 / FR-09: global "Previous Posts" tab
    var tabPosts = byId('tab-posts');
    if (tabPosts) tabPosts.addEventListener('click', function () { loadAllPosts(); });
    if (byId('btnAddAccount')) byId('btnAddAccount').addEventListener('click', addAccount);
    // 3.7.5 access management wiring (owner-only tab)
    if (byId('tab-access')) byId('tab-access').addEventListener('click', function () { loadAccess(); });
    if (byId('accessAddBtn')) byId('accessAddBtn').addEventListener('click', accessAdd);
    if (byId('accessAddId')) byId('accessAddId').addEventListener('keydown', function (e) { if (e.key === 'Enter') accessAdd(); });
    if (byId('accessSearch')) byId('accessSearch').addEventListener('input', function () {
      clearTimeout(_accTimer); _accTimer = setTimeout(loadAccess, 250);
    });
    // auth
    if (byId('authSubmit')) byId('authSubmit').addEventListener('click', submitAuth);
    if (byId('authPwd')) byId('authPwd').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitAuth(); });
    if (byId('bootSubmit')) byId('bootSubmit').addEventListener('click', submitBootstrap);
    if (byId('bootPwd2')) byId('bootPwd2').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitBootstrap(); });
    // wire the source "посты" button into cards as they render
    watchSourceList();
    // run the auth gate once, then allow the app to proceed; a deep link
    // (#post-<number> or startapp) is honoured only after auth passes (3.11.1)
    checkAuth().then(function (ok) { if (ok) handleDeepLink(); });
  }
  // Node tests (tests/ui-posts.test.mjs) import the pure helpers without a
  // DOM — skip the bootstrap in that environment.
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { applyTemplate: applyTemplate };
    return;
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
