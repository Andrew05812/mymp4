"""3.14.1 §3 — post editor & Telegram entities acceptance.

Covers:
1. `entities_for_send` — the passthrough guard (exact text match only,
   offset validation, edited/templated/truncated captions -> plain text);
2. `_forward_custom` API behaviour via the real app + fake Telethon client:
   unedited text/video posts pass the source entities through, EDITED
   captions go as literal plain text (no entities, parse_mode=None so
   Telegram never re-parses user markup);
3. the editor length counter counts CODE POINTS (emoji = 1), matching the
   server's truncation unit (JS .length over-counts surrogate pairs);
4. preview == send text is unchanged by the entities work (the passthrough
   only adds visual formatting on the Telegram side, never changes text).
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import ops as opsmod
from app.core import post_render
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue
from app.core import auth as authmod
from app.api import build_app

BOT = "123456:TEST-token-for-unit-tests-abcdef"
OWNER = 424242


def init_data_for(uid: int = OWNER) -> str:
    import hashlib
    import hmac
    payload = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid})}
    data = sorted(payload.items())
    dc = "\n".join(f"{k}={v}" for k, v in data)
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    token = hmac.new(secret, dc.encode(), hashlib.sha256).hexdigest()
    return "&".join(f"{k}={v}" for k, v in [*data, ("hash", token)])


def H(uid=None):
    return {"X-Init-Data": init_data_for(uid or OWNER)}


# ---------------------------------------------------------------- part 1: unit
class _Ent:
    def __init__(self, offset, length):
        self.offset = offset
        self.length = length


def test_entities_passthrough_only_on_exact_match():
    ents = [_Ent(0, 5), _Ent(6, 4)]
    assert post_render.entities_for_send("Hello world", ents, "Hello world") == ents
    # edited -> None
    assert post_render.entities_for_send("Hello world", ents, "Hello WORLD") is None
    # truncated (head-trim shifts offsets) -> None
    assert post_render.entities_for_send("Hello world", ents, "lo world") is None
    # whitespace-normalised (offsets would shift) -> None
    assert post_render.entities_for_send("\nHello world", ents, "Hello world") is None


def test_entities_none_cases():
    assert post_render.entities_for_send(None, None, "x") is None
    assert post_render.entities_for_send("x", [], "x") is None
    assert post_render.entities_for_send("x", None, "x") is None


def test_entities_invalid_offsets_rejected():
    bad = [_Ent(0, 999)]          # runs past the end
    assert post_render.entities_for_send("x", bad, "x") is None
    neg = [_Ent(-1, 2)]
    assert post_render.entities_for_send("x", neg, "x") is None
    zero = [_Ent(0, 0)]
    assert post_render.entities_for_send("x", zero, "x") is None
    weird = ["not-an-entity"]
    assert post_render.entities_for_send("x", weird, "x") is None


def test_entities_utf8_emoji_offsets_ok():
    # 3.14.2 CORRECTION: Telegram/Telethon entity offsets are UTF-16 code
    # units, NOT Python code points. For "Привет 🌍 мир" the emoji occupies
    # units 7-8, so the REAL entities are: "Привет" (0,6), emoji (7,2),
    # "мир" (10,3) — utf16 total 13. The old 3.14.1 expectation used code-
    # point indexes (9,3) and a half-emoji (7,1); both are now rejected and
    # the real UTF-16 set is accepted. Full matrix: test_entities_utf16_3142.
    text = "Привет 🌍 мир"
    real = [_Ent(0, 6), _Ent(7, 2), _Ent(10, 3)]
    assert post_render.entities_for_send(text, real, text) == real
    assert post_render.entities_for_send(text, [_Ent(7, 1)], text) is None  # half emoji


# ------------------------------------------------------- part 2: API level
class _EntMsg:
    """Telethon-like message with text + entities."""
    def __init__(self, mid, text=None, caption=None, entities=None, media=None):
        self.id = mid
        self.message = text
        self.text = text
        self.caption = caption
        self.entities = entities
        self.media = media if media is not None else object()
        self.video = 1 if media is not None else None


class _Client2:
    def __init__(self, messages):
        self.messages = {m.id: m for m in messages}
        self.sends = []

    def is_connected(self):
        return True

    async def get_entity(self, ref):
        class P:
            pass
        p = P()
        p.ref = ref
        return p

    async def get_messages(self, peer, ids):
        if isinstance(ids, int):
            ids = [ids]
        return [self.messages.get(i) for i in ids]

    async def get_message(self, peer, msg_id):
        return self.messages.get(msg_id)

    async def send_file(self, chat, media, *, caption, reply_to=None, **kw):
        self.sends.append({"op": "file", "caption": caption,
                           "parse_mode": kw.get("parse_mode", "UNSET"),
                           "formatting_entities": kw.get("formatting_entities"),
                           "reply_to": reply_to})

        class R:
            id = 900
        return R()

    async def send_message(self, chat, text, *, reply_to=None, **kw):
        self.sends.append({"op": "message", "text": text,
                           "parse_mode": kw.get("parse_mode", "UNSET"),
                           "formatting_entities": kw.get("formatting_entities"),
                           "reply_to": reply_to})

        class R:
            id = 901
        return R()


class _M2:
    def __init__(self, kind="text", caption="orig caption", entities=None):
        self.video = 1 if kind == "video" else None
        self.photo = 1 if kind == "photo" else None
        self.gif = False
        self.video_note = None
        self.document = None
        self.animation = None
        self.text = caption
        self.entities = entities


def _env2(tmp_path, tg_messages=()):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    posts = PostStore(conn)
    from app.core.accounts import AccountStore
    access = Access(conn)
    account_store = AccountStore(conn)
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                max_age_seconds=3600)
    tg = _Client2(tg_messages)
    app = build_app(database=db, auth=auth, tg_client=tg, events=el,
                    queue=queue, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None,
                    post_store=posts, access=access,
                    account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False,
                    target_chat=-999)
    return {"db": db, "conn": conn, "posts": posts, "tg": tg,
            "client": TestClient(app)}


def _fwd(env, post_id, mode="custom", dup=False):
    return env["client"].post(
        "/api/forward-post",
        json={"post_id": post_id, "dest_channel": 777, "mode": mode,
              "allow_duplicate": dup},
        headers=H())


def test_unedited_text_caption_passes_entities(tmp_path):
    ents = [_Ent(0, 4)]  # "orig" bold
    msg = _EntMsg(5001, text="orig caption", entities=ents)
    env = _env2(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=5001,
                                    message=_M2("text", "orig caption"))
    r = _fwd(env, p.id)
    assert r.status_code == 200, r.text
    s = env["tg"].sends[-1]
    assert s["op"] == "message"
    assert s["text"] == "orig caption"
    assert s["parse_mode"] is None
    assert s["formatting_entities"] == ents


def test_edited_caption_sent_as_safe_html_with_clickable_links(tmp_path):
    """3.15.6 (owner, 3rd re-file «ссылки всё не кликабельны»): the forward
    path used to send edited/explicit captions as PLAIN text — invite and
    t.me links arrived without entities. Now the fallback is the same safe
    HTML conversion every other send path uses («превью == отправка»): a
    markdown link becomes a real hyperlink, markup stays escaped."""
    ents = [_Ent(0, 4)]
    msg = _EntMsg(5001, text="orig caption", entities=ents)
    env = _env2(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=5001,
                                    message=_M2("text", "orig caption"))
    # user edits the caption (explicit) -> NO source-entity passthrough…
    r = env["client"].put(f"/api/posts/{p.id}/caption",
                          json={"caption": "моё *редактирование*", "mode": "replace"},
                          headers=H())
    assert r.status_code == 200, r.text
    r2 = _fwd(env, p.id)
    assert r2.status_code == 200, r2.text
    s = env["tg"].sends[-1]
    # single *…* is Telegram italic -> converted, still safe HTML
    assert s["text"] == "моё <i>редактирование</i>"
    assert s["parse_mode"] == "HTML"
    assert s["formatting_entities"] is None
    # …and a link in an edited caption becomes a REAL clickable hyperlink
    r = env["client"].put(f"/api/posts/{p.id}/caption",
                          json={"caption": "заходи [тут](https://t.me/+abc123)",
                                "mode": "replace"},
                          headers=H())
    assert r.status_code == 200, r.text
    r2 = _fwd(env, p.id, dup=True)
    assert r2.status_code == 200, r2.text
    s = env["tg"].sends[-1]
    assert 'href="https://t.me/+abc123"' in s["text"]
    assert s["parse_mode"] == "HTML"
    # injection stays impossible: raw markup is escaped, never passed through
    r = env["client"].put(f"/api/posts/{p.id}/caption",
                          json={"caption": "<b>inj</b> <a href=x>z</a>",
                                "mode": "replace"},
                          headers=H())
    assert r.status_code == 200, r.text
    r2 = _fwd(env, p.id, dup=True)
    assert r2.status_code == 200, r2.text
    s = env["tg"].sends[-1]
    assert "<b>" not in s["text"] and "&lt;b&gt;" in s["text"]
    assert s["parse_mode"] == "HTML"


def test_video_unedited_passes_entities(tmp_path):
    ents = [_Ent(0, 4)]
    msg = _EntMsg(5002, caption="orig caption", entities=ents)
    env = _env2(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=5002,
                                    message=_M2("video", "orig caption"))
    r = _fwd(env, p.id)
    assert r.status_code == 200, r.text
    s = env["tg"].sends[-1]
    assert s["op"] == "file"
    assert s["formatting_entities"] == ents
    assert s["parse_mode"] is None


def test_template_mode_never_passes_entities(tmp_path):
    """A template shifts/extends the text -> passthrough must be off."""
    ents = [_Ent(0, 4)]
    msg = _EntMsg(5003, caption="orig caption", entities=ents)
    env = _env2(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=5003,
                                    message=_M2("video", "orig caption"))
    r = env["client"].put(
        f"/api/posts/{p.id}/caption",
        json={"caption": "{source_title}: {original_caption}", "mode": "replace",
              "template": "{source_title}: {original_caption}"}, headers=H())
    assert r.status_code == 200, r.text
    r2 = _fwd(env, p.id)
    assert r2.status_code == 200, r2.text
    s = env["tg"].sends[-1]
    assert s["formatting_entities"] is None
    # preview==send: what the API rendered is exactly what was sent
    pv = env["client"].get(f"/api/posts/{p.id}", headers=H()).json()
    assert pv["rendered_caption"]["text"] == s["caption"]


def test_entity_resolution_failure_degrades_to_plain(tmp_path, monkeypatch):
    """Deleted sources are refused upfront (410, the honest contract). If the
    source vanishes BETWEEN that check and the in-_forward_custom entity
    resolution (a race), the send must still succeed as plain text."""
    ents = [_Ent(0, 4)]
    msg = _EntMsg(5010, text="orig caption", entities=ents)
    env = _env2(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=5010,
                                    message=_M2("text", "orig caption"))
    calls = {"n": 0}

    async def flaky(client, peer, msg_id):
        # the endpoint's up-front check resolves via _resolve_media (not this
        # helper), so EVERY _get_single_message call here is the
        # in-_forward_custom entity resolution — make it fail (the race).
        raise ConnectionError("source vanished (race)")

    monkeypatch.setattr(opsmod, "_get_single_message", flaky)
    r = _fwd(env, p.id)
    assert r.status_code == 200, r.text
    s = env["tg"].sends[-1]
    assert s["text"] == "orig caption"
    assert s["formatting_entities"] is None  # degraded to plain, not an error


# ------------------------------------------------- part 3: editor counter unit
def test_editor_counter_counts_code_points():
    """The editor UI counter must count CODE POINTS like the server (an
    emoji is 1), not UTF-16 units (where an emoji is 2). This mirrors the
    JS `Array.from(text).length` in openEditor.compute()."""
    # 1) static: the editor counter must use Array.from (code points)
    js_src = (Path(__file__).resolve().parents[1] / "static" / "ui-posts.js").read_text(
        encoding="utf-8")
    assert "Array.from(rendered).length" in js_src, (
        "editor counter must count code points (Array.from), not UTF-16 .length")
    # 2) semantic: python str length (code points) — the server's unit
    text = "\U0001f30d мир"
    assert len(text) == 5  # emoji=1 code point + space + 3 cyrillic
    # 3) optional runtime proof when node exists (Linux image has no node)
    import shutil
    import subprocess
    if shutil.which("node"):
        js = ("const t = '\U0001f30d \u043c\u0438\u0440'; "
              "console.log(Array.from(t).length, t.length)")
        out = subprocess.run(["node", "-e", js], capture_output=True,
                             text=True, timeout=30)
        if out.returncode == 0:
            codepoints, utf16 = out.stdout.split()
            assert codepoints == str(len(text))
            assert int(utf16) > int(codepoints), \
                "the old UTF-16 counter over-counts"