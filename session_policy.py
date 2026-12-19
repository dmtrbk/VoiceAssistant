# session_policy.py
# Правила сессии внимания без микрофона, Vosk и Piper.
# assistant.py вызывает эти функции; тесты проверяют их напрямую.


def attention_timeout_sec(
    *,
    media_on: bool,
    has_pending: bool,
    timeout: float = 12.0,
    timeout_music: float = 5.0,
) -> float:
    """Секунды до сна: при медиа короче, пока ждём слот — не короче обычного."""
    current = timeout_music if media_on else timeout
    if has_pending:
        current = max(current, timeout)
    return current


def should_expire_attention(
    *,
    is_active: bool,
    is_speaking: bool,
    is_thinking: bool,
    in_context: bool,
    idle_for: float,
    timeout_sec: float,
) -> bool:
    """Пора ли уходить в idle. Поток timeout_monitor только вызывает это."""
    if not is_active or is_speaking or is_thinking or in_context:
        return False
    return idle_for > timeout_sec


def echo_tail_sec(
    *,
    awaiting_followup: bool,
    session_active: bool,
    idle_tail: float,
    wake_tail: float,
    reply_tail: float,
) -> float:
    """Сколько секунд после своей озвучки не слушать микрофон.

    После «Да?» хвост короткий, иначе команда без имени пропадает.
    После ответа в сессии хвост длиннее: колонки ещё доигрывают фразу.
    """
    if awaiting_followup:
        return wake_tail
    if session_active:
        return reply_tail
    return idle_tail


def is_post_reply_fragment(
    text: str,
    *,
    has_wake: bool,
    awaiting_followup: bool,
    seconds_since_speech: float,
    window_sec: float,
    max_words: int = 3,
    is_command: bool = False,
) -> bool:
    """Обрывок без имени вскоре после своего ответа — не реплика в модель.

    После «Да?» короткая команда («включи музыку») остаётся.
    Явная команда навыка, в том числе «нарисуй …», тоже не обрывок.
    """
    if has_wake or awaiting_followup or is_command:
        return False
    if seconds_since_speech < 0 or seconds_since_speech >= window_sec:
        return False
    words = [w for w in (text or "").split() if any(c.isalpha() for c in w)]
    if not words:
        return True
    return len(words) <= max_words


def wake_barge_in_allowed(phrase_rms: float, *, min_rms: float) -> bool:
    """Имя с колонок тихое. Перебить свою речь можно только близким голосом."""
    return float(phrase_rms) >= float(min_rms)


def speech_barge_in_allowed(phrase_rms: float, partial: str, *, min_rms: float) -> bool:
    """Новая близкая речь во время ответа обрывает TTS, не дожидаясь конца фразы."""
    text = (partial or "").strip()
    if len(text) < 4:
        return False
    return float(phrase_rms) >= float(min_rms)


def speak_end_after_stop(*, mute_tail: bool, now: float) -> float:
    """Метка конца своей речи. После barge-in 0: хвост эха не глушит новую фразу."""
    if not mute_tail:
        return 0.0
    return float(now)


def endpoint_silence_ready(
    *,
    partial: str,
    silent_for: float,
    speech_for: float,
    silence_need: float = 0.42,
    speech_need: float = 0.28,
) -> bool:
    """Vosk сам закрывает фразу почти через секунду тишины. Раньше — если речь уже была."""
    if len((partial or "").strip()) < 2:
        return False
    return speech_for >= speech_need and silent_for >= silence_need


def is_speaker_leak(
    phrase_rms: float,
    has_wake: bool,
    *,
    movie_playing: bool,
    session_active: bool,
    is_movie_control: bool,
    min_speech_rms: float,
    ducked_or_playing: bool,
) -> bool:
    """Речь с колонок: тихая песня или громкий фильм без имени активации."""
    if has_wake:
        return False
    if movie_playing:
        if session_active and is_movie_control:
            return False
        return True
    if min_speech_rms <= 0:
        return False
    if not ducked_or_playing:
        return False
    return phrase_rms < min_speech_rms


def voice_stop_goes_to_skill(in_context: bool) -> bool:
    """Голое «стоп» во время игры/FSM — в навык, не аварийное глушение медиа."""
    return bool(in_context)
