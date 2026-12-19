# stt.py
# Онлайн / гибридное распознавание речи (Groq Whisper Turbo + Vosk)
# Локальный Vosk: wake-words, barge-in стоп-слова, аварийные стопы, оффлайн fallback.
# Groq Whisper: высокоточное распознавание реплик диалога, слотов и сложных команд.

from __future__ import annotations

import io
import logging
import os
import re
import threading
import wave
from typing import Optional

# Паттерны, при наличии которых фраза целиком признается галлюцинацией тишины
_FULL_HALLUCINATION_PATTERNS = (
    r"продолжение следует",
    r"субтитр",
    r"дима торжок",
    r"dima torzok",
    r"спасибо за просмотр",
    r"ставьте лайк",
    r"подписывай",
)
_FULL_HALLUCINATION_RE = re.compile("|".join(_FULL_HALLUCINATION_PATTERNS), flags=re.IGNORECASE)

# Паттерны для вырезания шумов в скобках [музыка], (смех)
_INLINE_NOISE_RE = re.compile(r"\[.*?\]|\(.*?\)")


def clean_whisper_text(text: str) -> str:
    """Очищает результат транскрипции Whisper от шума и галлюцинаций тишины."""
    if not text:
        return ""
    cleaned = text.strip().strip("\"'«»")
    if _FULL_HALLUCINATION_RE.search(cleaned):
        return ""
    if _INLINE_NOISE_RE.search(cleaned):
        cleaned = _INLINE_NOISE_RE.sub(" ", cleaned).strip()
    # Если остались только знаки препинания или пустота
    if not re.search(r"[\wа-яА-ЯёЁ]", cleaned):
        return ""
    return re.sub(r"\s+", " ", cleaned).strip()


def pcm_to_wav(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    channels: int = 1,
    sampwidth: int = 2,
) -> bytes:
    """Упаковывает сырые 16-битные PCM-сэмплы в формат WAV в памяти."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


class PhraseAudioBuffer:
    """
    Кольцевой буфер звука:
    - В покое (нет речи) удерживает последние pre_roll_sec секунд аудио-фона,
      чтобы не обрезать первый слог при активации.
    - При фиксации речи переходит в режим полного накопления.
    - При завершении фразы отдает накопленные байты PCM и сбрасывается.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        pre_roll_sec: float = 1.5,
        max_phrase_sec: float = 15.0,
    ):
        self.sample_rate = sample_rate
        self.bytes_per_sec = sample_rate * 2  # 16-bit mono
        self.pre_roll_bytes = int(pre_roll_sec * self.bytes_per_sec)
        self.max_bytes = int(max_phrase_sec * self.bytes_per_sec)
        self._buffer = bytearray()
        self._has_speech = False
        self._lock = threading.Lock()

    def add_chunk(self, chunk: bytes, has_speech: bool = False) -> None:
        with self._lock:
            self._buffer.extend(chunk)
            if has_speech:
                self._has_speech = True
                if len(self._buffer) > self.max_bytes:
                    self._buffer = self._buffer[-self.max_bytes:]
            elif not self._has_speech:
                if len(self._buffer) > self.pre_roll_bytes:
                    self._buffer = self._buffer[-self.pre_roll_bytes:]

    def get_and_reset(self) -> bytes:
        with self._lock:
            data = bytes(self._buffer)
            self._buffer.clear()
            self._has_speech = False
            return data

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()
            self._has_speech = False


WHISPER_MIN_TIMEOUT = 4.0
WHISPER_MAX_TIMEOUT = 12.0
WHISPER_TIMEOUT_PER_SEC = 0.6


def whisper_timeout(pcm_len: int, sample_rate: int = 16000) -> float:
    """Фиксированные 4 с рвали длинные реплики: буфер копит до 15 с звука,
    а откат на Vosk как раз на длинных фразах даёт кашу вместо текста."""
    audio_sec = pcm_len / float(sample_rate * 2) if sample_rate > 0 else 0.0
    scaled = WHISPER_MIN_TIMEOUT + audio_sec * WHISPER_TIMEOUT_PER_SEC
    return min(WHISPER_MAX_TIMEOUT, scaled)


def transcribe_groq_whisper(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    model: str = "whisper-large-v3-turbo",
    language: str = "ru",
    timeout: Optional[float] = None,
) -> Optional[str]:
    """
    Отправляет аудио в облачный Groq Whisper API.
    Возвращает очищенную строку или None при сбое сети/ошибке.
    """
    # Минимум ~0.35 секунды звука для транскрипции
    min_bytes = int(sample_rate * 2 * 0.35)
    if not pcm_bytes or len(pcm_bytes) < min_bytes:
        return None

    if timeout is None:
        timeout = whisper_timeout(len(pcm_bytes), sample_rate=sample_rate)

    try:
        from skills.groq_client import get_client

        client = get_client()
        if client is None:
            return None

        wav_data = pcm_to_wav(pcm_bytes, sample_rate=sample_rate)
        # Без своего timeout берётся клиентский read=45 с: реплика зависла бы до минуты.
        response = client.audio.transcriptions.create(
            model=model,
            file=("speech.wav", io.BytesIO(wav_data), "audio/wav"),
            language=language,
            response_format="text",
            timeout=timeout,
        )
        raw_text = response if isinstance(response, str) else getattr(response, "text", str(response))
        cleaned = clean_whisper_text(raw_text)
        return cleaned or None
    except Exception as exc:
        logging.warning("[STT Groq] Ошибка транскрипции Whisper: %s", exc)
        return None


def trim_pcm_silence(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    *,
    rms_floor: float = 350.0,
    pad_sec: float = 0.12,
) -> bytes:
    """Срезает тишину по краям, чтобы Whisper не возил пустой преролл."""
    if not pcm_bytes or len(pcm_bytes) < 4:
        return pcm_bytes
    import array

    samples = array.array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)])
    if not samples:
        return pcm_bytes
    window = max(1, int(sample_rate * 0.02))
    pad = int(sample_rate * pad_sec)

    def loud(index: int) -> bool:
        chunk = samples[index : index + window]
        if not chunk:
            return False
        acc = 0
        for value in chunk:
            acc += value * value
        return (acc / len(chunk)) ** 0.5 >= rms_floor

    start = 0
    while start + window < len(samples) and not loud(start):
        start += window
    end = len(samples)
    while end - window > start and not loud(end - window):
        end -= window
    start = max(0, start - pad)
    end = min(len(samples), end + pad)
    if end - start < int(sample_rate * 0.2):
        return pcm_bytes
    return samples[start:end].tobytes()


def vosk_command_confident(text: str) -> bool:
    """Короткая известная команда: Vosk уже годится, Whisper только добавит задержку."""
    from triggers import (
        is_emergency_stop,
        is_hold_interrupt,
        is_quick_command,
        is_sleep_command,
        normalize_utterance,
    )

    clean = normalize_utterance(text)
    if not clean:
        return False
    if is_quick_command(clean) or is_emergency_stop(clean) or is_hold_interrupt(clean) or is_sleep_command(clean):
        return True
    words = clean.split()
    if len(words) > 4:
        return False
    known = (
        "погода", "который час", "сколько времени", "который час сейчас",
        "включи свет", "выключи свет", "включи музыку", "выключи музыку",
        "какая погода", "спасибо", "пока", "до свидания",
    )
    return any(item in clean for item in known)


def transcribe_audio(
    pcm_bytes: bytes,
    fallback_text: str = "",
    sample_rate: int = 16000,
) -> str:
    """
    Распознает аудио:
    1. Короткая уверенная команда Vosk — без Whisper.
    2. Иначе гибрид: Groq Whisper, при сбое — текст Vosk.
    """
    try:
        from skill_settings import is_online_stt_enabled

        if fallback_text and vosk_command_confident(fallback_text):
            logging.info("[STT] Команда Vosk без Whisper: '%s'", fallback_text)
            return fallback_text

        if is_online_stt_enabled():
            trimmed = trim_pcm_silence(pcm_bytes, sample_rate=sample_rate)
            online_result = transcribe_groq_whisper(trimmed, sample_rate=sample_rate)
            if online_result:
                logging.info("[STT Groq Whisper] '%s' (Vosk: '%s')", online_result, fallback_text)
                return online_result
            if fallback_text:
                logging.info("[STT Fallback] Whisper не дал результат, используем Vosk: '%s'", fallback_text)
    except Exception as exc:
        logging.warning("[STT] Сбой онлайн распознавания: %s", exc)

    return fallback_text
