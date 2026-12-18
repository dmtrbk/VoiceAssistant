# assistant.py
# Этический каркас всего цикла: robotics_laws.py (0 > 1 > 2 > 3).
# Vosk-цикл не переписывать с нуля. Эхо: mute хвоста + is_self_echo.
# После ответа в сессии хвост ~2 с, обрывок без имени ещё несколько секунд не идёт в модель.
# Barge-in по имени только если кусок громкий: тихое имя с колонок речь не обрывает.
# После «Да?» awaiting_followup: короткий хвост и команда без имени, иначе «включи музыку» пропадает.
# Пауза «мм» не срывает сессию; «что?» повторяет последнюю мысль; каша STT — до 3 уточнений.
# OMP_* до numpy. logging до import commands. Не возвращать «Чем помочь?» в ACTIVATION_PHRASES.

import json
import logging
import os
import queue
import random
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from difflib import get_close_matches

from dotenv import load_dotenv

load_dotenv()

# До import numpy: иначе OpenBLAS/MKL съедают CPU на слабом железе.
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"

import numpy as np
import sounddevice as sd
from vosk import KaldiRecognizer, Model

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    force=True,
)

import commands
from indicator import put_status, run_gui
from player_control import emergency_silence
from skills.movie_skill import is_movie_control_phrase, is_movie_playing
from telegram_listener import start_telegram_listener_thread
from volume_control import VolumeController
from tts_cache import (
    PIPER_EXE,
    PIPER_MODEL,
    get_or_synthesize_wav,
    precache_common_phrases,
    release_temp_wav,
    SYSTEM_CACHE_PHRASES,
)
from runtime_state import (
    bump_session_epoch,
    bump_speak_epoch,
    register_voice_interrupt,
    session_epoch,
    speak_epoch,
)
from session_policy import (
    attention_timeout_sec,
    echo_tail_sec,
    is_post_reply_fragment,
    is_speaker_leak,
    should_expire_attention,
    voice_stop_goes_to_skill,
    wake_barge_in_allowed,
)
from context_manager import clear_active_context, is_in_context
from dialogue_repair import (
    early_dialogue_turn,
    has_pending,
    remember_interrupted,
    remember_spoken,
    reset as reset_dialogue_repair,
    take_no_match,
)
from triggers import (
    is_quick_command,
    is_emergency_stop,
    is_hold_interrupt,
    is_sleep_command,
    is_music_volume_command,
    is_garbled_utterance,
    is_self_echo,
)
from stt import PhraseAudioBuffer, transcribe_audio

WAKE_WORDS = ["джарвис", "умник", "гаврила", "гаврюша"]
SAMPLERATE = 16000


def _wait_for_display(timeout_sec: float = 90.0) -> bool:
    """Ждём X11 :0 (XWayland). Иначе Qt xcb делает fatal и systemd ловит coredump."""
    socket_path = "/tmp/.X11-unix/X0"
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if os.path.exists(socket_path):
            return True
        time.sleep(0.5)
    return False


def _read_positive_float(name: str, default: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


def _read_min_speech_rms() -> float:
    raw = os.getenv("MIN_SPEECH_RMS", "200")
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 200.0


def _read_barge_in_rms() -> float:
    # В логах речь колонок была до RMS ~132. Близкий голос заметно громче.
    raw = os.getenv("BARGE_IN_MIN_RMS", "800")
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 800.0


def _read_audio_input_device() -> int | str | None:
    raw = (os.getenv("AUDIO_INPUT_DEVICE") or os.getenv("INPUT_DEVICE") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return raw


ATTENTION_TIMEOUT = _read_positive_float("ATTENTION_TIMEOUT", 12.0)
ATTENTION_TIMEOUT_MUSIC = _read_positive_float("ATTENTION_TIMEOUT_MUSIC", 5.0)
MIN_SPEECH_RMS = _read_min_speech_rms()
BARGE_IN_MIN_RMS = _read_barge_in_rms()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "model")

AUDIO_QUEUE_MAX = 80  # ~10 с аудио при blocksize=2000 / 16 кГц
audio_queue: queue.Queue[bytes] = queue.Queue(maxsize=AUDIO_QUEUE_MAX)
recognizer_lock = threading.Lock()
volume_ctrl = VolumeController()

is_speaking = False
MUTE_SPEECH = False
is_thinking = False  # пока Groq/навык думает — не гасить сессию по тайм-ауту
_thinking_lock = threading.Lock()
_thinking_count = 0
playback_interrupted = False
is_active = False
awaiting_followup = False  # после «Да?» ждём команду; не глушить её хвостом эха
last_active_time = 0.0
last_speak_end_time = 0.0
last_spoken_text = ""
play_process = None

# Очередь предложений: is_speaking не падает между фразами Groq, иначе Vosk слышит колонки.
# Воркер один на процесс; Piper следующего куска идёт, пока paplay играет текущий.
_tts_lock = threading.Lock()
_tts_queue: queue.Queue = queue.Queue()
_tts_worker_running = False
_tts_generation = 0

ECHO_TAIL_SEC = 2.2  # вне сессии колонки ещё играют
ECHO_TAIL_AFTER_WAKE_SEC = 0.35  # после «Да?» пользователь сразу говорит команду
ECHO_TAIL_AFTER_REPLY_SEC = 2.0  # после своего ответа в сессии
POST_TTS_FRAGMENT_SEC = 8.0  # обрывок без имени не в модель; утро 18.12 было на ~7 с
SELF_ECHO_WINDOW_SEC = ATTENTION_TIMEOUT

ACTIVATION_PHRASES = [
    "Да?",
    "Слушаю.",
    "Здесь.",
    "На связи.",
]

phrase_audio_buffer: PhraseAudioBuffer | None = None


def clear_audio_queue():
    while not audio_queue.empty():
        try:
            audio_queue.get_nowait()
        except queue.Empty:
            break


def _reset_recognizer(recognizer) -> None:
    # Буфер чистим и без распознавателя: Telegram и CLI зовут стоп с recognizer=None,
    # иначе хвост отменённой фразы приедет в Whisper вместе со следующей.
    if phrase_audio_buffer is not None:
        phrase_audio_buffer.clear()
    if recognizer is None:
        return
    with recognizer_lock:
        recognizer.Reset()


def _strip_wake(text: str, wake: str | None) -> str:
    if not wake:
        return text
    cleaned = normalize_wake_text(text)
    stripped = re.sub(rf"\b{re.escape(wake)}\b", " ", cleaned)
    return re.sub(r"\s+", " ", stripped).strip()


def stop_speaking(to_idle=True):
    """Принудительно останавливает озвучку и очищает аудио-очередь"""
    global is_speaking, playback_interrupted, play_process, last_speak_end_time
    global _tts_generation

    proc = None
    remaining_items = []
    spoken_now = ""
    with _tts_lock:
        _tts_generation += 1
        bump_speak_epoch()
        playback_interrupted = True
        is_speaking = False
        last_speak_end_time = time.time()
        spoken_now = last_spoken_text
        while True:
            try:
                item = _tts_queue.get_nowait()
                if item and item[0]:
                    remaining_items.append(str(item[0]).strip())
            except queue.Empty:
                break
        proc = play_process
        play_process = None

    if proc is not None:
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            pass

    if not to_idle:
        if remaining_items:
            remember_interrupted(" ".join(remaining_items))
        elif spoken_now:
            remember_interrupted(spoken_now)

    clear_audio_queue()
    if to_idle:
        put_status("idle")


def _tts_wav_path() -> str:
    name = f"tts_{uuid.uuid4().hex}.wav"
    if os.path.exists("/dev/shm"):
        return os.path.join("/dev/shm", name)
    return os.path.join(BASE_DIR, name)


def _synth_item(text: str, gen: int) -> tuple[str, bool, int] | None:
    if gen != _tts_generation or playback_interrupted:
        return None
    path = _tts_wav_path()
    try:
        audio_file, was_cached = get_or_synthesize_wav(text, path)
    except Exception as exc:
        logging.error(f"[TTS] Ошибка озвучки Piper TTS: {exc}")
        return None
    if gen != _tts_generation or playback_interrupted:
        release_temp_wav(audio_file, was_cached)
        return None
    if not audio_file or not os.path.exists(audio_file):
        logging.error("[TTS] Аудиофайл не был создан.")
        return None
    return audio_file, was_cached, gen


def _mark_tts_idle() -> None:
    """Очередь пуста и Groq уже не пишет — можно снова слушать. Воркер не гасим."""
    global is_speaking, last_active_time, last_speak_end_time
    with _tts_lock:
        if not _tts_queue.empty() or play_process is not None:
            return
        if is_thinking or not is_speaking:
            return
        is_speaking = False
        last_speak_end_time = time.time()
        last_active_time = time.time()
        interrupted = playback_interrupted
    # Не чистить mic-очередь и не Reset-ить Vosk: похвала часто начинается
    # в хвосте фразы. Эхо отсечёт is_self_echo, а Reset съедал живую реплику.
    if not interrupted:
        put_status("listening" if is_active else "idle")


def _play_prepared(path: str, was_cached: bool, gen: int) -> subprocess.Popen | None:
    """Стартует paplay и возвращает процесс, либо None если фразу уже отменили."""
    global play_process
    try:
        proc = subprocess.Popen(
            ["paplay", path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        logging.error(f"[TTS] Ошибка запуска paplay: {exc}")
        release_temp_wav(path, was_cached)
        return None

    with _tts_lock:
        if gen != _tts_generation or playback_interrupted:
            play_process = None
            abandon = True
        else:
            play_process = proc
            abandon = False

    if abandon:
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            pass
        release_temp_wav(path, was_cached)
        return None
    return proc


def _wait_play(proc: subprocess.Popen | None, path: str, was_cached: bool) -> None:
    global play_process
    if proc is None:
        return
    try:
        proc.wait()
    except Exception:
        pass
    with _tts_lock:
        if play_process is proc:
            play_process = None
    release_temp_wav(path, was_cached)


def _tts_worker() -> None:
    """Долгоживущий воркер: один Piper, один paplay. Следующий кусок синтезируется во время игры."""
    global _tts_worker_running
    prepared: tuple[str, bool, int] | None = None
    leftover: tuple[str, int] | None = None
    mute_waited = False
    try:
        while True:
            if prepared is None:
                if leftover is not None:
                    text, gen = leftover
                    leftover = None
                else:
                    try:
                        text, gen = _tts_queue.get(timeout=0.2)
                    except queue.Empty:
                        if not is_thinking:
                            _mark_tts_idle()
                        continue
                if gen != _tts_generation or playback_interrupted:
                    leftover = None
                    continue
                if MUTE_SPEECH:
                    if not mute_waited:
                        time.sleep(0.4)
                        mute_waited = True
                    continue
                prepared = _synth_item(text, gen)
                if prepared is None:
                    continue

            path, was_cached, gen = prepared
            prepared = None
            if gen != _tts_generation or playback_interrupted:
                leftover = None
                release_temp_wav(path, was_cached)
                continue

            proc = _play_prepared(path, was_cached, gen)
            prefetch = None
            if proc is not None:
                try:
                    prefetch = _tts_queue.get_nowait()
                except queue.Empty:
                    pass
            if prefetch is not None:
                ptext, pgen = prefetch
                if pgen == _tts_generation and not playback_interrupted and not MUTE_SPEECH:
                    # paplay уже играет — Piper следующего куска параллельно.
                    prepared = _synth_item(ptext, pgen)
                elif pgen == _tts_generation:
                    leftover = prefetch
            _wait_play(proc, path, was_cached)
    finally:
        with _tts_lock:
            _tts_worker_running = False


def speak(text, recognizer=None):
    """Кладёт фразу в очередь TTS. Несколько вызовов подряд — одна сессия без дыр для эха."""
    global is_speaking, playback_interrupted, last_spoken_text, _tts_worker_running
    if not text:
        return

    logging.info(f"Ассистент: {text}")
    if MUTE_SPEECH:
        remember_spoken(text)
        return

    put_status("speaking")

    start_worker = False
    with _tts_lock:
        if is_speaking and not playback_interrupted:
            last_spoken_text = (last_spoken_text + " " + text).strip()
        else:
            last_spoken_text = text
            playback_interrupted = False
        spoken_snapshot = last_spoken_text
        is_speaking = True
        gen = _tts_generation
        _tts_queue.put((text, gen))
        if not _tts_worker_running:
            _tts_worker_running = True
            start_worker = True

    remember_spoken(spoken_snapshot)
    if start_worker:
        threading.Thread(target=_tts_worker, daemon=True, name="tts-worker").start()


def wake_session() -> None:
    """Имя активации: зелёная сессия и приглушение плеера."""
    global is_active
    is_active = True
    reset_dialogue_repair(keep_replayable=True, keep_pending=True)
    put_status("listening")
    volume_ctrl.duck()


def go_idle(*, stop_tts: bool = False):
    """Полный сон сессии: idle, сброс переспроса, музыка обратно."""
    global is_active, awaiting_followup
    bump_session_epoch()
    if stop_tts:
        stop_speaking(to_idle=True)
    is_active = False
    awaiting_followup = False
    reset_dialogue_repair()
    clear_active_context(call_on_exit=True, speak_callback=speak)
    put_status("idle")
    volume_ctrl.restore()


def keep_session_alive():
    """Сессия остаётся слушать, таймер внимания обновляется."""
    global is_active, last_active_time
    is_active = True
    last_active_time = time.time()
    put_status("listening")


def handle_emergency_stop(recognizer):
    """«стоп»: гасим TTS, медиа и сессию."""
    stop_speaking(to_idle=True)
    emergency_silence()
    _reset_recognizer(recognizer)
    go_idle()
    logging.info("[Сессия] Аварийная остановка.")


def handle_sleep(recognizer):
    """«спать» / «отбой»: сессия в idle, медиа не трогаем."""
    stop_speaking(to_idle=True)
    _reset_recognizer(recognizer)
    go_idle()
    logging.info("[Сессия] Команда сна. Возврат в ожидание.")


def handle_hold_interrupt(recognizer):
    """«замолчи»: стоп TTS, сессия жива, дакинг не снимаем."""
    stop_speaking(to_idle=False)
    _reset_recognizer(recognizer)
    keep_session_alive()
    logging.info("[Сессия] Прерывание речи, слушаю дальше.")


def is_recent_self_echo(text: str) -> bool:
    """Своя озвучка или её хвост с колонок — не команда."""
    if not last_spoken_text or not text:
        return False
    if is_speaking:
        return is_self_echo(text, last_spoken_text)
    if time.time() - last_speak_end_time > SELF_ECHO_WINDOW_SEC:
        return False
    return is_self_echo(text, last_spoken_text)


_WAKE_FIXES = (
    # Джарвис
    ("дарвис", "джарвис"),
    ("жарис", "джарвис"),
    ("жарвис", "джарвис"),
    ("джарвиса", "джарвис"),
    ("джарвису", "джарвис"),
    ("джарвисе", "джарвис"),
    ("джарвисом", "джарвис"),
    ("джарви", "джарвис"),
    ("джарвиз", "джарвис"),
    ("дярвис", "джарвис"),

    # Умник
    ("умника", "умник"),
    ("умнику", "умник"),
    ("умником", "умник"),
    ("умнике", "умник"),

    # Гаврила
    ("гаврило", "гаврила"),
    ("гаврилы", "гаврила"),
    ("гавриле", "гаврила"),
    ("гаврилу", "гаврила"),
    ("гаврилой", "гаврила"),
    ("гаврилом", "гаврила"),
    ("гаврилла", "гаврила"),
    ("гаврилка", "гаврила"),
    ("гаврик", "гаврила"),
    ("гаврика", "гаврила"),
    ("гаврику", "гаврила"),
    ("гавриком", "гаврила"),
    ("гавриил", "гаврила"),
    ("гавриила", "гаврила"),
    ("гавриилу", "гаврила"),
    ("гавриилом", "гаврила"),
    ("гав рила", "гаврила"),
    ("гав рилу", "гаврила"),
    ("гав рило", "гаврила"),

    # Гаврюша (ошибки Vosk из-за отсутствия в базовом словаре)
    ("гав рюша", "гаврюша"),
    ("гав рюше", "гаврюша"),
    ("гав рюшу", "гаврюша"),
    ("гав рюши", "гаврюша"),
    ("гав рюшей", "гаврюша"),
    ("гав рюш", "гаврюша"),
    ("гав руша", "гаврюша"),
    ("гав руше", "гаврюша"),
    ("гав рушу", "гаврюша"),
    ("гав руши", "гаврюша"),
    ("гав руш", "гаврюша"),
    ("гав душа", "гаврюша"),
    ("гав душе", "гаврюша"),
    ("гав душу", "гаврюша"),
    ("гав люша", "гаврюша"),
    ("гав люше", "гаврюша"),
    ("гав люшу", "гаврюша"),
    ("гав юша", "гаврюша"),
    ("гав уша", "гаврюша"),
    ("гав уши", "гаврюша"),
    ("гаврюше", "гаврюша"),
    ("гаврюшу", "гаврюша"),
    ("гаврюши", "гаврюша"),
    ("гаврюшей", "гаврюша"),
    ("гаврюш", "гаврюша"),
    ("гавруша", "гаврюша"),
    ("гавруше", "гаврюша"),
    ("гаврушу", "гаврюша"),
    ("гавруш", "гаврюша"),
    ("гарюша", "гаврюша"),
    ("гарюше", "гаврюша"),
    ("гарюшу", "гаврюша"),
    ("горюша", "гаврюша"),
    ("горюше", "гаврюша"),
    ("горюшу", "гаврюша"),
    ("лавроша", "гаврюша"),
    ("лавруша", "гаврюша"),
    ("гаврюк", "гаврюша"),
)

# Обычные русские слова. Только если это начало короткой реплики, иначе будят песню.
_WAKE_FIXES_RISKY = (
    ("сервис", "джарвис"),
    ("говорила", "гаврила"),
    ("говорили", "гаврила"),
    ("говорило", "гаврила"),
    ("горилла", "гаврила"),
    ("горила", "гаврила"),
    ("глафира", "гаврюша"),
    ("глафиру", "гаврюша"),
    ("говорю же", "гаврюша"),
    ("говори уже", "гаврюша"),
    ("говорит уже", "гаврюша"),
    ("говори же", "гаврюша"),
    ("говори уж", "гаврюша"),
    ("говорить уже", "гаврюша"),
)


def _apply_wake_fixes(cleaned: str, fixes: tuple[tuple[str, str], ...]) -> str:
    for src, dst in fixes:
        if " " in src and src in cleaned:
            cleaned = cleaned.replace(src, dst)
    for src, dst in fixes:
        if " " not in src:
            cleaned = re.sub(rf"\b{re.escape(src)}\b", dst, cleaned)
    return cleaned


def normalize_wake_text(text: str) -> str:
    cleaned = (text or "").lower().replace("ё", "е").strip()
    cleaned = _apply_wake_fixes(cleaned, _WAKE_FIXES)
    words = cleaned.split()
    if words and len(words) <= 2:
        first = words[0]
        for src, dst in _WAKE_FIXES_RISKY:
            if " " in src:
                if cleaned == src or cleaned.startswith(src + " "):
                    cleaned = cleaned.replace(src, dst, 1)
                    break
            elif first == src:
                words[0] = dst
                cleaned = " ".join(words)
                break
    return cleaned


def get_wake_word(text: str) -> str | None:
    cleaned_text = normalize_wake_text(text)

    for word in WAKE_WORDS:
        if re.search(rf"\b{re.escape(word)}\b", cleaned_text):
            return word

    words = cleaned_text.split()
    if words:
        matches = get_close_matches(words[0], WAKE_WORDS, n=1, cutoff=0.72)
        if matches:
            return matches[0]
    return None


def _begin_thinking() -> None:
    global is_thinking, _thinking_count
    with _thinking_lock:
        _thinking_count += 1
        is_thinking = True


def _end_thinking() -> None:
    global is_thinking, _thinking_count
    with _thinking_lock:
        _thinking_count = max(0, _thinking_count - 1)
        is_thinking = _thinking_count > 0


def execute_command_async(cmd_text, safe_speak_func):
    """Асинхронный запуск выполнения команды в фоновом потоке, чтобы не блокировать STТ."""
    def run():
        global last_active_time, is_active

        was_active = is_active
        is_quick = is_quick_command(cmd_text)
        epoch = speak_epoch()
        cmd_session = session_epoch()

        def gated_speak(text):
            if epoch != speak_epoch():
                return
            safe_speak_func(text)

        # Если команда быстрая, передаем пустую функцию вместо озвучки (блокируем синтез Piper)
        active_speak = (lambda text: None) if is_quick else gated_speak

        put_status("thinking")
        _begin_thinking()
        try:
            should_sleep = commands.execute(
                cmd_text,
                active_speak,
                alert_speak=safe_speak_func,
                skip_early=True,
            )
        finally:
            _end_thinking()
        if cmd_session != session_epoch():
            return
        last_active_time = time.time()

        if should_sleep:
            go_idle()
            logging.info("[Сессия] Прощание. Уход в сон.")
            return

        # Быстрая команда не гасит сессию, если она уже была активна.
        # Громкость плеера восстанавливаем только при уходе в idle.
        if is_quick:
            if was_active:
                is_active = True
                last_active_time = time.time()
                if not is_speaking:
                    put_status("listening")
            else:
                is_active = False
                put_status("idle")
                if not is_music_volume_command(cmd_text):
                    volume_ctrl.restore()
        else:
            if not is_speaking:
                put_status("listening" if is_active else "idle")

    threading.Thread(target=run, daemon=True).start()


def on_remote_voice_interrupt(kind: str) -> None:
    """Telegram/CLI: те же стоп / замолчи / спать, что в цикле Vosk."""
    if kind == "hold":
        handle_hold_interrupt(None)
    elif kind == "stop":
        handle_emergency_stop(None)
    elif kind == "sleep":
        handle_sleep(None)


def is_music_leak(
    phrase_rms: float,
    detected_wake_word: str | None,
    text: str = "",
) -> bool:
    """Речь с колонок: тихая песня или громкий диалог фильма без имени активации."""
    return is_speaker_leak(
        phrase_rms,
        bool(detected_wake_word),
        movie_playing=is_movie_playing(),
        session_active=is_active,
        is_movie_control=is_movie_control_phrase(text),
        min_speech_rms=MIN_SPEECH_RMS,
        ducked_or_playing=volume_ctrl.is_ducked_or_playing(),
    )


def timeout_monitor():
    """Фоновый мониторинг времени ожидания команды с учетом воспроизведения музыки."""
    global is_active, is_speaking, is_thinking, last_active_time
    while True:
        time.sleep(0.5)
        media_on = volume_ctrl.is_ducked_or_playing() or is_movie_playing()
        current_timeout = attention_timeout_sec(
            media_on=media_on,
            has_pending=has_pending(),
            timeout=ATTENTION_TIMEOUT,
            timeout_music=ATTENTION_TIMEOUT_MUSIC,
        )
        idle_for = time.time() - last_active_time
        if should_expire_attention(
            is_active=is_active,
            is_speaking=is_speaking,
            is_thinking=is_thinking,
            in_context=is_in_context(),
            idle_for=idle_for,
            timeout_sec=current_timeout,
        ):
            go_idle(stop_tts=True)
            logging.info(
                f"[Система] Время ожидания истекло ({current_timeout:g} с). Возврат в спящий режим."
            )


def _start_runtime_services() -> None:
    """Telegram, автоторговля и восстановление таймеров — только после старта, не с импорта."""
    register_voice_interrupt(on_remote_voice_interrupt)
    start_telegram_listener_thread()
    try:
        from skills import timer_skill

        timer_skill.start_background(speak)
    except Exception as exc:
        logging.warning("[Система] Таймеры: %s", exc)
    try:
        from plugin_host import start_markets

        start_markets()
    except Exception as exc:
        logging.warning("[Система] Торговля: %s", exc)


def main():
    """Основной рабочий цикл ассистента"""
    global is_active, last_active_time, awaiting_followup, phrase_audio_buffer

    if not os.path.exists(MODEL_PATH):
        logging.critical(f"Папка с моделью Vosk не найдена по пути: {MODEL_PATH}")
        return
        
    if not os.path.exists(PIPER_EXE):
        logging.critical(f"Исполняемый файл Piper не найден по пути: {PIPER_EXE}.")
        return
    if not os.path.exists(PIPER_MODEL):
        logging.critical(f"Модель Piper не найдена по пути: {PIPER_MODEL}.")
        return

    _start_runtime_services()

    vosk_model = Model(MODEL_PATH)
    recognizer = KaldiRecognizer(vosk_model, SAMPLERATE)
    phrase_audio_buffer = PhraseAudioBuffer(sample_rate=SAMPLERATE)

    # Один воркер: реплики уточняются по очереди и не обгоняют друг друга.
    refine_queue: queue.Queue[tuple[bytes, str, str | None, int]] = queue.Queue(maxsize=4)
    
    logging.info(
        f"[Система] Ассистент готов. Позовите: {', '.join(WAKE_WORDS)}. "
        f"Тайм-аут внимания: {ATTENTION_TIMEOUT:g} с (при музыке: {ATTENTION_TIMEOUT_MUSIC:g} с)."
    )
    is_active = False
    last_active_time = 0.0

    def safe_speak(text):
        speak(text, recognizer)

    def prompt_repair():
        global last_active_time
        line, release = take_no_match()
        safe_speak(line)
        last_active_time = time.time()
        if release:
            go_idle()

    def dispatch_phrase(phrase: str) -> None:
        global awaiting_followup, last_active_time
        early = early_dialogue_turn(phrase)
        if early is not None:
            kind, reply = early
            if kind == "speak" and reply:
                awaiting_followup = False
                safe_speak(reply)
            last_active_time = time.time()
            return
        if is_garbled_utterance(phrase):
            prompt_repair()
            return
        awaiting_followup = False
        execute_command_async(phrase, safe_speak)

    def speak_activation() -> None:
        global awaiting_followup, last_active_time
        awaiting_followup = True
        last_active_time = time.time()
        phrase = random.choice(ACTIVATION_PHRASES)
        # speak() только кладёт в очередь — цикл Vosk не блокируем.
        safe_speak(phrase)

    def route_phrase(phrase: str, detected_wake_word: str | None) -> None:
        """Куда уходит готовая фраза. Зовётся и из цикла Vosk, и из потока уточнения."""
        if is_active:
            if detected_wake_word and not phrase:
                speak_activation()
            else:
                dispatch_phrase(phrase)
        elif detected_wake_word:
            if phrase and is_quick_command(phrase):
                execute_command_async(phrase, safe_speak)
            else:
                wake_session()
                if phrase:
                    dispatch_phrase(phrase)
                else:
                    speak_activation()

    def refine_once(captured_audio: bytes, vosk_text: str, wake: str | None, epoch: int) -> None:
        # Без thinking монитор внимания успел бы усыпить сессию прямо на уточнении.
        _begin_thinking()
        try:
            final_text = transcribe_audio(
                captured_audio, fallback_text=vosk_text, sample_rate=SAMPLERATE
            )
        finally:
            _end_thinking()
        if epoch != session_epoch():
            logging.info(f"[STT] Сессия уже сброшена, фраза не пойдёт в навыки: '{final_text}'")
            return
        whisper_wake = get_wake_word(final_text) if wake else None
        wake_to_strip = whisper_wake or wake
        phrase = _strip_wake(final_text, wake_to_strip) if wake_to_strip else final_text
        route_phrase(phrase, wake)

    def refine_worker() -> None:
        """Whisper отдельным потоком: пока он отвечает, микрофон слушают дальше."""
        while True:
            item = refine_queue.get()
            try:
                refine_once(*item)
            except Exception as exc:
                # Воркер один на процесс: умрёт — уточнения молча пропадут до перезапуска.
                logging.error(f"[STT] Поток уточнения не справился с фразой: {exc}")

    def audio_callback(indata, frames, time_info, status):
        chunk = bytes(indata)
        try:
            audio_queue.put_nowait(chunk)
            return
        except queue.Full:
            pass
        try:
            audio_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            audio_queue.put_nowait(chunk)
        except queue.Full:
            pass

    # Запускаем фоновый монитор тайм-аута внимания
    threading.Thread(target=timeout_monitor, daemon=True).start()
    threading.Thread(target=refine_worker, daemon=True, name="stt-refine").start()

    current_phrase_max_rms = 0.0
    input_device = _read_audio_input_device()
    if input_device is not None:
        logging.info(f"[Аудио] Используется устройство ввода: {input_device}")

    with sd.RawInputStream(
        samplerate=SAMPLERATE,
        blocksize=2000,
        dtype="int16",
        channels=1,
        callback=audio_callback,
        device=input_device,
    ):
        while True:
            data = audio_queue.get()

            # Уровень энергии текущего аудио-фрейма
            chunk_samples = np.frombuffer(data, dtype=np.int16)
            chunk_rms = float(np.sqrt(np.mean(chunk_samples.astype(np.float32) ** 2))) if len(chunk_samples) > 0 else 0.0

            # После «Да?» короткий хвост. В зелёной сессии тоже короткий:
            # иначе «молодец» сразу после ответа попадает в 2.2 с глухоты.
            echo_tail = echo_tail_sec(
                awaiting_followup=awaiting_followup,
                session_active=is_active,
                idle_tail=ECHO_TAIL_SEC,
                wake_tail=ECHO_TAIL_AFTER_WAKE_SEC,
                reply_tail=ECHO_TAIL_AFTER_REPLY_SEC,
            )
            if time.time() - last_speak_end_time < echo_tail:
                _reset_recognizer(recognizer)
                current_phrase_max_rms = 0.0
                continue

            # 1. Обработка завершенных реплик с блокировкой
            is_accepted = False
            with recognizer_lock:
                is_accepted = recognizer.AcceptWaveform(data)

            if is_accepted:
                # Последний чанк фразы тоже входит в оценку громкости и в аудиобуфер
                phrase_rms = max(current_phrase_max_rms, chunk_rms)
                current_phrase_max_rms = 0.0
                phrase_audio_buffer.add_chunk(data, has_speech=True)
                captured_audio = phrase_audio_buffer.get_and_reset()

                with recognizer_lock:
                    raw_result = recognizer.Result()
                try:
                    res = json.loads(raw_result)
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    logging.warning("[Vosk] Повреждённый результат: %s", exc)
                    _reset_recognizer(recognizer)
                    continue
                if not isinstance(res, dict):
                    continue
                text = res.get("text", "").lower().strip()
                if not text:
                    continue

                detected_wake_word = get_wake_word(text)

                # Фильтр до сессионных команд: иначе «стоп» из текста песни гасит медиа.
                if is_music_leak(phrase_rms, detected_wake_word, text):
                    logging.info(
                        f"[Аудиофильтр] Отсечена речь колонок "
                        f"(RMS: {phrase_rms:.1f}). Текст: '{text}'"
                    )
                    continue

                logging.info(f"[Распознано] {text}")

                # Сессионные команды: авария / сон / стоп TTS. «тишина» сюда не входит.
                if is_emergency_stop(text):
                    if voice_stop_goes_to_skill(is_in_context()):
                        phrase = _strip_wake(text, detected_wake_word) or text
                        stop_speaking(to_idle=False)
                        keep_session_alive()
                        execute_command_async(phrase, safe_speak)
                    else:
                        handle_emergency_stop(recognizer)
                    continue

                if is_sleep_command(text):
                    handle_sleep(recognizer)
                    continue

                if is_hold_interrupt(text):
                    handle_hold_interrupt(recognizer)
                    continue

                echo_text = _strip_wake(text, detected_wake_word)
                if echo_text and is_recent_self_echo(echo_text):
                    logging.info(f"[Аудиофильтр] Отсечено эхо своей речи: '{text}'")
                    _reset_recognizer(recognizer)
                    continue

                # Во время озвучки: имя только если кусок близкий. Тихое имя с колонок не barge-in.
                if is_speaking:
                    if detected_wake_word and wake_barge_in_allowed(phrase_rms, min_rms=BARGE_IN_MIN_RMS):
                        stop_speaking(to_idle=False)
                        wake_session()
                    elif awaiting_followup:
                        stop_speaking(to_idle=False)
                    else:
                        if detected_wake_word:
                            logging.info(
                                f"[Аудиофильтр] Имя с колонок, barge-in не беру (RMS: {phrase_rms:.1f}). Текст: '{text}'"
                            )
                        _reset_recognizer(recognizer)
                        continue

                fragment = echo_text or text
                if is_post_reply_fragment(
                    fragment,
                    has_wake=bool(detected_wake_word),
                    awaiting_followup=awaiting_followup,
                    seconds_since_speech=time.time() - last_speak_end_time,
                    window_sec=POST_TTS_FRAGMENT_SEC,
                ):
                    logging.info(f"[Аудиофильтр] Обрывок после своей речи, не в модель: '{text}'")
                    _reset_recognizer(recognizer)
                    continue

                # Уточнение фразы через онлайн Groq Whisper для диалога или полной команды.
                # Запрос уходит в refine_worker: в цикле он глушил микрофон на время ответа.
                vosk_phrase = _strip_wake(text, detected_wake_word) if detected_wake_word else text
                if is_active or (detected_wake_word and vosk_phrase):
                    try:
                        refine_queue.put_nowait(
                            (captured_audio, text, detected_wake_word, session_epoch())
                        )
                    except queue.Full:
                        logging.warning("[STT] Очередь уточнения полна, беру текст Vosk.")
                        route_phrase(vosk_phrase, detected_wake_word)
                else:
                    route_phrase(vosk_phrase, detected_wake_word)
            
            # 2. Обработка промежуточных результатов для мгновенного прерывания с блокировкой
            else:
                with recognizer_lock:
                    raw_partial = recognizer.PartialResult()
                try:
                    partial_res = json.loads(raw_partial)
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    logging.warning("[Vosk] Повреждённый partial: %s", exc)
                    continue
                if not isinstance(partial_res, dict):
                    continue
                partial_text = partial_res.get("partial", "").lower().strip()
                
                if partial_text:
                    # Копим RMS только пока Vosk видит речь, а не паузы и музыку между фразами
                    current_phrase_max_rms = max(current_phrase_max_rms, chunk_rms)
                    phrase_audio_buffer.add_chunk(data, has_speech=True)

                    # Короткие обрывки — шум или эхо, не трогаем сессию
                    if len(partial_text) < 4:
                        continue

                    detected_wake_word = get_wake_word(partial_text)
                    if is_music_leak(current_phrase_max_rms, detected_wake_word, partial_text):
                        continue

                    if is_emergency_stop(partial_text):
                        if not voice_stop_goes_to_skill(is_in_context()):
                            handle_emergency_stop(recognizer)
                        continue

                    if is_sleep_command(partial_text):
                        handle_sleep(recognizer)
                        continue

                    if is_hold_interrupt(partial_text):
                        handle_hold_interrupt(recognizer)
                        continue

                    # Имя с колонок тихое — не обрываем речь, ждём более громкий кусок.
                    if is_speaking and detected_wake_word:
                        if wake_barge_in_allowed(current_phrase_max_rms, min_rms=BARGE_IN_MIN_RMS):
                            stop_speaking(to_idle=False)
                            wake_session()
                        continue
                else:
                    current_phrase_max_rms = 0.0
                    phrase_audio_buffer.add_chunk(data, has_speech=False)


if __name__ == "__main__":
    import argparse
    from cli import run_cli_with_gui, run_interactive_loop

    parser = argparse.ArgumentParser(description="Голосовой ассистент Джарвис (Manjaro GNOME)")
    parser.add_argument("-c", "--cli", action="store_true", help="Запустить в текстовом консольном режиме (CLI)")
    parser.add_argument("--no-gui", "--headless", action="store_true", help="Запустить голосовой ассистент без графического виджета-сферы")
    parser.add_argument("-m", "--mute", action="store_true", help="Отключить динамики (тихий режим)")
    parser.add_argument("-d", "--debug", "-v", "--verbose", action="store_true", help="Включить подробный режим отладки (DEBUG logging)")

    args, unknown = parser.parse_known_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)

    if args.mute:
        MUTE_SPEECH = True

    # Проверка переменных окружения
    env_cli = os.getenv("CONSOLE_MODE", "false").lower() in ["1", "true", "yes"]
    env_no_gui = os.getenv("GUI_ENABLED", "true").lower() in ["0", "false", "no"]

    if args.cli or env_cli:
        if args.no_gui or env_no_gui:
            run_interactive_loop(mute=args.mute, verbose=args.debug)
        else:
            run_cli_with_gui(mute=args.mute, verbose=args.debug)
        sys.exit(0)

    def hard_shutdown(signum=None, frame=None):
        # Только _exit: stop_speaking / restore / logging в обработчике SIGTERM
        # легко встают на lock (TTS, громкость, журнал) — systemd ждёт TimeoutStopSec
        # и добивает SIGKILL. Громкость поднимется при следующем старте из кэша.
        os._exit(0)

    # SIGTERM при app.exec() сам по себе не убивает процесс — стоит Python-обработчик.
    signal.signal(signal.SIGINT, hard_shutdown)
    signal.signal(signal.SIGTERM, hard_shutdown)

    try:
        # Фоновый прогрев кэша частых фраз
        threading.Thread(
            target=lambda: precache_common_phrases(
                list(dict.fromkeys(ACTIVATION_PHRASES + SYSTEM_CACHE_PHRASES))
            ),
            daemon=True
        ).start()

        if args.no_gui or env_no_gui:
            logging.info("[Система] Запуск в headless-режиме (без GUI)...")
            main()
        else:
            if not _wait_for_display():
                logging.error(
                    "[Система] Дисплей :0 не появился — GUI не поднять. "
                    "Запуск без сферы (voice --no-gui)."
                )
                main()
            else:
                # 1. Запускаем основной поток распознавания Vosk в фоне
                assistant_thread = threading.Thread(target=main, daemon=True)
                assistant_thread.start()

                # 2. На основном потоке запускаем Qt6 GUI
                run_gui(on_signal=hard_shutdown)
    except KeyboardInterrupt:
        try:
            stop_speaking(to_idle=True)
            volume_ctrl.restore()
        except Exception:
            pass
        logging.info("Ассистент выключен.")
