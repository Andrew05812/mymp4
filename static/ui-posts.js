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
  var state = { sourceId: null, posts: [], selected: new Set(), previewPost: null, lastSource: {} };

  function el(html) { var d = document.createElement('div'); d.innerHTML = html.trim(); return d.firstElementChild; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function fmtDate(ts) { if (!ts) return ''; var d = new Date(ts * 1000); return d.toLocaleString(); }
  function toast(m, kind) { if (window.tgvUI && tgvUI.toast) tgvUI.toast(m, kind); else console.warn(m); }

  var KIND_ICON = { photo: '📷', video: '🎬', album: '🖼️', document: '📄', link: '🔗', text: '📝' };
  var KIND_LABEL = { photo: 'Фото', video: 'Видео', album: 'Альбом', document: 'Док.', link: 'Ссылка', text: 'Текст' };
  function kindInfo(k) { return { icon: KIND_ICON[k] || '▪️', label: KIND_LABEL[k] || k || '—' }; }

  // -- api helper (matches the app's global) ---------------------------------
  function api(url, method, body) {
    return fetch(url, { method: method || 'GET',
      headers: { 'Content-Type': 'application/json', 'X-Init-Data': initData() },
      body: body == null ? undefined : JSON.stringify(body) }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error((j && j.detail) || ('HTTP ' + r.status));
        return j;
      });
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
    var src = (window.S && S.sources || []).find(function (x) { return x.id === sourceId; });
    if (src) state.lastSource = src;
    var modal = byId('postsModal');
    if (byId('postsTitle')) byId('postsTitle').textContent = 'Посты: ' + (src ? src.title : sourceId);
    byId('postsList').innerHTML = '<div style="padding:16px;color:var(--hint)">Загрузка…</div>';
    modal.classList.add('open');
    refreshPosts();
  }

  function refreshPosts() {
    if (!state.sourceId) return;
    api('/api/posts?source_id=' + encodeURIComponent(state.sourceId) + '&limit=50')
      .then(function (j) { state.posts = j.posts || []; renderPosts(j.count); })
      .catch(function (e) { toast('Ошибка: ' + e.message, 'error'); byId('postsList').innerHTML = '<div style="padding:16px;color:var(--hint)">' + esc(e.message) + '</div>'; });
  }

  function postThumb(p) {
    if (p.items && p.items.length && p.items[0].thumb_url) return '<img src="' + esc(p.items[0].thumb_url) + '" alt="">';
    var ki = kindInfo(p.kind); return ki.icon;
  }
  function postTitle(p) {
    if (p.items && p.items.length) { var t = p.items[0].caption; if (t) return t; }
    if (p.caption) return p.caption;
    var ki = kindInfo(p.kind); return ki.label + ' #' + p.origin_msg_id;
  }

  function renderPosts(count) {
    var box = byId('postsList');
    box.innerHTML = '';
    if (!state.posts.length) { box.innerHTML = '<div style="padding:16px;color:var(--hint);text-align:center">Нет прошедших постов</div>'; return; }
    state.posts.forEach(function (p) {
      var ki = kindInfo(p.kind);
      var n = p.items && p.items.length ? ' · ' + p.items.length + ' фото' : '';
      var card = el(
        '<div class="postcard" data-post="' + p.id + '" tabindex="0">' +
        '  <label class="pcheck" data-pcheck="' + p.id + '" title="Выбрать" aria-label="Выбрать">' + (state.selected.has(p.id) ? '✓' : '') + '</label>' +
        '  <div class="pthumb">' + postThumb(p) + '</div>' +
        '  <div class="pbody"><div class="ptitle">' + esc(postTitle(p)) + '</div>' +
        '    <div class="pmeta"><span class="kindtag">' + ki.label + n + '</span><span>' + esc(fmtDate(p.ts)) + '</span></div></div>' +
        '  <button type="button" class="pmenu" data-pmenu="' + p.id + '" aria-label="Действия">⋯</button>' +
        '</div>');
      card.addEventListener('click', function (e) {
        if (e.target.closest('[data-pcheck]') || e.target.closest('[data-pmenu]')) return;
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
      box.appendChild(card);
    });
    updateForwardBar();
  }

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
    var existing = byId('pmenuSheet'); if (existing) existing.remove();
    var p = state.posts.find(function (x) { return x.id === postId; });
    var sheet = el(
      '<div id="pmenuSheet" class="tsheet" style="position:fixed;left:50%;bottom:84px;transform:translateX(-50%);z-index:220;width:calc(100% - 28px);max-width:300px;max-height:none;padding:6px">' +
      '  <button type="button" class="btn" data-act="preview" style="width:100%;margin:3px 0">Просмотр</button>' +
      '  <button type="button" class="btn" data-act="edit" style="width:100%;margin:3px 0">Редактировать описание</button>' +
      '  <button type="button" class="btn" data-act="send" style="width:100%;margin:3px 0">Переслать</button>' +
      '  <button type="button" class="btn" data-act="open" style="width:100%;margin:3px 0">Открыть в Telegram</button>' +
      '  <button type="button" class="btn" data-act="delete" style="width:100%;margin:3px 0;background:var(--dest);color:#fff">Удалить</button>' +
      '</div>');
    document.body.appendChild(sheet);
    sheet.addEventListener('click', function (e) {
      var b = e.target.closest('[data-act]'); if (!b) return;
      var act = b.getAttribute('data-act');
      sheet.remove();
      if (act === 'preview') openPreview(postId);
      else if (act === 'edit') openEditor(postId);
      else if (act === 'send') { state.selected = new Set([postId]); openForward(); }
      else if (act === 'open') { api('/api/posts/' + postId).then(function (d) { if (d.link && d.link.url) window.open(d.link.url, '_blank'); else toast('Ссылка недоступна', 'error'); }); }
      else if (act === 'delete') { if (confirm('Удалить пост?')) api('/api/posts/' + postId + '/delete', 'POST').then(function () { toast('Пост удалён'); refreshPosts(); }).catch(function (e) { toast(e.message, 'error'); }); }
    });
  }

  // -- preview ---------------------------------------------------------------
  function openPreview(postId) {
    var p = state.posts.find(function (x) { return x.id === postId; }) || null;
    api('/api/posts/' + postId).then(function (d) {
      state.previewPost = d;
      var ki = kindInfo(d.kind);
      var media;
      if (d.items && d.items.length > 1) {
        media = '<div class="album">' + d.items.map(function (it) {
          return it.thumb_url ? '<img src="' + esc(it.thumb_url) + '" alt="">' : '<div class="ph">' + kindIcon(it.media_type) + '</div>';
        }).join('') + '</div>';
      } else if (d.items && d.items.length && d.items[0].thumb_url) {
        media = '<img src="' + esc(d.items[0].thumb_url) + '" alt="">';
      } else {
        media = '<div class="ph" style="height:120px">' + (d.frame_url ? '' : ki.icon) + '</div>';
      }
      var cap = esc(d.rendered_caption.text) || '<span style="color:var(--hint)">— (без текста) —</span>';
      var links = '';
      if (d.link && d.link.url) links += '<a href="' + esc(d.link.url) + '" target="_blank" rel="noopener">Открыть оригинал</a>';
      if (d.link && !d.link.url) links += '<span>Оригинал: приватный — только в приложении</span>';
      var sheet = byId('previewSheet');
      sheet.innerHTML =
        '<div class="theader"><h3>' + esc(ki.label) + ' · ' + esc(d.source && d.source.title || '') + '</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
        '<div class="pmedia">' + media + '</div>' +
        '<div class="pcaption">' + cap + '</div>' +
        '<div class="prow"><span>' + esc(fmtDate(d.ts)) + '</span><span>№' + d.origin_msg_id + '</span>' + links + '</div>' +
        '<div class="pactions">' +
        '  <button type="button" class="btn" data-act="edit">Описание</button>' +
        '  <button type="button" class="btn" data-act="send">Переслать</button>' +
        (d.kind === 'video' ? '  <button type="button" class="btn plain" data-act="frame">Новый кадр</button>' : '') +
        '  <button type="button" class="btn plain" data-act="back">К источнику</button>' +
        '</div>';
      byId('previewModal').classList.add('open');
      sheet.querySelector('[data-close]').onclick = closePreview;
      sheet.querySelector('[data-act="edit"]').onclick = function () { closePreview(); openEditor(d.id); };
      sheet.querySelector('[data-act="send"]').onclick = function () { closePreview(); state.selected = new Set([d.id]); openForward(); };
      var back = sheet.querySelector('[data-act="back"]'); if (back) back.onclick = function () { closePreview(); navigateToSource(d.source && d.source.channel_id); };
      var fr = sheet.querySelector('[data-act="frame"]'); if (fr) fr.onclick = function () { fr.disabled = true; fr.textContent = 'Генерация…'; api('/api/posts/' + d.id + '/regenerate-frame', 'POST').then(function (r) { toast('Кадр обновлён'); openPreview(d.id); }).catch(function (e) { toast(e.message, 'error'); fr.disabled = false; fr.textContent = 'Новый кадр'; }); };
    }).catch(function (e) { toast('Ошибка: ' + e.message, 'error'); });
  }
  function kindIcon(k) { return KIND_ICON[k] || '▪️'; }
  function closePreview() { byId('previewModal').classList.remove('open'); }

  // -- editor ----------------------------------------------------------------
  function openEditor(postId) {
    api('/api/posts/' + postId).then(function (d) {
      var original = d.rendered_caption.text;
      var caption = d.caption || original;
      var sheet = byId('editorSheet');
      sheet.innerHTML =
        '<div class="theader"><h3>Описание</h3><button type="button" class="x" data-close aria-label="Закрыть">✕</button></div>' +
        '<textarea id="edText" aria-label="Текст описания">' + esc(caption) + '</textarea>' +
        '<div class="emode">' +
        '  <button type="button" class="btn" data-mode="replace">Заменить</button>' +
        '  <button type="button" class="btn" data-mode="original">Оригинал</button>' +
        '  <button type="button" class="btn" data-mode="tpl">Маска</button>' +
        '</div>' +
        '<div class="wlimit" id="edLimit"></div>' +
        '<div class="previewbox"><span>Предпросмотр (будет отправлено):</span><div class="pv" id="edPreview"></div></div>' +
        '<div class="pactions" style="margin-top:14px">' +
        '  <button type="button" class="btn" id="edSave">Сохранить</button>' +
        '  <button type="button" class="btn plain" id="edCancel">Отмена</button>' +
        '</div>';
      byId('editorModal').classList.add('open');
      var textarea = byId('edText'), mode = 'replace';
      function compute() {
        var text = textarea.value;
        var rendered = applyTemplate(text, d);
        byId('edPreview').textContent = rendered || '—';
        var over = rendered.length > 4096;
        byId('edLimit').textContent = rendered.length + ' / 4096 символов';
        byId('edLimit').classList.toggle('over', over);
        return { rendered: rendered, over: over };
      }
      textarea.addEventListener('input', compute);
      function setMode(m) { mode = m;
        if (m === 'original') textarea.value = original;
        compute();
        sheet.querySelectorAll('[data-mode]').forEach(function (b) { b.classList.toggle('plain', b.getAttribute('data-mode') !== mode); }); }
      sheet.querySelectorAll('[data-mode]').forEach(function (b) { b.onclick = function () { setMode(b.getAttribute('data-mode')); }; });
      byId('edSave').onclick = function () {
        var r = compute(); if (r.over) { toast('Текст длиннее 4096', 'error'); return; }
        api('/api/posts/' + d.id + '/caption', 'PUT', { caption: textarea.value, mode: mode === 'tpl' ? 'replace' : (mode === 'original' ? 'original' : 'replace') })
          .then(function () { toast('Сохранено'); closeEditor(); if (state.sourceId) refreshPosts(); })
          .catch(function (e) { toast(e.message, 'error'); });
      };
      byId('edCancel').onclick = closeEditor;
      sheet.querySelector('[data-close]').onclick = closeEditor;
      setMode('replace');
    }).catch(function (e) { toast('Ошибка: ' + e.message, 'error'); });
  }
  // minimal template var substitution (subset of server-side vars) for live preview
  function applyTemplate(text, d) {
    var s = text || '';
    var map = { '{{TITLE}}': (d.source && d.source.title) || '', '{{USERNAME}}': (d.source && d.source.username) || '',
      '{{DATE}}': '', '{{TIME}}': '', '{{CATEGORY}}': '', '{{ORIG_CAPTION}}': d.caption || '' };
    Object.keys(map).forEach(function (k) { s = s.split(k).join(map[k]); });
    return s;
  }
  function closeEditor() { byId('editorModal').classList.remove('open'); }

  // -- forward (send selected to a channel) ----------------------------------
  function openForward() {
    var body = byId('forwardBody');
    body.innerHTML = '<p style="font-size:13px;color:var(--hint)">' + state.selected.size + ' пост(ов) выбрано. Выберите канал и режим:</p>' +
      '<select id="fwdDest" aria-label="Канал"></select>' +
      '<div class="emode" style="margin-top:10px">' +
      '  <label style="font-size:13px;display:flex;align-items:center;gap:6px;min-height:44px"><input type="checkbox" id="fwdUseCaption" checked> Описания из поста</label>' +
      '</div>' +
      '<div class="pactions" style="margin-top:14px"><button type="button" class="btn" id="fwdGo">Переслать</button><button type="button" class="btn plain" id="fwdCancel">Отмена</button></div>';
    byId('forwardModal').classList.add('open');
    // populate channels from sources (kind=channel)
    var dest = byId('fwdDest');
    (window.S && S.sources || []).forEach(function (s) {
      if (s.kind === 'channel') { var o = document.createElement('option'); o.value = s.id; o.textContent = s.title + ' (ID ' + s.id + ')'; dest.appendChild(o); }
    });
    byId('fwdCancel').onclick = closeForward;
    byId('fwdGo').onclick = function () {
      var destId = Number(byId('fwdDest').value);
      if (!destId) { toast('Выберите канал', 'error'); return; }
      byId('fwdGo').disabled = true;
      toast('Пересылка ' + state.selected.size + ' пост(ов)…');
      // forward each selected post to the destination channel via the API.
      var ids = Array.from(state.selected);
      var done = 0, failed = 0;
      (function next(i) {
        if (i >= ids.length) { byId('fwdGo').disabled = false; closeForward(); state.selected = new Set();
          if (state.sourceId) refreshPosts();
          toast(failed ? 'Готово: ' + (ids.length - failed) + ' ок, ' + failed + ' ошиб.' : 'Переслано ' + ids.length);
          return; }
        api('/api/forward-post', 'POST', { post_id: ids[i], dest_channel: destId, use_post_caption: byId('fwdUseCaption').checked })
          .then(function () { done++; }).catch(function (e) { failed++; console.warn('forward', e.message); })
          .then(function () { next(i + 1); });
      })(0);
    };
  }
  function closeForward() { byId('forwardModal').classList.remove('open'); }

  // -- cross-navigation: source -> posts, post -> source ---------------------
  function navigateToSource(sourceId) {
    // switch to the Sources tab and select this source
    if (window.TG_APP && TG_APP.show) { try { TG_APP.show('srcs'); } catch (e) {} }
    var tab = byId('tab-srcs'); if (tab) tab.click();
    // mark the source selected (best-effort via the app's state)
    try {
      if (window.state && window.state.selected) { window.state.selected = new Set([sourceId]); if (window.render) render(); }
    } catch (e) {}
    var srcEl = document.querySelector('.src select[data-assign="' + sourceId + '"]');
    if (srcEl) srcEl.closest('.src').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  // -- accounts section ------------------------------------------------------
  function loadAccounts() {
    var box = byId('accList'); if (!box) return;
    api('/api/accounts').then(function (j) {
      if (byId('accInfo')) byId('accInfo').textContent = j.accounts.length + ' аккаунт(ов)';
      box.innerHTML = '';
      j.accounts.forEach(function (a) {
        var ini = (a.username || a.title || '•').replace('@', '').charAt(0).toUpperCase();
        var node = el(
          '<div class="account" data-acc="' + a.id + '">' +
          '  <div class="aic">' + esc(ini) + '</div>' +
          '  <div class="ainfo"><b>' + esc(a.title) + (a.is_primary ? ' · основной' : '') + '</b>' +
          '    <span>' + esc(a.username || 'нет юзернейма') + ' · ID ' + a.tg_id + ' · источников: ' + a.source_count + (a.status !== 'active' ? ' · ' + a.status : '') + '</span></div>' +
          '  <div class="aacts">' +
          (a.is_primary ? '' : '<button type="button" class="btn plain" data-act="toggle">' + (a.status === 'active' ? 'Пауза' : 'Вкл') + '</button>' +
          '<button type="button" class="btn" data-act="remove" style="background:var(--dest);color:#fff">Удалить</button>') +
          '  </div></div>');
        var t = node.querySelector('[data-act="toggle"]');
        if (t) t.onclick = function () { api('/api/accounts/' + a.id + '/' + (a.status === 'active' ? 'disable' : 'enable'), 'POST').then(loadAccounts).catch(function (e) { toast(e.message, 'error'); }); };
        var rm = node.querySelector('[data-act="remove"]');
        if (rm) rm.onclick = function () { if (confirm('Удалить аккаунт и переназначить его источники на основной?')) api('/api/accounts/' + a.id + '/remove', 'POST').then(loadAccounts).catch(function (e) { toast(e.message, 'error'); }); };
        box.appendChild(node);
      });
    }).catch(function (e) { box.innerHTML = '<div style="padding:16px;color:var(--hint)">' + esc(e.message) + '</div>'; });
  }
  function addAccount() {
    var uname = prompt('Юзернейм или @username нового аккаунта (или ID):');
    if (uname == null) return;
    api('/api/accounts', 'POST', { username: uname.trim() }).then(function () { toast('Аккаунт добавлен'); loadAccounts(); })
      .catch(function (e) { toast(e.message, 'error'); });
  }

  // -- auth gate -------------------------------------------------------------
  var authChecked = false;
  function checkAuth() {
    if (authChecked) return Promise.resolve(true);
    return api('/api/auth/status').then(function (st) {
      authChecked = true;
      if (!st.password_configured) return true;       // open access (no password)
      if (st.authenticated) return true;
      showAuthScreen(st.locked, st.lockout_remaining);
      return false;
    }).catch(function (e) { authChecked = true; return true; /* no auth wired -> open */ });
  }
  function showAuthScreen(locked, remaining) {
    var scr = byId('authScreen'); if (!scr) return;
    scr.classList.add('show');
    byId('authSubmit').disabled = locked;
    if (locked && byId('authLock')) byId('authLock').textContent = 'Слишком много попыток. Повторите через ' + Math.ceil(remaining / 60) + ' мин.';
    if (byId('authErr')) byId('authErr').textContent = '';
    byId('authPwd').focus();
  }
  function submitAuth() {
    var pwd = byId('authPwd').value;
    var btn = byId('authSubmit'); btn.disabled = true;
    api('/api/auth/verify', 'POST', { password: pwd }).then(function (r) {
      if (r.ok) { byId('authScreen').classList.remove('show'); byId('authPwd').value = ''; toast('Доступ выдан'); }
      else if (r.status === 'locked') { showAuthScreen(true, r.lockout_remaining); }
      else { byId('authErr').textContent = 'Неверный пароль (' + r.remaining + ' попыток)'; }
    }).catch(function (e) { byId('authErr').textContent = e.message; btn.disabled = false; });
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

  // -- public API ------------------------------------------------------------
  window.tgvPosts = {
    openPosts: openPosts, refreshPosts: refreshPosts, openPreview: openPreview,
    openEditor: openEditor, navigateToSource: navigateToSource, loadAccounts: loadAccounts,
    checkAuth: checkAuth, addAccount: addAccount,
  };

  // -- boot ------------------------------------------------------------------
  function boot() {
    // forward bar (floating) — created dynamically
    var bar = el('<div id="forwardBar" class="bulkbar" style="display:none"><span class="cnt" id="forwardCount">0</span><button type="button" class="btn" id="fwdOpen">Переслать</button><button type="button" class="btn plain" id="fwdClear">Снять</button></div>');
    document.body.appendChild(bar);
    if (byId('fwdOpen')) byId('fwdOpen').onclick = openForward;
    if (byId('fwdClear')) byId('fwdClear').onclick = function () { state.selected = new Set(); document.querySelectorAll('[data-pcheck]').forEach(function (c) { c.textContent = ''; c.classList.remove('on'); }); updateForwardBar(); };
    // modal close on backdrop click
    ['previewModal', 'editorModal', 'postsModal', 'forwardModal'].forEach(function (id) {
      var m = byId(id); if (m) m.addEventListener('click', function (e) { if (e.target === m) m.classList.remove('open'); });
    });
    if (byId('postsClose')) byId('postsClose').onclick = function () { byId('postsModal').classList.remove('open'); };
    if (byId('forwardClose')) byId('forwardClose').onclick = closeForward;
    // accounts tab wiring
    var tabAcc = byId('tab-accounts');
    if (tabAcc) tabAcc.addEventListener('click', function () { loadAccounts(); });
    if (byId('btnAddAccount')) byId('btnAddAccount').addEventListener('click', addAccount);
    // auth
    if (byId('authSubmit')) byId('authSubmit').addEventListener('click', submitAuth);
    if (byId('authPwd')) byId('authPwd').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitAuth(); });
    // wire the source "посты" button into cards as they render
    watchSourceList();
    // run the auth gate once, then allow the app to proceed
    checkAuth();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
