"""3.27.19 — content-fingerprint dedup (owner order 03.01: «дедуплицировать,
но по всевозможным совместным идентификационным признакам, чтобы наверняка
не задело разные видео и посты»).

A duplicate is a file whose CONTENT identity is already in the forum. Two
conservative keys, both required to be complete before they can match:

- STRONG  ``d:<doc_id>:<size>`` — Telegram's global document id PLUS the
  byte size. The document id is content-addressed server-side; the extra
  size check makes an accidental id reuse impossible to hit.
- WEAK    ``w:<size>:<duration>:<filename>:<mime>`` — generated ONLY when
  ALL four components are present. A video with the exact same byte size,
  duration, file name and MIME type is, for every practical purpose, the
  same file reposted (cross-channel or double-posted by the source).

Photos and anything without a document object is NEVER fingerprinted —
the pipeline only dedups what it can identify with certainty.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Fingerprint:
    doc_id: int | None = None
    size: int | None = None
    duration: float | None = None
    file_name: str | None = None
    mime: str | None = None

    @property
    def strong_key(self) -> str | None:
        if self.doc_id is None or self.size is None:
            return None
        return f"d:{self.doc_id}:{self.size}"

    @property
    def weak_key(self) -> str | None:
        if (self.size is None or self.duration is None
                or not self.file_name or not self.mime):
            return None
        dur = f"{self.duration:g}"
        return (f"w:{self.size}:{dur}:"
                f"{self.file_name.strip().lower()}:{self.mime.strip().lower()}")

    def keys(self) -> list[str]:
        return [k for k in (self.strong_key, self.weak_key) if k]


def _attrs(doc, field: str):
    """Yield every attribute carrying ``field`` (duck-typing — the same
    style the frame extraction uses; Telethon's typed attribute classes
    expose exactly these fields)."""
    for a in getattr(doc, "attributes", None) or []:
        if getattr(a, field, None) is not None:
            yield a


def fingerprint_from_media(msg) -> Fingerprint | None:
    """Extract the content fingerprint from a Telethon-style message.

    Never raises: any missing/odd field simply stays None and weakens (or
    voids) the keys, so a parse gap can never cause a wrong dedup.
    """
    if msg is None:
        return None
    try:
        doc = None
        for attr in ("video", "animation", "document", "audio", "voice"):
            cand = getattr(msg, attr, None)
            if cand is None or isinstance(cand, (list, tuple)):
                continue
            doc = cand
            break
        if doc is None:
            return None  # photos / text: never dedup what we can't ID
        doc_id = getattr(doc, "id", None)
        try:
            doc_id = int(doc_id) if doc_id is not None else None
        except (TypeError, ValueError):
            doc_id = None
        size = getattr(doc, "size", None)
        if size is None:
            size = getattr(getattr(msg, "file", None), "size", None)
        try:
            size = int(size) if size is not None else None
        except (TypeError, ValueError):
            size = None
        duration = None
        for a in _attrs(doc, "duration"):
            try:
                duration = float(a.duration)
            except (TypeError, ValueError):
                duration = None
            break
        if duration is None:
            d = getattr(doc, "duration", None)
            if d is not None:
                try:
                    duration = float(d)
                except (TypeError, ValueError):
                    duration = None
        name = None
        for a in _attrs(doc, "file_name"):
            name = str(a.file_name)
            break
        mime = getattr(doc, "mime_type", None)
        mime = str(mime) if mime else None
        if doc_id is None and size is None and duration is None and not name:
            return None
        return Fingerprint(doc_id=doc_id, size=size, duration=duration,
                           file_name=name, mime=mime)
    except Exception:
        return None


__all__ = ["Fingerprint", "fingerprint_from_media"]