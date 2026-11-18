"""Tests for source (channel/group) classification and listing."""
from __future__ import annotations

import pytest

from app.core.sources import classify_dialog, SourceKind, is_group_kind, is_source_kind


class _FakeDialog:
    def __init__(self, *, is_user=False, is_group=False, is_channel=False,
                 megagroup=False, name="t", id=-1001):
        self.is_user = is_user
        self.is_group = is_group
        self.is_channel = is_channel
        self.entity = _FakeEntity(megagroup)
        self.name = name
        self.id = id


class _FakeEntity:
    def __init__(self, megagroup):
        self.megagroup = megagroup


def test_broadcast_channel_is_channel_only() -> None:
    d = _FakeDialog(is_channel=True, is_group=False, megagroup=False)
    assert classify_dialog(d) == SourceKind.CHANNEL


def test_megagroup_is_both_and_classified_as_group() -> None:
    # Telethon sets both is_channel and is_group for a megagroup; we must
    # resolve to a single, non-duplicated type.
    d = _FakeDialog(is_channel=True, is_group=True, megagroup=True)
    assert classify_dialog(d) == SourceKind.GROUP


def test_plain_group_is_group_only() -> None:
    d = _FakeDialog(is_channel=False, is_group=True, megagroup=False)
    assert classify_dialog(d) == SourceKind.GROUP


def test_private_user_is_not_a_source() -> None:
    d = _FakeDialog(is_user=True, is_channel=False, is_group=False)
    assert classify_dialog(d) is None


def test_mixed_bot_user_is_not_a_source() -> None:
    d = _FakeDialog(is_user=True, is_group=True)
    assert classify_dialog(d) is None


def test_group_kind_predicates() -> None:
    assert is_group_kind(SourceKind.GROUP) is True
    assert is_group_kind(SourceKind.CHANNEL) is False
    assert is_source_kind(SourceKind.CHANNEL) is True
    assert is_source_kind(SourceKind.GROUP) is True


def test_forum_group_is_group() -> None:
    # Forums are megagroups; classification must treat them as groups.
    d = _FakeDialog(is_channel=True, is_group=True, megagroup=True)
    assert classify_dialog(d) == SourceKind.GROUP


class _FakeDialogIterator:
    def __init__(self, dialogs):
        self._dialogs = dialogs
    def __aiter__(self):
        return self
    async def __anext__(self):
        try:
            return self._dialogs.pop(0)
        except IndexError:
            raise StopAsyncIteration


class _FakeClient:
    def __init__(self, dialogs):
        self._dialogs = list(dialogs)
    def iter_dialogs(self, limit=None):
        return _FakeDialogIterator(self._dialogs)


async def _run(client):
    from app.core.sources import enumerate_sources
    return await enumerate_sources(client)


def test_enumerate_includes_channels_and_groups_no_dupes() -> None:
    import asyncio
    from app.core.sources import SourceKind
    dialogs = [
        _FakeDialog(is_channel=True, is_group=False, megagroup=False, name="News", id=-1001),
        _FakeDialog(is_channel=True, is_group=True, megagroup=True, name="Big Group", id=-1002),
        _FakeDialog(is_channel=False, is_group=True, megagroup=False, name="Plain Group", id=-1003),
        _FakeDialog(is_user=True, is_channel=False, is_group=False, name="P", id=123),
    ]
    res = asyncio.run(_run(_FakeClient(dialogs)))
    kinds = set((s.id, s.kind.value) for s in res)
    assert kinds == {(-1001, "channel"), (-1002, "group"), (-1003, "group")}
    # no private user
    assert all(s.id != 123 for s in res)
