"""Telegram WebApp bridge mock and page metrics for the Mini App QA harness.

Injected before the application scripts so the frontend talks to a real
window.Telegram.WebApp object. Records SDK calls in window.__tgCalls and
paints the Telegram theme CSS variables."""
from __future__ import annotations

import json

THEMES = {
    "light": {
        "scheme": "light",
        "bg": "#ffffff", "txt": "#16181c", "hint": "#707579",
        "sec": "#f1f2f5", "btn": "#2f7fd3", "btnt": "#ffffff",
        "accent": "#2f7fd3", "dest": "#d93025",
    },
    "dark": {
        "scheme": "dark",
        "bg": "#17212b", "txt": "#eef2f6", "hint": "#8d9aa8",
        "sec": "#202b36", "btn": "#4d9be6", "btnt": "#ffffff",
        "accent": "#6ab3f3", "dest": "#ff6b6b",
    },
}

VIEWPORTS = [
    ("320x568-small", 320, 568),
    ("360x640-android", 360, 640),
    ("390x844-iphone14", 390, 844),
    ("430x932-iphone-max", 430, 932),
    ("768x1024-tablet", 768, 1024),
    ("1024x768-tablet-land", 1024, 768),
    ("1280x800-desktop", 1280, 800),
    ("1440x900-wide", 1440, 900),
    ("1920x1080-fullhd", 1920, 1080),
]

MOCK_JS = r"""
(() => {
  if (window.__tgMock) return;
  window.__tgMock = true;
  const calls = [];
  const handlers = {};
  const rec = (n) => calls.push(n);
  const theme = __THEME__;
  const webapp = {
    initData: "__INITDATA__",
    initDataUnsafe: {
      user: { id: 424242100, first_name: "QA", last_name: "Fixture",
              username: "qa_fixture", language_code: "ru" },
      auth_date: Math.floor(Date.now() / 1000),
    },
    colorScheme: "__SCHEME__",
    themeParams: theme,
    version: "7.0",
    platform: "android",
    viewportHeight: window.innerHeight,
    viewportStableHeight: window.innerHeight,
    isExpanded: true,
    isClosingConfirmationEnabled: false,
    safeAreaInset: { top: 0, bottom: 0, left: 0, right: 0 },
    contentSafeAreaInset: { top: 0, bottom: 0, left: 0, right: 0 },
    ready: () => rec("ready"),
    expand: () => rec("expand"),
    close: () => rec("close"),
    sendData: () => rec("sendData"),
    onEvent: (e, f) => { (handlers[e] = handlers[e] || []).push(f); },
    offEvent: () => {},
    openTelegramLink: (u) => rec("openTelegramLink:" + u),
    openLink: (u) => rec("openLink:" + u),
    showAlert: (m, cb) => { rec("alert:" + m); if (cb) cb(); },
    showConfirm: (m, cb) => { rec("confirm:" + m); if (cb) cb(true); },
    showPopup: (p, cb) => { rec("popup"); if (cb) cb(); },
    HapticFeedback: {
      impactOccurred: (s) => rec("haptic:" + s),
      notificationOccurred: (s) => rec("notify:" + s),
      selectionChanged: () => rec("select"),
    },
    MainButton: { setText(){}, onClick(){}, hide(){}, show(){}, setParams(){} },
    BackButton: { show(){}, hide(){}, onClick(){} },
  };
  Object.defineProperty(window, "Telegram", {
    value: { WebApp: webapp }, writable: true, configurable: true,
  });
  window.__tgCalls = calls;
  const paint = () => {
    const css = [
      "--tg-theme-bg-color:" + theme.bg_color,
      "--tg-theme-text-color:" + theme.text_color,
      "--tg-theme-hint-color:" + theme.hint_color,
      "--tg-theme-secondary-bg-color:" + theme.secondary_bg_color,
      "--tg-theme-button-color:" + theme.button_color,
      "--tg-theme-button-text-color:" + theme.button_text_color,
      "--tg-theme-accent-text-color:" + (theme.accent_text_color || theme.button_color),
      "--tg-theme-destructive-text-color:" + (theme.destructive_text_color || "#d93025"),
    ].join(";");
    const s = document.createElement("style");
    s.id = "tg-theme-mock";
    s.textContent = ":root{" + css + "}";
    (document.head || document.documentElement).appendChild(s);
  };
  if (document.head) paint(); else document.addEventListener("DOMContentLoaded", paint);
})();
"""

MEASURE_JS = r"""
() => {
  const vw = document.documentElement.clientWidth;
  const vh = window.innerHeight;
  const out = { viewport: vw, scrollWidth: document.documentElement.scrollWidth,
                scrollHeight: document.documentElement.scrollHeight,
                offenders: [], smallTargets: [], overlaps: [], clipped: [],
                lowContrast: [], overflowY: 0 };
  out.overflowY = document.documentElement.scrollHeight - vh;
  const sel = "button, select, input, .src, .card, .stat, .pill, .badge, textarea, a";
  document.querySelectorAll(sel).forEach((el) => {
    if (!el.offsetParent && el.offsetWidth === 0) return;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return;
    const tag = el.tagName.toLowerCase();
    const label = (el.id || el.className || tag) + "|" + (el.textContent || "").trim().slice(0, 24);
    if (r.right > vw + 1 || r.left < -1) {
      out.offenders.push({ label, left: Math.round(r.left), right: Math.round(r.right), vw });
    }
  });
  document.querySelectorAll("button, select, [data-sel]").forEach((el) => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return;
    if (r.width < 34 || r.height < 34) {
      out.smallTargets.push({ label: (el.textContent || el.tagName).trim().slice(0, 18),
                              w: Math.round(r.width), h: Math.round(r.height) });
    }
  });
  document.querySelectorAll(".src").forEach((card) => {
    const body = card.querySelector(".body");
    const act = card.querySelector(".act");
    if (!body || !act) return;
    const b = body.getBoundingClientRect(), a = act.getBoundingClientRect();
    if (a.top < b.bottom - 2) {
      out.overlaps.push({ kind: "card", title: (body.textContent || "").trim().slice(0, 20),
                          bodyBottom: Math.round(b.bottom), actTop: Math.round(a.top) });
    }
  });
  return out;
}
"""


def mock_script(init_data: str, theme: dict, scheme: str) -> str:
    """Materialise MOCK_JS with a concrete initData and Telegram theme."""
    params = {
        "bg_color": theme["bg"],
        "text_color": theme["txt"],
        "hint_color": theme["hint"],
        "secondary_bg_color": theme["sec"],
        "button_color": theme["btn"],
        "button_text_color": theme["btnt"],
        "accent_text_color": theme["accent"],
        "destructive_text_color": theme["dest"],
    }
    js = MOCK_JS.replace("__THEME__", json.dumps(params))
    js = js.replace("__SCHEME__", scheme)
    js = js.replace("__INITDATA__", init_data)
    return js


def theme_params(theme_name: str = "light") -> dict:
    """Telegram ``themeParams`` payload for a named theme."""
    t = THEMES.get(theme_name, THEMES["light"])
    return {
        "bg_color": t["bg"],
        "text_color": t["txt"],
        "hint_color": t["hint"],
        "secondary_bg_color": t["sec"],
        "button_color": t["btn"],
        "button_text_color": t["btnt"],
        "accent_text_color": t["accent"],
        "destructive_text_color": t["dest"],
    }


def mock_js(theme_name: str = "light", initdata: str = "") -> str:
    """Return the bridge script for a named theme and a concrete initData."""
    js = MOCK_JS.replace("__THEME__", json.dumps(theme_params(theme_name)))
    js = js.replace("__SCHEME__", THEMES.get(theme_name, THEMES["light"])["scheme"])
    return js.replace("__INITDATA__", initdata)
