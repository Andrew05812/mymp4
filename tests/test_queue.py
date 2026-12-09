"""Tests for the persistent processing queue (no real Telegram)."""
from __future__ import annotations

from app.core.queue import (
    STATUS_DEAD_LETTER,
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_RETRY,
    STATUS_SUCCEEDED,
    Queue,
)


class Clock:
    """Controllable clock to simulate retry backoff without sleeping."""
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def make_queue(db, **kw):
    kw.setdefault("max_attempts", 3)
    kw.setdefault("base_backoff", 120)
    kw.setdefault("lease_seconds", 300)
    return Queue(db.conn, now_fn=Clock(), **kw)


def _count_etype(db, etype):
    return db.conn.execute("SELECT COUNT(*) FROM events WHERE etype=?", (etype,)).fetchone()[0]


def test_enqueue_emits_single_event_on_create(db):
    """One `video.enqueued` per first-detection (queue is the single source)."""
    from app.core.events import Ev, EventLog
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev, now_fn=Clock())
    q.enqueue(1001, 1, source_title="T")
    assert _count_etype(db, Ev.VIDEO_ENQUEUED) == 1


def test_reenqueue_after_dead_letter_emits_single_event(db):
    """Regression 3.5.7: a re-detected dead-lettered video must emit exactly ONE
    `video.enqueued` (the reclaim). Before the fix the handler and queue each
    emitted one, so one re-detection produced two events."""
    from app.core.events import Ev, EventLog
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev, now_fn=Clock())
    tid, _ = q.enqueue(1001, 1, source_title="T")
    assert _count_etype(db, Ev.VIDEO_ENQUEUED) == 1
    q.fail(tid, error="boom", permanent=True)
    assert q.get(tid)["status"] == STATUS_DEAD_LETTER
    # New event for the same video -> reclaim path (single authoritative emit).
    tid2, created = q.enqueue(1001, 1, source_title="T")
    assert tid2 == tid and created is True
    assert _count_etype(db, Ev.VIDEO_ENQUEUED) == 2, "reclaim must add exactly 1"
    row = db.conn.execute(
        "SELECT detail FROM events WHERE etype=? ORDER BY id DESC LIMIT 1",
        (Ev.VIDEO_ENQUEUED,)).fetchone()
    assert row["detail"] == "reclaimed"


def test_live_task_reenqueue_is_noop_no_event(db):
    """Re-enqueuing a live (pending/processing) task returns the existing row
    and emits NO new event (no state transition)."""
    from app.core.events import Ev, EventLog
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev, now_fn=Clock())
    q.enqueue(1001, 1, source_title="T")
    base = _count_etype(db, Ev.VIDEO_ENQUEUED)
    _, created = q.enqueue(1001, 1, source_title="T")
    assert created is False
    assert _count_etype(db, Ev.VIDEO_ENQUEUED) == base


def test_enqueue_and_dedupe(db):
    q = make_queue(db)
    tid, created = q.enqueue(1001, 1, destination=5)
    assert created is True
    tid2, created2 = q.enqueue(1001, 1, destination=5)
    assert tid2 == tid and created2 is False


def test_claim_and_complete(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    claimed = q.claim("w1", limit=1)
    assert len(claimed) == 1
    assert claimed[0]["status"] == STATUS_PROCESSING
    assert claimed[0]["attempts"] == 1
    assert q.complete(tid, destination=7)
    assert q.counts()[STATUS_SUCCEEDED] == 1


def test_claim_empty_when_none_pending(db):
    q = make_queue(db)
    assert q.claim("w1", limit=1) == []


def test_recover_reclaims_stuck_processing(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    assert q.counts()[STATUS_PROCESSING] == 1
    rec = q.recover()
    assert rec["processing"] == 1
    assert q.counts()[STATUS_PENDING] == 1


def test_stale_inflight_flags_lease_expired_processing(db):
    """§7.3: a task still in processing past its lease is a stall signal (a live
    process can have a wedged worker). A fresh lease is not flagged; completing it
    clears the flag. recover() clears it by reclaiming the stuck task to pending."""
    clock = Clock()
    q = Queue(db.conn, lease_seconds=300, now_fn=clock)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    assert q.counts()[STATUS_PROCESSING] == 1
    assert q.stale_inflight()["total"] == 0, "fresh lease is not stale"
    # Worker never finished it and the lease expired -> stalled.
    clock.advance(301)
    stale = q.stale_inflight()
    assert stale["total"] == 1 and stale["processing"] == 1
    # A healthy worker that completes it is no longer stale.
    q.complete(tid, destination=-1009999999999)
    assert q.stale_inflight()["total"] == 0
    # And recover() clears a stuck task by reclaiming it to pending.
    q2 = Queue(db.conn, lease_seconds=300, now_fn=clock)
    tid2, _ = q2.enqueue(2002, 2)
    q2.claim("w1", limit=1)
    clock.advance(301)
    assert q2.stale_inflight()["total"] == 1
    assert q2.recover()["processing"] == 1
    assert q2.stale_inflight()["total"] == 0


def test_fail_to_retry_then_dead_letter(db):
    clock = Clock()
    q = Queue(db.conn, max_attempts=2, base_backoff=60, lease_seconds=300,
              now_fn=clock)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    st = q.fail(tid, error="boom")
    assert st == STATUS_RETRY
    assert q.counts()[STATUS_RETRY] == 1
    # retry not due yet
    assert q.claim("w1", limit=1) == []
    clock.advance(61)          # backoff elapsed
    assert q.recover()["retry_wait"] == 1
    q.claim("w1", limit=1)     # attempts -> 2 >= max_attempts
    st = q.fail(tid, error="boom again")
    assert st == STATUS_DEAD_LETTER
    assert q.counts()[STATUS_DEAD_LETTER] == 1


def test_cancel_then_retry(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    assert q.cancel(tid) is True
    assert q.counts()["cancelled"] == 1
    assert q.retry(tid) is True
    assert q.counts()[STATUS_PENDING] == 1


def test_pause_flag(db):
    q = make_queue(db)
    assert q.is_paused() is False
    q.set_paused(True)
    assert q.is_paused() is True
    q.set_paused(False)
    assert q.is_paused() is False


def test_retry_all(db):
    clock = Clock()
    q = Queue(db.conn, max_attempts=2, base_backoff=60, lease_seconds=300,
              now_fn=clock)
    for i in range(3):
        tid, _ = q.enqueue(2000 + i, i)
        q.claim("w1", limit=1)
        q.fail(tid, error="x")
    assert q.counts()[STATUS_RETRY] == 3
    clock.advance(61)
    q.recover()
    q.claim("w1", limit=3)
    for t in q.list(status=STATUS_PROCESSING):
        q.fail(t["id"], error="y")
    assert q.counts()[STATUS_DEAD_LETTER] == 3
    assert q.retry_all() == 3
    assert q.counts()[STATUS_PENDING] == 3


def test_list_pagination(db):
    q = make_queue(db)
    for i in range(5):
        q.enqueue(3000 + i, i)
    items = q.list(limit=2)
    assert len(items) == 2
    assert q.counts()[STATUS_PENDING] == 5


def test_start_delivery_sets_sending(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)
    assert q.get(tid)["status"] == "sending"
    assert q.get(tid)["operation_id"]


def test_recover_sending_to_delivery_unknown(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)  # simulate crash mid-send
    assert q.counts()["sending"] == 1
    rec = q.recover()
    assert rec["sending"] == 1
    assert q.get(tid)["status"] == "delivery_unknown"
    # delivery_unknown is never auto-claimed/resumed
    assert q.claim("w1", limit=1) == []
    assert q.counts()["delivery_unknown"] == 1


def test_complete_stores_delivered_msg_id(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)
    assert q.complete(tid, destination=5, delivered_msg_id=777)
    row = q.get(tid)
    assert row["status"] == "succeeded"
    assert row["delivered_msg_id"] == 777


def test_verify_and_retry_delivery_unknown(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)
    q.recover()
    assert q.get(tid)["status"] == "delivery_unknown"
    assert q.verify_and_retry(tid) is True
    assert q.get(tid)["status"] == "pending"


# -- 3.9.0 / §8: real N-parallelism + worker-stall detection ---------------
def test_claim_respects_limit_and_lease(db):
    """claim() never returns more than `limit`, and a task already leased
    (in-flight) is NOT re-claimed by the next iteration/worker. This is what
    keeps N workers from double-delivering the same message."""
    clock = Clock(start=1000.0)
    q = Queue(db.conn, now_fn=clock, lease_seconds=300, worker_id="w1")
    for i in range(5):
        q.enqueue(1001, 7000 + i)
    c1 = q.claim(worker_id="w1", limit=2)
    assert len(c1) == 2
    assert all(t["status"] == STATUS_PROCESSING for t in c1)
    assert all(t["lease_owner"] == "w1" for t in c1)
    c2 = q.claim(worker_id="w1", limit=2)
    assert len(c2) == 2
    # the in-flight (leased) tasks are excluded from the second claim
    assert not (set(t["id"] for t in c1) & set(t["id"] for t in c2))
    c3 = q.claim(worker_id="w1", limit=2)
    assert len(c3) == 1  # only the 5th task is left
    assert not (set(t["id"] for t in c3) & (set(t["id"] for t in c1) | set(t["id"] for t in c2)))


def test_claim_never_exceeds_limit_even_with_many_pending(db):
    clock = Clock(start=1000.0)
    q = Queue(db.conn, now_fn=clock, lease_seconds=300, worker_id="w1")
    for i in range(10):
        q.enqueue(1001, 8000 + i)
    claimed = q.claim(worker_id="w1", limit=3)
    assert len(claimed) == 3  # hard cap at the parallelism limit


def test_tasks_run_in_parallel_via_gather(db):
    """§8: the worker processes a claimed batch with asyncio.gather, so N tasks
    run CONCURRENTLY. Verify the real pattern (claim N -> gather N sleepers)
    yields N-way concurrency, not serial execution."""
    import asyncio
    import time
    N = 4
    clock = Clock(start=1000.0)
    q = Queue(db.conn, now_fn=clock, lease_seconds=300, worker_id="w1")
    for i in range(N):
        q.enqueue(1001, 9000 + i)
    claimed = q.claim(worker_id="w1", limit=N)
    assert len(claimed) == N

    max_conc = 0
    cur = 0

    async def proc(t):
        nonlocal max_conc, cur
        cur += 1
        max_conc = max(max_conc, cur)
        await asyncio.sleep(0.04)  # stand-in for Telegram delivery I/O
        cur -= 1
        q.complete(t["id"])

    async def run():
        nonlocal max_conc
        t0 = time.monotonic()
        await asyncio.gather(*[proc(t) for t in claimed])  # the worker's exact pattern
        return time.monotonic() - t0

    elapsed = asyncio.run(run())
    assert max_conc == N, f"expected {N}-way concurrency, saw {max_conc}"
    # parallel: ~one sleep window, not N serial windows
    assert elapsed < N * 0.04 - 0.001, f"looked serial: {elapsed:.3f}s for {N} tasks"
    assert all(q.get(t["id"])["status"] == STATUS_SUCCEEDED for t in claimed)


def test_stale_inflight_flags_a_wedged_worker(db):
    """§8: a task stuck in processing/sending past its lease must be surfaced by
    stale_inflight() -- so monitoring does NOT report 'healthy' when the worker is
    actually wedged. Completing the task clears the signal."""
    # Part 1: a stuck PROCESSING task.
    clock = Clock(start=1000.0)
    q = Queue(db.conn, now_fn=clock, lease_seconds=300, worker_id="w1")
    q.enqueue(1001, 1)
    tid = q.claim(worker_id="w1", limit=1)[0]["id"]
    assert q.stale_inflight()["total"] == 0            # lease not yet expired
    clock.advance(400)                                  # worker made no progress
    assert q.stale_inflight()["processing"] == 1        # wedged worker surfaced
    q.complete(tid)
    assert q.stale_inflight()["total"] == 0             # progress -> cleared

    # Part 2: a stuck SENDING task (independent clock).
    clock2 = Clock(start=2000.0)
    q2 = Queue(db.conn, now_fn=clock2, lease_seconds=300, worker_id="w1")
    q2.enqueue(1001, 2)
    tid2 = q2.claim(worker_id="w1", limit=1)[0]["id"]
    q2.start_delivery(tid2)                             # -> sending, lease to 2300
    clock2.advance(400)                                 # now=2400 > 2300
    assert q2.stale_inflight()["sending"] == 1          # stuck send surfaced
    q2.complete(tid2)
    assert q2.stale_inflight()["total"] == 0
