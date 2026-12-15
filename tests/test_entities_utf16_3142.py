"""3.14.2 P1 — Telegram entities are UTF-16 code units, NOT code points.

Defect reproduced & fixed here (app/core/post_render.py::entities_for_send):
3.14.1 validated `o + ln > len(original_text)` — Python len() counts CODE
POINTS, while Telegram MessageEntity offsets/lengths (and Telethon, which
mirrors the TL layer) are UTF-16 code units. Consequences on 3.14.1:

  * "Привет 🌍 мир" — the REAL Telethon entity for "мир" is offset=10
    (the emoji occupies 2 units), and 10+3=13 > len()==12 → a LEGITIMATE
    entity was rejected → formatting silently dropped;
  * bogus code-point offsets (e.g. (7,1) = half of an emoji) were accepted.

Fix: validate in UTF-16 units and reject any boundary that lands strictly
inside a surrogate pair. Entity objects are passed through untouched — their
offsets are already in the unit Telegram expects.

Tests below use REAL telethon.tl.types MessageEntity objects (not ad-hoc
fakes) so the structure is exactly what _forward_custom receives.
"""
from __future__ import annotations

import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from telethon.tl.types import (MessageEntityBold, MessageEntityItalic,
                               MessageEntityCode, MessageEntityUrl,
                               MessageEntityUnderline)

from app.api import build_app
from app.api import ops as opsmod
from app.core import auth as authmod
from app.core import post_render
from app.core.accounts import AccountStore
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue

BOT = "123456:TEST-token-for-unit-tests-abcdef"
OWNER = 424243


def _bold(o, l):
    return MessageEntityBold(offset=o, length=l)


def _ital(o, l):
    return MessageEntityItalic(offset=o, length=l)


def _code(o, l):
    return MessageEntityCode(offset=o, length=l)


def _link(o, l):
    # Telethon has no TextLink type (links arrive as MessageEntityUrl with the
    # url in the message text); offsets/length semantics are identical.
    return MessageEntityUrl(offset=o, length=l)


# ============================================================ part 1: unit
class TestUnitMatrix:
    def test_ascii_plain(self):
        t = "Hello world"
        e = [_bold(0, 5)]
        assert post_render.entities_for_send(t, e, t) == e

    def test_cyrillic_no_emoji(self):
        # Cyrillic is 1 UTF-16 unit per char (BMP) — code points and UTF-16
        # agree, so these offsets are correct in BOTH units.
        t = "Привет мир"
        e = [_bold(0, 6), _ital(7, 3)]
        assert post_render.entities_for_send(t, e, t) == e

    def test_one_emoji_before_formatted_part(self):
        # THE key case from the task: "Привет 🌍 мир"
        # UTF-16 layout: П0 р1 и2 в3 е4 т5 |sp 6| 🌍 7-8 |sp 9| м10 и11 р12, total 13
        # Python len() == 12 (WRONG unit). The REAL Telethon entity for
        # "мир" is offset=10 length=3 — valid in UTF-16, and 3.14.1
        # rejected it (10+3=13 > 12). Must be accepted now.
        t = "Привет \U0001f30d мир"
        e = [_bold(10, 3)]
        assert post_render.entities_for_send(t, e, t) == e
        # and on 3.14.1 the code-point-indexed variant WAS the accepted one —
        # now it must be REJECTED (it is not what Telegram sends)
        bogus = [_bold(9, 3)]  # code-point index of 'м' — inside no real boundary? 9=space, ok...
        # use the true code-point variant from the old test: (7,1) = half emoji
        half = [_bold(7, 1)]
        assert post_render.entities_for_send(t, half, t) is None

    def test_multiple_emoji_before_entity(self):
        # "🌍🚀🎬 Привет мир": 3 emoji = 6 units, sp 6, Привет 7-13, sp 13, мир 14-17
        t = "\U0001f30d\U0001f680\U0001f3ac Привет мир"
        e = [_bold(7, 10)]  # "Привет мир"
        assert post_render.entities_for_send(t, e, t) == e
        # code-point indexing (5,10) would be wrong → rejected (ends inside?
        # cp 5+10=15 <= len 15... check utf16: 15 <= 17 but cp position 5 is
        # the third emoji (units 4-5) -> start strictly inside the pair)
        cp = [_bold(5, 10)]
        assert post_render.entities_for_send(t, cp, t) is None

    def test_emoji_inside_entity(self):
        # entity covering "<train> опоздал" starts ON the emoji and ends at
        # EOF — both boundaries on code-point edges -> valid
        t = "Поезд 🚂 опоздал"
        pos = 0
        emoji_at = None
        for ch in t:
            if ch == "🚂":
                emoji_at = pos
                break
            pos += 2 if ord(ch) > 0xFFFF else 1
        tail_units = sum(2 if ord(c) > 0xFFFF else 1 for c in " опоздал")
        e = [_ital(emoji_at, 2 + tail_units)]
        assert post_render.entities_for_send(t, e, t) == e

    def test_emoji_after_entity(self):
        t = "мир \U0001f30d привет"
        # UTF-16: м0 и1 р2 sp3 🌍4-5 sp6 п7 р8 и9 в10 е11 т12, total 13
        e = [_bold(0, 3), _code(7, 6)]  # "мир" then "привет" after emoji+space
        assert post_render.entities_for_send(t, e, t) == e

    def test_multiple_entities_one_caption(self):
        t = "Смотри: https://example.com — важно!"
        e = [_link(7, 19), _bold(26, 5)]
        assert post_render.entities_for_send(t, e, t) == e

    def test_combining_characters(self):
        # "é" as e + U+0301 COMBINING ACUTE: both BMP -> 1 unit each
        t = "e\u0301lan"
        e = [_bold(0, 2)]  # covers 'e' + combining mark
        assert post_render.entities_for_send(t, e, t) == e

    def test_surrogate_pair_boundary_inside_start(self):
        # "Привет \U0001f30d мир": offset 8 is strictly INSIDE the emoji
        # (units 7-8) -> must be rejected
        t = "Привет \U0001f30d мир"
        e = [_bold(8, 5)]
        assert post_render.entities_for_send(t, e, t) is None

    def test_surrogate_pair_boundary_inside_end(self):
        # entity (0, 8): ends at unit 8 = second half of the emoji -> rejected
        t = "Привет \U0001f30d мир"
        e = [_bold(0, 8)]
        assert post_render.entities_for_send(t, e, t) is None

    def test_negative_offset(self):
        assert post_render.entities_for_send("abc", [_bold(-1, 2)], "abc") is None

    def test_zero_length(self):
        assert post_render.entities_for_send("abc", [_bold(0, 0)], "abc") is None

    def test_out_of_range_utf16(self):
        t = "Привет \U0001f30d мир"  # utf16 total = 13, len() = 12
        assert post_render.entities_for_send(t, [_bold(0, 999)], t) is None
        # (3,11): utf16 end 14 > total 13 -> rejected (code-point view: 3+11=14 > 12 too)
        assert post_render.entities_for_send(t, [_bold(3, 11)], t) is None

    def test_offset_beyond_eof(self):
        assert post_render.entities_for_send("abc", [_bold(2, 2)], "abc") is None

    def test_changed_text_rejected(self):
        t = "Привет \U0001f30d мир"
        e = [_bold(10, 3)]
        assert post_render.entities_for_send(t, e, t + "!") is None
        assert post_render.entities_for_send(t, e, t.lower()) is None

    def test_truncated_text_rejected(self):
        t = "Привет \U0001f30d мир"
        e = [_bold(10, 3)]
        assert post_render.entities_for_send(t, e, t[-3:]) is None  # head-trim

    def test_bool_offset_not_int(self):
        # bool is an int subclass — an entity carrying True must not pass
        class B:
            offset = True
            length = 2
        assert post_render.entities_for_send("abc", [B()], "abc") is None

    def test_non_entity_objects_rejected(self):
        assert post_render.entities_for_send("abc", ["x"], "abc") is None
        assert post_render.entities_for_send("abc", [None], "abc") is None

    def test_telethon_real_objects_pass_through_untouched(self):
        # the function must not mutate or re-index the entity objects
        t = "См. \U0001f4cc документ"
        # UTF-16: С0 м1 .2 sp3 📌4-5 sp6 д7...т14, total 15
        e = [_link(7, 8), _underline(0, 3)]  # "документ" and "См."
        out = post_render.entities_for_send(t, e, t)
        assert out == e
        assert out[0].offset == 7 and out[1].offset == 0


def _underline(o, l):
    return MessageEntityUnderline(offset=o, length=l)


# ============================================================ part 2: the 4 custom-send paths
class _Msg:
    def __init__(self, mid, text=None, caption=None, entities=None, media=None):
        self.id = mid
        self.message = text
        self.text = text
        self.caption = caption
        self.entities = entities
        self.media = media
        self.video = 1 if media == "video-file-id" else None
        self.photo = 1 if media == "photo-file-id" else None


class _Client:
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
                           "media_kind": "list" if isinstance(media, list) else "single"})

        class R:
            id = 900
        return R()

    async def send_message(self, chat, text, *, reply_to=None, **kw):
        self.sends.append({"op": "message", "text": text,
                           "parse_mode": kw.get("parse_mode", "UNSET"),
                           "formatting_entities": kw.get("formatting_entities")})

        class R:
            id = 901
        return R()


class _M2:
    def __init__(self, kind="text", caption="Привет \U0001f30d мир", entities=None):
        self.video = 1 if kind == "video" else None
        self.photo = 1 if kind == "photo" else None
        self.gif = False
        self.video_note = None
        self.document = None
        self.animation = None
        self.text = caption
        self.entities = entities


def _env(tmp_path, tg_messages=()):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    posts = PostStore(conn)
    access = Access(conn)
    account_store = AccountStore(conn)
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                max_age_seconds=3600)
    tg = _Client(tg_messages)
    app = build_app(database=db, auth=auth, tg_client=tg, events=el,
                    queue=queue, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None,
                    post_store=posts, access=access,
                    account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False,
                    target_chat=-999)
    return {"db": db, "conn": conn, "posts": posts, "tg": tg,
            "client": TestClient(app)}


def _init(uid=OWNER):
    import hashlib
    import hmac
    payload = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid})}
    data = sorted(payload.items())
    dc = "\n".join(f"{k}={v}" for k, v in data)
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    token = hmac.new(secret, dc.encode(), hashlib.sha256).hexdigest()
    return "&".join(f"{k}={v}" for k, v in [*data, ("hash", token)])


def _fwd(env, post_id):
    return env["client"].post(
        "/api/forward-post",
        json={"post_id": post_id, "dest_channel": 777, "mode": "custom"},
        headers={"X-Init-Data": _init()})


# UTF-16 layout of the canonical caption: П0..т5 |sp6| 🌍7-8 |sp9| м10 и11 р12
_CAP = "Привет \U0001f30d мир"
_ENTS = [_bold(10, 3)]  # the REAL Telethon offsets for "мир"


def test_path_text_link_send_message_entities(tmp_path):
    msg = _Msg(6001, text=_CAP, entities=_ENTS)
    env = _env(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=6001,
                                    message=_M2("text", _CAP, _ENTS))
    r = _fwd(env, p.id)
    assert r.status_code == 200, r.text
    s = env["tg"].sends[-1]
    assert s["op"] == "message"
    assert s["text"] == _CAP
    assert s["parse_mode"] is None
    assert s["formatting_entities"] == _ENTS  # real UTF-16 offsets pass


def test_path_video_primary_send_file_entities(tmp_path):
    msg = _Msg(6002, caption=_CAP, entities=_ENTS, media="video-file-id")
    env = _env(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=6002,
                                    message=_M2("video", _CAP, _ENTS))
    r = _fwd(env, p.id)
    assert r.status_code == 200, r.text
    s = env["tg"].sends[-1]
    assert s["op"] == "file"
    assert s["parse_mode"] is None
    assert s["formatting_entities"] == _ENTS


def test_path_telegram_album_send_file_entities(tmp_path):
    # album: caption lives on the first item that carries one
    m1 = _Msg(6010, caption=_CAP, entities=_ENTS, media="photo-file-id")
    m2 = _Msg(6011, media="photo-file-id")
    env = _env(tmp_path, [m1, m2])
    p = env["posts"].capture_album(source_id=100, origin_chat=-1000,
                                   grouped_id=777,
                                   messages=[_M2("photo", _CAP, _ENTS), _M2("photo")])
    # the fake "Telegram" knows the two grouped messages; point the post at
    # them (origin_msg_id + item ids) so the up-front resolve succeeds
    env["tg"].messages = {6010: m1, 6011: m2}
    env["conn"].execute("UPDATE posts SET origin_msg_id=6010 WHERE id=?", (p.id,))
    env["conn"].execute(
        "UPDATE post_items SET origin_msg_id=CASE pos WHEN 1 THEN 6010 ELSE 6011 END "
        "WHERE post_id=?", (p.id,))
    env["conn"].commit()
    r = _fwd(env, p.id)
    assert r.status_code == 200, r.text
    s = env["tg"].sends[-1]
    assert s["op"] == "file"
    assert s["media_kind"] == "list"
    assert s["parse_mode"] is None
    assert s["formatting_entities"] == _ENTS


def test_path_secondary_local_media_entities(tmp_path, monkeypatch):
    """via_secondary path: media is downloaded locally by the source account
    and re-uploaded by the destination client. Call _forward_custom directly
    with a distinct src_client (exactly what forward_post does when the
    source was seen by a secondary account)."""
    import asyncio
    msg = _Msg(6020, caption=_CAP, entities=_ENTS, media="photo-file-id")
    env = _env(tmp_path, [msg])
    p = env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                    origin_msg_id=6020,
                                    message=_M2("photo", _CAP, _ENTS))

    async def fake_download(client, file_id, cache_dir, *, key, **kw):
        f = tmp_path / f"cached-{key}.bin"
        f.write_bytes(b"\x00fake-media")
        return f

    # media_cache is imported lazily inside _local_media -> patch the module
    import app.core.media_cache as mc
    monkeypatch.setattr(mc, "get_or_download", fake_download)

    # the in-memory post items need a file_id for the local-media path
    if p.items:
        p.items[0]["file_id"] = "fid-photo-1"
    else:
        p.items.append({"pos": 1, "origin_msg_id": 6020, "media_type": "photo",
                        "file_ref": None, "file_id": "fid-photo-1",
                        "file_name": None, "file_size": None})

    src_client = _Client([msg])    # secondary account client (DISTINCT object)
    dest = env["tg"]               # primary/destination client

    async def run():
        await opsmod._forward_custom(
            p, 777, env["db"], None, dest, None,
            reply_to=None, src_client=src_client,
            frame_dir=str(tmp_path / "frames"))

    asyncio.run(run())
    s = dest.sends[-1]
    assert s["op"] == "file"
    assert s["parse_mode"] is None
    assert s["formatting_entities"] == _ENTS