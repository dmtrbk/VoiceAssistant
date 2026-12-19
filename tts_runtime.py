# tts_runtime.py
# Один процесс Piper на жизнь ассистента: сырой PCM сразу в динамики, без WAV на каждую фразу.

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
import wave
from typing import Callable

from tts_cache import PIPER_EXE, PIPER_MODEL, VOICE_SPEED, VOICE_SPEAKER

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_proc: subprocess.Popen | None = None
_sample_rate = 22050
_play_stop = threading.Event()
_stream = None


def sample_rate() -> int:
    return _sample_rate


def _read_rate() -> int:
    path = PIPER_MODEL + ".json"
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        rate = int((data.get("audio") or {}).get("sample_rate") or 22050)
        return rate if rate > 0 else 22050
    except Exception:
        return 22050


def start() -> bool:
    """Поднять Piper заранее, чтобы первая фраза не ждала загрузку модели."""
    global _proc, _sample_rate
    with _LOCK:
        if _proc is not None and _proc.poll() is None:
            return True
        if not os.path.exists(PIPER_EXE) or not os.path.exists(PIPER_MODEL):
            return False
        _sample_rate = _read_rate()
        cmd = [
            PIPER_EXE,
            "--model", PIPER_MODEL,
            "--output_raw",
            "--length_scale", str(VOICE_SPEED),
        ]
        # Иначе stderr копится в буфере канала и маркер конца фразы не приходит.
        if os.path.exists("/usr/bin/stdbuf"):
            cmd = ["stdbuf", "-o0", "-eL", *cmd]
        if VOICE_SPEAKER is not None:
            cmd.extend(["--speaker", str(VOICE_SPEAKER)])
        try:
            _proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            logger.error("[TTS] Piper не стартовал: %s", exc)
            _proc = None
            return False
        # Дождаться загрузки голоса, иначе первая фраза потеряется в прогреве.
        deadline = time.time() + 8.0
        assert _proc.stderr is not None
        os.set_blocking(_proc.stderr.fileno(), False)
        seen = b""
        while time.time() < deadline and _proc.poll() is None:
            try:
                chunk = os.read(_proc.stderr.fileno(), 4096)
            except BlockingIOError:
                chunk = b""
            if chunk:
                seen += chunk
                if b"Initialized piper" in seen:
                    break
            else:
                time.sleep(0.02)
        return _proc.poll() is None


def stop_playback() -> None:
    """Мгновенно оборвать звук и текущий синтез."""
    global _stream
    _play_stop.set()
    stream = _stream
    _stream = None
    if stream is not None:
        try:
            stream.abort()
        except Exception:
            try:
                stream.stop()
            except Exception:
                pass
        try:
            stream.close()
        except Exception:
            pass
    _kill_piper()


def _kill_piper() -> None:
    global _proc
    proc = _proc
    _proc = None
    if proc is None:
        return
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=0.4)
    except Exception:
        pass


def _ensure() -> subprocess.Popen | None:
    if _proc is None or _proc.poll() is not None:
        start()
    return _proc


def synthesize_pcm(text: str, on_chunk: Callable[[bytes], None], should_stop: Callable[[], bool]) -> bool:
    """Синтез одной фразы. on_chunk получает PCM по мере готовности."""
    clean = (text or "").replace("\n", " ").strip()
    if not clean:
        return False
    with _LOCK:
        proc = _ensure()
        if proc is None or proc.stdin is None or proc.stdout is None or proc.stderr is None:
            return False
        try:
            proc.stdin.write((clean + "\n").encode("utf-8"))
            proc.stdin.flush()
        except OSError as exc:
            logger.warning("[TTS] Piper stdin: %s", exc)
            _kill_piper()
            return False

        got = False
        last_audio = time.time()
        deadline = time.time() + 20.0
        os.set_blocking(proc.stdout.fileno(), False)
        try:
            while time.time() < deadline:
                if should_stop():
                    _kill_piper()
                    return got
                try:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                except BlockingIOError:
                    chunk = b""
                if chunk:
                    got = True
                    last_audio = time.time()
                    on_chunk(chunk)
                    continue
                # Конец фразы: звук уже был и 180 мс тишины в канале.
                if got and time.time() - last_audio >= 0.18:
                    break
                time.sleep(0.01)
        except Exception as exc:
            logger.warning("[TTS] Piper поток: %s", exc)
            _kill_piper()
            return False
        return got


def play_pcm_chunks(chunks, should_stop: Callable[[], bool], on_first: Callable[[], None] | None = None) -> None:
    """Пишет PCM в sounddevice. Обрыв — abort, без ожидания конца фразы."""
    global _stream
    import sounddevice as sd

    _play_stop.clear()
    stream = sd.RawOutputStream(
        samplerate=_sample_rate,
        channels=1,
        dtype="int16",
        blocksize=1024,
    )
    _stream = stream
    stream.start()
    first = True
    try:
        for chunk in chunks:
            if should_stop() or _play_stop.is_set():
                break
            if not chunk:
                continue
            if first:
                first = False
                if on_first:
                    on_first()
            stream.write(chunk)
    finally:
        if _stream is stream:
            _stream = None
        try:
            if should_stop() or _play_stop.is_set():
                stream.abort()
            else:
                stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass


def wav_pcm_chunks(path: str, chunk_bytes: int = 4096):
    """PCM из кэшированного WAV. Частота должна совпасть с моделью."""
    with wave.open(path, "rb") as handle:
        while True:
            data = handle.readframes(chunk_bytes // 2)
            if not data:
                break
            yield data
