"""3.27.19 — content-fingerprint dedup (owner order 03.01).

Prod evidence: the duplicates at the bottom of the forum are the SAME file
posted by different source channels (cross-posting) or twice by one source —
the queue itself never double-delivered (0 dup idempotency groups). The fix
is a conservative registry: STRONG key = global document id + byte size,
WEAK key = size + duration + file name + mime (ALL four must be present).
Photos are never fingerprinted.
"""
from __future__ import annotations

import asyncio

from app.core import processor as proc_mod
from app.core.dedup import Fingerprint, fingerprint_from_media
from app.core.queue import Queue


class _VidAttr:
    def __init__(self, duration):
        self.duration = duration


class _FileAttr:
    def __init__(self, file_name):
        self.file_name = file_name


class _Doc:
    def __init__(self, *, doc_id, size, mime="video/mp4", attributes=()):
        self.id = doc_id
        self.size = size
        self.mime_type = mime
        self.attributes = list(attributes)


class _Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _video_msg(mid, doc_id, size, duration=100, name="clip.mp4"):
    doc = _Doc(doc_id=doc_id, size=size, attributes=[
        _VidAttr(duration),
        _FileAttr(name),
    ])
    return _Msg(id=mid, media=object(), video=doc, animation=None,
                document=None, audio=None, voice=None, file=None,
                text="", date=None, entities=None)


# -- pure fingerprint logic ------------------------------------------------


def test_strong_key_requires_doc_id_and_size():
    fp = Fingerprint(doc_id=5, size=100, duration=None,
                     file_name=None, mime=None)
    assert fp.strong_key == "d:5:100"
    assert fp.weak_key is None          # duration/name/mime missing
    assert Fingerprint(doc_id=None, size=100).keys() == []


def test_weak_key_requires_all_four_components():
    fp = Fingerprint(doc_id=1, size=100, duration=42.0,
                     file_name="Clip.MP4", mime="Video/MP4")
    assert fp.weak_key == "w:100:42:clip.mp4:video/mp4"
    partial = Fingerprint(doc_id=None, size=100, duration=42.0,
                          file_name=None, mime="video/mp4")
    assert partial.weak_key is None


def test_fingerprint_from_media_extracts_all_fields():
    fp = fingerprint_from_media(_video_msg(1, 777, 12345))
    assert fp is not None
    assert fp.doc_id == 777 and fp.size == 12345
    assert fp.duration == 100.0 and fp.file_name == "clip.mp4"
    assert fp.mime == "video/mp4"
    assert len(fp.keys()) == 2


def test_photo_and_text_are_never_fingerprinted():
    photo = _Msg(id=2, media=object(), video=None, animation=None,
                 document=None, audio=None, voice=None, photo=object(),
                 file=None)
    assert fingerprint_from_media(photo) is None
    assert fingerprint_from_media(None) is None


# -- registry (real Database) ----------------------------------------------


def test_registry_hits_strong_then_weak(db):
    fp1 = fingerprint_from_media(_video_msg(1, 777, 12345))
    assert db.content_dup(fp1) is None
    db.content_register(fp1, delivered_msg_id=101, source_id=-100)
    hit = db.content_dup(fp1)
    assert hit is not None and hit["first_dm"] == 101
    # the SAME content under a different doc id still matches via the weak key
    fp2 = fingerprint_from_media(_video_msg(2, 888, 12345))
    assert db.content_dup(fp2) is not None
    # a DIFFERENT video (different size/duration) never matches
    fp3 = fingerprint_from_media(_video_msg(3, 888, 54321, duration=999))
    assert db.content_dup(fp3) is None


# -- processor integration -------------------------------------------------


class Resolver:
    def evaluate_message(self, msg, *, source_id, category_id):
        return True, ""

    def effective(self, source_id, category_id):
        from app.core.rules import RuleConfig
        return RuleConfig()


class Sink:
    def __init__(self):
        self.sent = []

    async def send_file(self, *a, **k):
        self.sent.append((a, k))
        return _Msg(id=900 + len(self.sent))

    async def send_album(self, *a, **k):
        self.sent.append((a, k))
        return [_Msg(id=601), _Msg(id=602)]


class DupStore:
    """content_dup hits only for the ids in `dup_ids`."""

    def __init__(self, dup_ids):
        self.dup_ids = dup_ids
        self.registered = []

    def __call__(self, fp):
        # fingerprint keys encode doc id via the source msg id mapping below
        if getattr(fp, "doc_id", None) in self.dup_ids:
            return {"first_dm": 42}
        return None

    def reg(self, fp, dm=None, source_id=None):
        self.registered.append((fp.doc_id, dm))


def _proc(db, sink, dup, reg=None):
    return proc_mod.VideoProcessor(
        resolver=Resolver(), is_sent=lambda *a, **k: False,
        mark_sent=lambda *a, **k: None, events=None,
        target_chat=-1004202424528, category_of=lambda s: 1,
        category_topic=lambda c: 7, category_name=lambda c: "C1",
        source_info=lambda s: ("Src", None), sink=sink, post_store=None,
        frame_dir=None, individual_albums=True,
        content_dup=dup, content_register=reg)


def test_single_duplicate_is_filtered_not_sent(db):
    sink = Sink()
    dup = DupStore({777})
    p = _proc(db, sink, dup)
    q = Queue(db.conn)
    msg = _video_msg(50, 777, 12345)
    task = {"id": 1, "tg_msg_id": 50, "source_id": -1001,
            "grouped_id": None, "media_type": "video"}
    out = asyncio.run(p._send_single(None, q, task, msg, -1001, 1, 42))
    assert out == "duplicate"
    assert sink.sent == []


def test_new_single_registers_after_send(db):
    sink = Sink()
    dup = DupStore(set())
    reg = dup.reg
    p = _proc(db, sink, dup, reg=reg)
    q = Queue(db.conn)
    msg = _video_msg(51, 555, 12345)
    task = {"id": 2, "tg_msg_id": 51, "source_id": -1001,
            "grouped_id": None, "media_type": "video"}
    out = asyncio.run(p._send_single(None, q, task, msg, -1001, 1, 42))
    assert out == "succeeded"
    assert len(sink.sent) == 1
    assert reg and dup.registered and dup.registered[0][0] == 555


def test_individual_album_skips_only_duplicate_items(db):
    sink = Sink()
    dup = DupStore({777})          # element with doc 777 already in forum
    p = _proc(db, sink, dup)
    q = Queue(db.conn)
    album = [_video_msg(61, 777, 111), _video_msg(62, 888, 222),
             _video_msg(63, 999, 333)]
    task = {"id": 3, "tg_msg_id": 61, "source_id": -1001,
            "grouped_id": 55, "media_type": "album"}

    async def run():
        import app.core.processor as m
        m.INDIVIDUAL_ALBUM_GAP_S = 0.0
        return await p._send_album_individual(
            None, q, task, album[0], album, -1001, 1, 42)

    out = asyncio.run(run())
    assert out == "succeeded"
    assert len(sink.sent) == 2    # the duplicate item was skipped


def test_individual_album_all_duplicates_is_duplicate(db):
    sink = Sink()
    dup = DupStore({777, 888, 999})
    p = _proc(db, sink, dup)
    q = Queue(db.conn)
    album = [_video_msg(61, 777, 111), _video_msg(62, 888, 222),
             _video_msg(63, 999, 333)]
    task = {"id": 4, "tg_msg_id": 61, "source_id": -1001,
            "grouped_id": 56, "media_type": "album"}

    async def run():
        import app.core.processor as m
        m.INDIVIDUAL_ALBUM_GAP_S = 0.0
        return await p._send_album_individual(
            None, q, task, album[0], album, -1001, 1, 42)

    out = asyncio.run(run())
    assert out == "duplicate"
    assert sink.sent == []