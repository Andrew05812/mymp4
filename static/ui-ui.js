'use strict';

(function () {
  var UI = {};

  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function calm() {
    try {
      return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    } catch (e) {
      return false;
    }
  }

  function buzz(kind) {
    try {
      var wa = window.Telegram && window.Telegram.WebApp;
      if (!wa || !wa.HapticFeedback) return;
      if (kind === 'error') wa.HapticFeedback.notificationOccurred('error');
      else if (kind === 'success') wa.HapticFeedback.notificationOccurred('success');
      else wa.HapticFeedback.impactOccurred('light');
    } catch (e) {}
  }
  UI.buzz = buzz;

  function toast(text, kind) {
    var t = document.getElementById('toast');
    if (!t) {
      t = mk('div', 'toast');
      t.id = 'toast';
      document.body.appendChild(t);
    }
    t.textContent = text;
    t.className = 'toast show' + (kind ? ' ' + kind : '');
    t.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    t.setAttribute('aria-live', 'polite');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () {
      t.className = 'toast';
      t.removeAttribute('role');
    }, 2400);
    buzz(kind === 'error' ? 'error' : 'light');
  }
  UI.toast = toast;

  function skeleton(n) {
    var h = '';
    for (var i = 0; i < (n || 4); i++) {
      h += '<div class="tgv-skel" aria-hidden="true">' +
        '<i class="tgv-a"></i><i class="tgv-a"></i>' +
        '<div class="tgv-skel-lines"><i class="tgv-b"></i><i class="tgv-c"></i></div></div>';
    }
    return h;
  }
  UI.skeleton = skeleton;

  function stateBox(o) {
    o = o || {};
    var w = mk('div', 'tgv-state');
    w.dataset.testid = o.testid || 'state-box';
    if (o.icon) w.appendChild(mk('span', 'tgv-ico', o.icon));
    if (o.title) w.appendChild(mk('b', null, o.title));
    if (o.text) w.appendChild(mk('p', null, o.text));
    if (o.label && o.onAction) {
      var b = mk('button', 'ghost', o.label);
      b.type = 'button';
      b.dataset.testid = 'state-action';
      b.addEventListener('click', o.onAction);
      w.appendChild(b);
    }
    return w;
  }
  UI.stateBox = stateBox;

  // ---- bottom sheet -----------------------------------------------------
  function sheet(opts) {
    var back = mk('div', 'tgv-backdrop' + (opts.center ? ' tgv-center' : ''));
    var box = mk('div', 'tgv-sheet');
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.dataset.testid = opts.testid || 'sheet';

    var top = mk('div', 'tgv-sheet-h');
    top.appendChild(mk('b', null, opts.title || ''));
    var closeBtn = mk('button', 'tgv-sheet-x', '\u00d7');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', '\u0417\u0430\u043a\u0440\u044b\u0442\u044c');
    closeBtn.dataset.testid = 'sheet-close';
    top.appendChild(closeBtn);
    box.appendChild(top);

    if (opts.description) box.appendChild(mk('div', 'tgv-sheet-d', opts.description));
    var body = mk('div', 'tgv-sheet-body');
    var foot = mk('div', 'tgv-sheet-f');
    box.appendChild(body);
    box.appendChild(foot);
    back.appendChild(box);
    document.body.appendChild(back);
    return { back: back, box: box, body: body, foot: foot, closeBtn: closeBtn };
  }

  // ---- confirm / form / pick -------------------------------------------
  var dialogsOpen = 0;

  function openDialog(o, build) {
    // Never stack dialogs: a second request while one is open (e.g. a fast
    // double-tap on a card action) resolves as "dismissed" instead of
    // leaving a second sheet behind the first one.
    if (dialogsOpen > 0) {
      return Promise.resolve(null);
    }
    dialogsOpen++;
    var d = sheet(o);
    var resolveFn = null;
    var done = false;
    var prev = document.activeElement;
    var prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    function settle(v) {
      if (done) return;
      done = true;
      dialogsOpen = Math.max(0, dialogsOpen - 1);
      d.back.classList.remove('tgv-open');
      var remove = function () {
        if (d.back.parentNode) d.back.parentNode.removeChild(d.back);
        document.body.style.overflow = prevOverflow || '';
        if (prev && prev.focus) { try { prev.focus(); } catch (e) {} }
      };
      if (calm()) remove(); else setTimeout(remove, 190);
      document.removeEventListener('keydown', onKey);
      resolveFn(v);
    }

    function bail() { settle(null); }
    d.closeBtn.addEventListener('click', bail);
    d.back.addEventListener('click', function (ev) {
      if (ev.target === d.back && !o.sticky) bail();
    });
    var onKey = function (ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); bail(); }
      if (ev.key === 'Tab') {
        var items = d.box.querySelectorAll(
          'button,input,select,textarea,[href],[tabindex]:not([tabindex="-1"])');
        if (!items.length) return;
        var first = items[0];
        var last = items[items.length - 1];
        if (ev.shiftKey && document.activeElement === first) {
          ev.preventDefault(); last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault(); first.focus();
        }
      }
    };
    document.addEventListener('keydown', onKey);

    build(d, settle);
    requestAnimationFrame(function () { d.back.classList.add('tgv-open'); });
    return new Promise(function (res) { resolveFn = res; });
  }

  function row2(a, b) {
    var r = mk('div', 'tgv-row');
    r.appendChild(a);
    r.appendChild(b);
    return r;
  }

  function confirmDialog(o) {
    o = typeof o === 'string' ? { message: o } : (o || {});
    return openDialog({ title: o.title || 'Подтверждение', center: true,
                         description: o.message || '', testid: 'confirm',
                         sticky: o.sticky }, function (d, settle) {
      var no = mk('button', 'ghost', o.cancelLabel || 'Отмена');
      no.type = 'button';
      no.dataset.testid = 'confirm-no';
      var yes = mk('button', o.danger ? 'danger' : '', o.confirmLabel || 'Да');
      yes.type = 'button';
      yes.dataset.testid = 'confirm-yes';
      no.addEventListener('click', function () { settle(false); });
      yes.addEventListener('click', function () { settle(true); });
      d.foot.appendChild(row2(no, yes));
      setTimeout(function () { yes.focus(); }, 90);
    });
  }
  UI.confirm = confirmDialog;

  function field(spec) {
    var w = mk('div', 'tgv-field');
    w.dataset.field = spec.name;
    var id = 'f-' + spec.name + '-' + Math.random().toString(36).slice(2, 7);
    var lab = mk('label', null, spec.label || spec.name);
    lab.setAttribute('for', id);
    var input;
    if (spec.type === 'select') {
      input = mk('select');
      (spec.options || []).forEach(function (o) {
        var op = mk('option', null, o.label);
        op.value = String(o.value);
        input.appendChild(op);
      });
    } else {
      input = mk('input');
      input.type = spec.type === 'number' ? 'number' : 'text';
      if (spec.type === 'number') {
        input.inputMode = 'numeric';
        if (spec.min != null) input.min = String(spec.min);
        if (spec.max != null) input.max = String(spec.max);
      }
    }
    input.id = id;
    input.value = spec.value != null ? String(spec.value) : '';
    if (spec.placeholder) input.placeholder = spec.placeholder;
    w.appendChild(lab);
    w.appendChild(input);
    if (spec.help) w.appendChild(mk('div', 'tgv-help', spec.help));
    w.appendChild(mk('div', 'tgv-err'));
    w.input = input;
    return w;
  }

  function formDialog(o) {
    return openDialog({ title: o.title || '', description: o.description || '',
                        center: true, testid: o.testid || 'form', sticky: true },
      function (d, settle) {
        var fields = {};
        (o.fields || []).forEach(function (spec) {
          var f = field(spec);
          fields[spec.name] = f;
          d.body.appendChild(f);
        });
        var no = mk('button', 'ghost', o.cancelLabel || 'Отмена');
        no.type = 'button';
        no.dataset.testid = 'form-cancel';
        var yes = mk('button', null, o.submitLabel || 'Сохранить');
        yes.type = 'button';
        yes.dataset.testid = 'form-submit';
        no.addEventListener('click', function () { settle(null); });
        yes.addEventListener('click', function () {
          var out = {};
          Object.keys(fields).forEach(function (k) { out[k] = fields[k].input.value; });
          var errs = o.validate ? o.validate(out) : null;
          if (errs) {
            Object.keys(fields).forEach(function (k) {
              fields[k].classList.toggle('tgv-invalid', !!errs[k]);
              var e = fields[k].querySelector('.tgv-err');
              if (e) e.textContent = errs[k] || '';
            });
            buzz('error');
            return;
          }
          settle(out);
        });
        d.body.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' && !ev.shiftKey && ev.target && ev.target.tagName === 'INPUT') {
            ev.preventDefault();
            yes.click();
          }
        });
        d.foot.appendChild(row2(no, yes));
        setTimeout(function () {
          var first = d.box.querySelector('input,select');
          if (first) first.focus();
        }, 90);
      });
  }
  UI.form = formDialog;

  function pickDialog(o) {
    return openDialog({ title: o.title || 'Выбор', description: o.description || '',
                        center: true, testid: 'pick' },
      function (d, settle) {
        var list = mk('div', 'tgv-picklist');
        (o.options || []).forEach(function (op) {
          var b = mk('button', 'ghost tgv-pickrow');
          b.type = 'button';
          b.appendChild(mk('span', 'tgv-pick-t', op.label));
          if (op.meta) b.appendChild(mk('span', 'tgv-pick-m', op.meta));
          b.addEventListener('click', function () { settle(op.value); });
          list.appendChild(b);
        });
        if (!list.children.length) list.appendChild(mk('div', 'empty', 'Нет вариантов'));
        d.body.appendChild(list);
        var no = mk('button', 'ghost', o.cancelLabel || 'Отмена');
        no.type = 'button';
        no.dataset.testid = 'pick-cancel';
        no.addEventListener('click', function () { settle(null); });
        d.foot.appendChild(no);
      });
  }
  UI.pick = pickDialog;

  window.tgvUI = UI;
})();
