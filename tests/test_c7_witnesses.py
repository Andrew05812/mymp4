"""FR-09 C7 (correctness pass) — the triple-witness comparator must FAIL on
every corrupted witness: a duplicated sink entry, a missing entry, an extra
entry, a wrong order, wrong dest_channel, wrong dest_topic, wrong mode, a
duplicated HTTP request, an extra post_id and a missing post_id.

These tests prove the C7 check has teeth: a set-based comparison (the old
`set()` + `sorted()` witness) would NOT catch any of these.
"""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "e2e_fr_completion",
    Path(__file__).resolve().parent / "e2e" / "e2e_fr_completion.py")
_e2e = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_e2e)
compare_witnesses = _e2e.compare_witnesses

EXPECTED = [1, 2, 3, 4, 5]
DEST = "target-chat"
MODE = "custom"


def _http():
    return [{"post_id": i, "dest_channel": DEST, "dest_topic": None,
             "mode": MODE, "allow_duplicate": False, "index": n}
            for n, i in enumerate(EXPECTED)]


def _sink():
    return [{"post_id": i, "dest": DEST, "kind": "file", "order": n,
             "reply_to": None}
            for n, i in enumerate(EXPECTED)]


def _base():
    return compare_witnesses(list(EXPECTED), _http(), _sink(), EXPECTED,
                             expected_dest=DEST, expected_mode=MODE,
                             expected_topic=None)


def _bad(mutate):
    prev, http, sink = list(EXPECTED), _http(), _sink()
    mutate(prev, http, sink)
    r = compare_witnesses(prev, http, sink, EXPECTED,
                          expected_dest=DEST, expected_mode=MODE,
                          expected_topic=None)
    assert r["ok"] is False
    assert r["violations"]
    return r


def test_baseline_is_ok():
    r = _base()
    assert r["ok"] is True and r["violations"] == []
    assert r["counts"] == {"preview": 5, "http": 5, "sink": 5, "expected": 5}


def test_n1_duplicated_sink_entry():
    r = _bad(lambda p, h, s: s.append(dict(s[-1])))
    assert any("sink: duplicate" in v for v in r["violations"])


def test_n2_missing_sink_entry():
    r = _bad(lambda p, h, s: s.pop())
    assert any("sink: missing" in v for v in r["violations"])


def test_n3_extra_sink_entry():
    r = _bad(lambda p, h, s: s.append({"post_id": 99, "dest": DEST,
                                       "kind": "file", "order": 9,
                                       "reply_to": None}))
    assert any("sink: extra" in v for v in r["violations"])


def test_n4_wrong_order():
    def m(p, h, s):
        s[0], s[-1] = s[-1], s[0]
    r = _bad(m)
    assert any("order: sink sequence" in v for v in r["violations"])


def test_n5_wrong_dest_channel():
    def m(p, h, s):
        h[2]["dest_channel"] = "another-chat"
    r = _bad(m)
    assert any("dest_channel" in v for v in r["violations"])


def test_n6_wrong_dest_topic():
    r = compare_witnesses(list(EXPECTED), _http(), _sink(), EXPECTED,
                          expected_dest=DEST, expected_mode=MODE,
                          expected_topic=42)
    assert r["ok"] is False
    assert any("dest_topic" in v for v in r["violations"])


def test_n7_wrong_mode():
    def m(p, h, s):
        for r in h:
            r["mode"] = "original"
    r = _bad(m)
    assert any("mode" in v for v in r["violations"])


def test_n8_duplicated_http_request():
    def m(p, h, s):
        h.append(dict(h[0]))
    r = _bad(m)
    assert any("http: duplicate" in v for v in r["violations"])


def test_n9_extra_post_id_in_http():
    def m(p, h, s):
        h[1]["post_id"] = 99
    r = _bad(m)
    assert any("http: extra" in v for v in r["violations"]) or \
        any("http: missing" in v for v in r["violations"])


def test_n10_missing_post_id():
    def m(p, h, s):
        h.pop()
    r = _bad(m)
    assert any("http: missing" in v for v in r["violations"]) or \
        any("counts differ" in v for v in r["violations"])


def test_set_based_comparison_would_miss_all_of_them():
    """The guard for the guard: sorting + set()-ing the witnesses (the old
    C7 behaviour) reports equality for the duplicate and order corruptions —
    only the sequence comparator catches them."""
    prev = list(EXPECTED)
    h = _http()
    # (a) a duplicated sink entry: set() hides it
    s = _sink()
    s.append(dict(s[0]))
    assert set(x["post_id"] for x in s) == set(EXPECTED)
    r = compare_witnesses(prev, h, s, EXPECTED,
                          expected_dest=DEST, expected_mode=MODE)
    assert r["ok"] is False
    # (b) a pure order swap: sorted() hides it
    s2 = _sink()
    s2[0], s2[4] = s2[4], s2[0]
    assert sorted(x["post_id"] for x in s2) == sorted(EXPECTED)
    r2 = compare_witnesses(prev, h, s2, EXPECTED,
                           expected_dest=DEST, expected_mode=MODE)
    assert r2["ok"] is False