"""3.25.0 — honest queue throughput ("why so many tasks in work?!")."""
from tests.test_queue import make_queue


def _succeed(q, source_id, ts):
    """Enqueue through the public API, then complete the row at time `ts`."""
    q.enqueue(source_id, 1)
    row = q.conn.execute(
        "SELECT id FROM queue WHERE source_id=? ORDER BY id DESC LIMIT 1",
        (source_id,)).fetchone()
    q.conn.execute(
        "UPDATE queue SET status='succeeded', completed_at=? WHERE id=?",
        (ts, row["id"]))


def test_throughput_rate_and_eta(db):
    q = make_queue(db)
    now = q._now_ts()
    for i in range(48):
        _succeed(q, 900 + i, now - 3600 * (i % 24))
    # backlog: 30 fresh pending
    for i in range(30):
        q.enqueue(2000 + i, 1)
    q.conn.commit()
    tp = q.throughput()
    assert tp["done_24h"] == 48
    assert abs(tp["rate_h"] - 2.0) < 0.01
    assert tp["in_work"] == 30
    assert tp["eta_h"] == 15.0


def test_throughput_zero_rate_has_no_eta(db):
    q = make_queue(db)
    q.enqueue(3001, 1)
    q.conn.commit()
    tp = q.throughput()
    assert tp["rate_h"] == 0
    assert tp["eta_h"] is None
    assert tp["in_work"] == 1