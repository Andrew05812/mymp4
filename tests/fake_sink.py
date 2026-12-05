"""Fake Telethon Sink for album-delivery research (3.5.8 P2).

Models the REAL Telethon 1.46 contract (verified against
TelegramClient._send_album):

* `send_file` with a LIST of media -> TelegramClient._send_album ->
  functions.messages.SendMultiMediaRequest  (ONE atomic RPC).
* The album is NOT sent item-by-item. The server either delivers the whole
  batch or rejects it (returns an error / raises). There is NO partial
  delivery at the Telegram API level for a single SendMultiMediaRequest.
* Media are pre-uploaded via UploadMediaRequest, then sent in one batched
  request; a failure means the batch was not committed.

The Fake sink therefore supports these behaviours, and we test the current
processor against each to prove where a duplicate is/isn't possible:

  A  full_success     -> all delivered, no exception
  B  error_before     -> nothing delivered, exception (retryable)
  C  partial_success  -> *artificial* partial (only for proving current
                         fallback would duplicate; NOT producible by the real
                         atomic SendMultiMediaRequest)
  D  unknown_result   -> request accepted, confirmation lost (timeout); the
                         server MAY have delivered the whole batch
  E  crash_after_send -> Telegram accepted the album, process died before
                         marking sent (recovery -> delivery_unknown)
  F  reprocess        -> part of the album already confirmed delivered
"""
from __future__ import annotations
import asyncio


class FakeAlbumError(Exception):
    pass


class FakeUnknownResult(Exception):
    """Confirmation lost (timeout). Server state is unknown."""


class FakeSink:
    def __init__(self, scenario: str = "full_success", send_log=None):
        self.scenario = scenario
        self.send_log = send_log if send_log is not None else []
        # which items actually reach the destination (server-side truth)
        self.delivered = []

    async def send_file(self, entity, media, caption="", reply_to=None):
        """Real single-message send (used by _send_single and for non-album)."""
        self.send_log.append(("send_file", media, caption, reply_to))
        if self.scenario == "error_before":
            raise FakeAlbumError("error_before: nothing delivered")
        self.delivered.append(("single", media))
        return _Msg(id=len(self.delivered))

    async def send_album(self, entity, media_list, caption="", reply_to=None):
        """Real album send = ONE atomic SendMultiMediaRequest."""
        self.send_log.append(("send_album", media_list, caption, reply_to))
        # Model the atomic contract: delivery is all-or-nothing at the API.
        if self.scenario == "full_success":
            for m in media_list:
                self.delivered.append(("album", m))
            return _Msg(id=len(self.delivered))
        if self.scenario == "error_before":
            # server rejects the batch: nothing committed
            raise FakeAlbumError("error_before: nothing delivered")
        if self.scenario == "partial_success":
            # ARTIFICIAL / NOT producible by the real atomic request. We model
            # the *worst case a hypothetical non-atomic sink could cause* so we
            # can prove whether the current fallback would duplicate.
            for m in media_list[:2]:
                self.delivered.append(("album", m))
            raise FakeAlbumError("partial: items 1-2 delivered, item 3 failed")
        if self.scenario == "unknown_result":
            # request accepted; confirmation lost. Model the optimistic case:
            # the batch WAS committed server-side but we lost the ack.
            for m in media_list:
                self.delivered.append(("album", m))
            raise FakeUnknownResult("timeout: confirmation lost")
        if self.scenario == "crash_after_send":
            for m in media_list:
                self.delivered.append(("album", m))
            raise FakeCrash("process died after send, before mark_sent")
        raise FakeAlbumError(f"unknown scenario {self.scenario}")


class FakeCrash(Exception):
    pass


class _Msg:
    def __init__(self, id=None):
        self.id = id
