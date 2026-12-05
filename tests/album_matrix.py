"""P2 album-delivery research: run the REAL VideoProcessor against FakeSink
scenarios on an isolated scratch DB and measure the SERVER-SIDE truth.

The key question (D-357-2): if an album send ends in an error, does the
current `_send_album` -> `_send_single(anchor)` fallback RE-SEND an item that
the destination already has (a duplicate)?

We instrument the FakeSink to record, per destination, how many times each
media object was actually delivered (server-side truth). A duplicate = the
anchor delivered >1 time.
"""
from __future__ import annotations
import asyncio, os, sqlite3, sys, tempfile, shutil
from collections import Counter

# make the project importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.queue import Queue
from app.core.db import Database
from app.core.events import EventLog, Ev
from app.core.processor import VideoProcessor
from app.core.rules import RuleConfig
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests"))
from fake_sink import (FakeSink, FakeAlbumError, FakeUnknownResult, FakeCrash)


class RecordingSink(FakeSink):
    """Track server-side delivery count per media idempotency key."""
    def __init__(self, scenario):
        super().__init__(scenario)
        self.delivery_counts = Counter()   # key -> times delivered (server truth)
    def _record(self, m):
        self.delivery_counts[_key(m)] += 1
    async def send_file(self, entity, media, caption="", reply_to=None):
        self.send_log.append(("send_file", media))
        if self.scenario == "error_before":
            raise FakeAlbumError("error_before")
        self._record(media); self.delivered.append(("single", media))
        return type("M", (), {"id": len(self.delivered)})()
    async def send_album(self, entity, media_list, caption="", reply_to=None):
        self.send_log.append(("send_album", media_list))
        if self.scenario == "full_success":
            for m in media_list: self._record(m)
            return type("M", (), {"id": 1})()
        if self.scenario == "error_before":
            raise FakeAlbumError("error_before")
        if self.scenario == "partial_success":
            for m in media_list[:2]: self._record(m)
            raise FakeAlbumError("partial 1-2 delivered, 3 failed")
        if self.scenario == "unknown_result":
            for m in media_list: self._record(m)
            raise FakeUnknownResult("timeout")
        if self.scenario == "crash_after_send":
            for m in media_list: self._record(m)
            raise FakeCrash("crash after send")
        raise FakeAlbumError(f"unknown {self.scenario}")


def _key(m):
    return getattr(m, "key", str(m))


def make_album(n):
    """n fake media with stable ids (anchor = first)."""
    class M:
        def __init__(s, i): s.id = i; s.media = f"media-{i}"; s.key = f"media-{i}"
        @property
        def media(s): return s.key  # processor reads m.media
    return [M(i) for i in range(1, n + 1)]


def make_album_with_media_attr(n):
    """album msgs expose .id, .media, .grouped_id (processor's _fetch_album shape)."""
    class M:
        def __init__(s, i):
            s.id = i; s.grouped_id = 777; s._media = f"media-{i}"
        @property
        def media(s): return s._media
    return [M(i) for i in range(1, n + 1)]


def build_env():
    d = tempfile.mkdtemp()
    conn = sqlite3.connect(os.path.join(d, "x.db"), check_same_thread=False)
    conn.row_factory = sqlite3.Row; conn.execute("PRAGMA journal_mode=WAL")
    db = Database(conn)
    log = EventLog(conn)
    q = Queue(conn, eventlog=log)
    return d, conn, db, log, q


def run_scenario(scenario, album_size=5, reprocess_known=None):
    d, conn, db, log, q = build_env()
    src, dest, cat = 555, 666, 1
    # enqueue an album task
    q.enqueue(src, 1, media_type="video", destination=dest, grouped_id=777,
              source_title="Album Src")
    task = q.get(1)

    sink = RecordingSink(scenario)

    # fakes for processor deps
    resolver = _FakeResolver()
    def is_sent(sid, mid):
        return bool(reprocess_known and mid in reprocess_known) or db.is_sent(sid, mid)
    proc = VideoProcessor(
        resolver=resolver, is_sent=is_sent, mark_sent=db.mark_sent,
        events=log, target_chat=dest,
        category_of=lambda s: cat, category_topic=lambda c: 99,
        category_name=lambda c: "Cat", source_info=lambda s: ("Album Src", "u"),
        sink=sink)

    class C:  # tiny client: get_messages returns the anchor, get_messages(range) album
        async def get_messages(self, entity, ids=None):
            album = make_album_with_media_attr(album_size)
            if isinstance(ids, range):
                return album
            return album[0]
    client = C()

    # patch _fetch/_fetch_album to return our fake album (avoid real network)
    async def fake_fetch_album(client, source_id, grouped_id, anchor):
        return make_album_with_media_attr(album_size)
    async def fake_fetch(client, source_id, msg_id):
        return _msg(album_size)
    proc._fetch_album = fake_fetch_album
    proc._fetch = fake_fetch

    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(proc.process(client, q, task))
    except FakeCrash:
        result = "CRASH"
    finally:
        loop.close()

    # outcomes
    row = q.get(1)
    dup_anchor = sink.delivery_counts.get("media-1", 0)
    total_delivered = sum(sink.delivery_counts.values())
    dup_any = any(v > 1 for v in sink.delivery_counts.values())
    counts = {e: conn.execute("SELECT COUNT(*) FROM events WHERE etype=?", (e,)).fetchone()[0]
              for e in [Ev.VIDEO_DELIVERED, Ev.VIDEO_RETRY, Ev.VIDEO_DEAD_LETTER, Ev.VIDEO_DELIVERY_FAILED]}
    out = dict(scenario=scenario, result=result, status=row["status"],
               anchor_delivered=dup_anchor, total_delivered=total_delivered,
               any_duplicate=dup_any,
               delivered_ids=sorted(k for k, v in sink.delivery_counts.items() if v > 0),
               counts=counts,
               sends=[s[0] for s in sink.send_log])
    shutil.rmtree(d, ignore_errors=True)
    return out


class _FakeResolver:
    def evaluate_message(self, msg, source_id, category_id):
        return True, ""
    def effective(self, source_id, category_id):
        return RuleConfig()
    def category_name(self, c):
        return "Cat"


def _msg(n):
    class M:
        def __init__(s):
            s.id = 1; s.grouped_id = 777; s._m = "media-1"; s.text = ""
            s.date = __import__("datetime").datetime(2026, 12, 5, 8, 0)
        @property
        def media(s): return s._m
    return M()


import json
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="album-matrix.json")
    args = ap.parse_args()
    scenarios = ["full_success", "error_before", "partial_success",
                 "unknown_result", "crash_after_send"]
    results = []
    for sc in scenarios:
        r = run_scenario(sc)
        results.append(r)
        dup = "DUP" if r["any_duplicate"] else "ok"
        print(f"{sc:20} -> {r['result']:14} status={r['status']:16} "
              f"anchor={r['anchor_delivered']}x total={r['total_delivered']} "
              f"any_dup={dup} counts={r['counts']}")
    # scenario F: reprocess (part already confirmed)
    rF = run_scenario("error_before", reprocess_known={2})
    results.append({**rF, "scenario": "reprocess_known_partial"})
    print(f"{'reprocess_known':20} -> {rF['result']:14} status={rF['status']:16} "
          f"anchor={rF['anchor_delivered']}x any_dup={'DUP' if rF['any_duplicate'] else 'ok'}")
    with open(args.out, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nwrote {args.out}")
