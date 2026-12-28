"""tinyasr — fully local speech-to-text via the TinyASR C API (ctypes).

Owner requirement (28.12): description generation must be 100% LOCAL. TinyASR
(https://huggingface.co/TelegramMessenger/TinyASR) transcribes SPEECH only —
it does not look at the picture. Honest by design.

Layout on the server (all under the adelf home, no sudo, no system changes):
  lib:   ~/projects/tinyasr/target/release/libtinyasr.so
  models: ~/projects/tinyasr/models/{en-ru-uk.tzf, silero_vad.onnx, tinypar.tpar}

Both paths are overridable with TINYASR_LIB / TINYASR_MODELS env vars (tests).
Every entry point degrades gracefully: when the library or models are missing,
available() is False and transcribe() raises AsrUnavailable — the HTTP layer
turns that into an honest 501, never a crash.

Threading: tinyasr_file objects are NOT thread-safe per object, but the models
serve several sessions. All calls are synchronous C — the caller runs them in
a worker thread (asyncio.to_thread).
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)

_HOME = Path(os.path.expanduser("~"))
DEFAULT_LIB = _HOME / "projects/tinyasr/target/release/libtinyasr.so"
DEFAULT_MODELS = _HOME / "projects/tinyasr/models"


class AsrUnavailable(RuntimeError):
    """The local ASR runtime (library or models) is not installed."""


def lib_path() -> Path:
    return Path(os.getenv("TINYASR_LIB", "").strip() or DEFAULT_LIB)


def models_dir() -> Path:
    return Path(os.getenv("TINYASR_MODELS", "").strip() or DEFAULT_MODELS)


def available() -> bool:
    """True when both the shared library and the ru-capable model exist."""
    m = models_dir()
    return (lib_path().is_file()
            and (m / "en-ru-uk.tzf").is_file()
            and (m / "silero_vad.onnx").is_file())


# ---------------------------------------------------------------------------
# ctypes bindings (subset of include/tinyasr.h — the file-transcription API)
# ---------------------------------------------------------------------------

class _Asr:
    """Lazy ctypes wrapper. One process-wide models handle, guarded by a lock."""

    def __init__(self) -> None:
        self._lib = None
        self._models = None
        self._lock = threading.Lock()

    # -- loading ------------------------------------------------------------
    def _load_lib(self):
        if self._lib is not None:
            return self._lib
        path = lib_path()
        if not path.is_file():
            raise AsrUnavailable(f"tinyasr library not found: {path}")
        lib = ctypes.CDLL(str(path))
        lib.tinyasr_version.restype = ctypes.c_uint32
        lib.tinyasr_load_file.restype = ctypes.c_void_p
        lib.tinyasr_load_file.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_size_t]
        lib.tinyasr_set_para_file.restype = ctypes.c_int
        lib.tinyasr_set_para_file.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t]
        lib.tinyasr_set_threads.restype = None
        lib.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinyasr_free.restype = None
        lib.tinyasr_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_new.restype = ctypes.c_void_p
        lib.tinyasr_file_new.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
            ctypes.c_char_p, ctypes.c_size_t]
        lib.tinyasr_file_set_context.restype = None
        lib.tinyasr_file_set_context.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_float]
        lib.tinyasr_file_push.restype = None
        lib.tinyasr_file_push.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t]
        lib.tinyasr_file_finish.restype = None
        lib.tinyasr_file_finish.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_next.restype = ctypes.c_char_p
        lib.tinyasr_file_next.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_free.restype = None
        lib.tinyasr_file_free.argtypes = [ctypes.c_void_p]
        self._lib = lib
        return lib

    def models(self):
        """Process-wide models handle (loaded once, reused by all files)."""
        with self._lock:
            if self._models is not None:
                return self._models
            lib = self._load_lib()
            m = models_dir()
            asr_p = str(m / "en-ru-uk.tzf").encode("utf-8")
            vad_p = str(m / "silero_vad.onnx").encode("utf-8")
            err = ctypes.create_string_buffer(512)
            handle = lib.tinyasr_load_file(
                asr_p, vad_p, err, ctypes.sizeof(err))
            if not handle:
                raise AsrUnavailable(
                    "tinyasr_load_file: " + err.value.decode("utf-8", "replace"))
            para = m / "tinypar.tpar"
            if para.is_file():
                perr = ctypes.create_string_buffer(512)
                lib.tinyasr_set_para_file(
                    handle, str(para).encode("utf-8"), para.stat().st_size,
                    perr, ctypes.sizeof(perr))
            self._models = handle
            log.info("tinyasr models loaded from %s", m)
            return handle


_ASR = _Asr()

# ---------------------------------------------------------------------------
# transcription
# ---------------------------------------------------------------------------

_CHUNK = 16_000 * 2  # 2 s of 16 kHz mono f32


def transcribe(pcm: bytes, *, lang: str = "ru",
               title: str | None = None) -> str:
    """Transcribe 16 kHz mono float32 LE PCM. Returns plain text ('' when the
    audio has no speech). Raises AsrUnavailable when the runtime is absent."""
    a = _ASR
    lib = a._load_lib()
    models = a.models()
    err = ctypes.create_string_buffer(512)
    f = lib.tinyasr_file_new(models, lang.encode("utf-8"), 0,
                             err, ctypes.sizeof(err))
    if not f:
        raise AsrUnavailable(
            "tinyasr_file_new: " + err.value.decode("utf-8", "replace"))
    try:
        if title:
            t = title.encode("utf-8")[:200]
            lib.tinyasr_file_set_context(f, t, None, None, 1.5)
        arr = (ctypes.c_float * (len(pcm) // 4)).from_buffer_copy(pcm)
        parts: list[str] = []
        i = 0
        n = len(arr)
        while i < n:
            step = min(_CHUNK, n - i)
            lib.tinyasr_file_push(f, ctypes.cast(
                ctypes.byref(arr, i * 4),
                ctypes.POINTER(ctypes.c_float)), step)
            i += step
            while True:
                js = lib.tinyasr_file_next(f)
                if not js:
                    break
                parts.append(_text_from_json(js.decode("utf-8", "replace")))
        lib.tinyasr_file_finish(f)
        while True:
            js = lib.tinyasr_file_next(f)
            if not js:
                break
            parts.append(_text_from_json(js.decode("utf-8", "replace")))
        text = " ".join(p for p in parts if p).strip()
        return " ".join(text.split())
    finally:
        lib.tinyasr_file_free(f)


def _text_from_json(js: str) -> str:
    """{'text': ...} pieces arrive as a JSON array of {text,start,end}."""
    import json
    try:
        items = json.loads(js)
    except ValueError:
        return ""
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and it.get("text"):
            out.append(str(it["text"]))
    return " ".join(out)