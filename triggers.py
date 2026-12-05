# Общие голосовые триггеры, чтобы assistant и навыки не расходились.
#
# Таксономия фраз (у «тишина» ровно одно значение — стоп музыки):
#   emergency  «стоп»              — полная авария: TTS, медиа, сессия
#   hold       «замолчи» и др.     — стоп TTS, сессия жива, музыка приглушена
#   sleep      «спать» / «отбой»   — сессия в idle, громкость плеера назад
#   media stop «тишина» и др.      — навык Audacious, не путать с hold
# is_stop_command убран: это был алиас emergency. Не возвращать.

from difflib import SequenceMatcher
import re

QUICK_TRIGGERS = [
    "громче",
    "тише",
    "громкость плюс",
    "громкость минус",
    "следующий",
    "предыдущий",
    "вперед",
    "назад",
    "дальше",
    "прошлый трек",
    "следующий трек",
    "трек",
    "пауза",
    "плей",
    "играй",
    "возобнови",
    "выключи музыку",
    "выруби музыку",
    "останови музыку",
    "тишина",
]

# Полная авария. Не класть сюда «замолчи» — это hold, сессия должна жить.
EMERGENCY_TRIGGERS = ["стоп"]

# Прервать озвучку, остаться в сессии. «тишина» сюда не входит.
HOLD_TRIGGERS = ["замолчи", "подожди", "хватит говорить"]

# Уснуть. Не использовать голое «выключись» — путается с «выключи» у Audacious/System.
SLEEP_TRIGGERS = ["спать", "отбой", "все хватит"]

MUSIC_VOLUME_HINTS = [
    "музыка", "музыку", "музыки", "плеер", "плеера", "плеере",
    "трек", "трека", "песн", "радио",
]

_COMPOUND_SPLIT = re.compile(r"\s+(?:и|а также|потом|затем)\s+")

MEDIA_CONTROL_HINTS = [
    "следующий", "предыдущий", "вперед", "назад", "дальше",
    "трек", "пауза", "плей", "играй", "возобнови", "тишина",
]

# Короткое междометие без смысла. «а» ещё и OIR («а?») — см. dialogue_repair.
FILLER_PHRASES = {
    "а",
    "м",
    "мм",
    "эм",
    "э",
    "ну",
    "угу",
    "ээ",
    "м-м",
    "э-э",
}


def normalize_utterance(text: str) -> str:
    """Нижний регистр, ё→е, без пунктуации (дефис в «м-м» сохраняем)."""
    lowered = (text or "").lower().replace("ё", "е")
    cleaned = re.sub(r"[^\w\s-]", " ", lowered, flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _contains_any(text: str, phrases) -> bool:
    lowered = normalize_utterance(text)
    if not lowered:
        return False
    for phrase in phrases:
        needle = normalize_utterance(phrase)
        if not needle:
            continue
        if " " in needle:
            if needle in lowered:
                return True
            continue
        if re.search(rf"(?<![\w-]){re.escape(needle)}(?![\w-])", lowered, flags=re.UNICODE):
            return True
    return False


# Служебное окружение быстрой команды: обращение, вежливость, глагол-связка.
# Всё остальное делает фразу содержательной — её ответ нужно озвучить.
_QUICK_GLUE = {
    "а", "и", "ну", "там", "на",
    "давай", "пожалуйста",
    "сделай", "поставь", "переключи", "крути",
    "чуть", "чуть-чуть", "немного", "еще",
    "звук", "громкость", "музыка", "музыку", "музыки",
}


def _strip_quick_triggers(lowered: str) -> str:
    for phrase in sorted(QUICK_TRIGGERS, key=len, reverse=True):
        needle = normalize_utterance(phrase)
        if not needle:
            continue
        if " " in needle:
            lowered = lowered.replace(needle, " ")
        else:
            lowered = re.sub(rf"(?<![\w-]){re.escape(needle)}(?![\w-])", " ", lowered)
    return lowered


def is_quick_command(text: str) -> bool:
    """Фраза целиком про плеер и громкость: её ответ глушат, поэтому одного
    совпадения слова мало — «что там дальше с погодой» быстрой командой не считаем."""
    lowered = normalize_utterance(text)
    if not _contains_any(lowered, QUICK_TRIGGERS):
        return False
    return all(word in _QUICK_GLUE for word in _strip_quick_triggers(lowered).split())


def is_emergency_stop(text: str) -> bool:
    return _contains_any(text, EMERGENCY_TRIGGERS)


def is_hold_interrupt(text: str) -> bool:
    return _contains_any(text, HOLD_TRIGGERS)


def is_sleep_command(text: str) -> bool:
    return _contains_any(text, SLEEP_TRIGGERS)


def is_music_volume_command(text: str) -> bool:
    lowered = normalize_utterance(text)
    has_volume = any(word in lowered for word in ["громче", "тише", "громкость"])
    has_music = any(word in lowered for word in MUSIC_VOLUME_HINTS)
    return has_volume and has_music


def is_bare_volume_command(text: str) -> bool:
    lowered = normalize_utterance(text)
    has_volume = any(word in lowered for word in ["громче", "тише", "громкость"])
    return has_volume and not is_music_volume_command(lowered)


def is_media_control_command(text: str) -> bool:
    return _contains_any(text, MEDIA_CONTROL_HINTS)


def split_quick_compound(text: str) -> list[str]:
    """
    Делит «следующий трек и сделай громче» на отдельные быстрые команды.
    Если в связке есть управление треком и голое «громче», громкость относится к плееру.
    """
    lowered = normalize_utterance(text)
    parts = [part.strip() for part in _COMPOUND_SPLIT.split(lowered) if part.strip()]
    if len(parts) < 2 or not all(is_quick_command(part) for part in parts):
        return [lowered]

    if any(is_media_control_command(part) for part in parts):
        parts = [
            f"{part} музыку" if is_bare_volume_command(part) else part
            for part in parts
        ]
    return parts


def is_filler(text: str) -> bool:
    """Пусто или короткое междометие. Паузу «думаю» и «что?» разбирает dialogue_repair."""
    lowered = normalize_utterance(text)
    return _is_filler_normalized(lowered)


def _is_filler_normalized(lowered: str) -> bool:
    return (not lowered) or len(lowered) < 2 or lowered in FILLER_PHRASES


_VOWELS = set("аеёиоуыэюяaeiouy")


def _is_garbled_normalized(lowered: str) -> bool:
    if _is_filler_normalized(lowered):
        return False
    letters = [c for c in lowered if c.isalpha()]
    if letters and not any(c in _VOWELS for c in letters):
        return True
    return bool(re.search(r"(.)\1{4,}", lowered))


def is_garbled_utterance(text: str) -> bool:
    """Обрывок без гласных или сильно растянутый шум — переспросить, не в навыки."""
    return _is_garbled_normalized(normalize_utterance(text))


def is_weak_stt_for_chat(text: str) -> bool:
    """Каша Vosk, на которой Groq начинает выдумывать смысл. Короткие живые фразы пропускаем."""
    lowered = normalize_utterance(text)
    if _is_filler_normalized(lowered):
        return False
    if _is_garbled_normalized(lowered):
        return True
    words = [w for w in lowered.split() if any(c.isalpha() for c in w)]
    letters = [c for c in lowered if c.isalpha()]
    if len(words) <= 3:
        return False
    if letters and (sum(1 for c in letters if c in _VOWELS) / len(letters)) < 0.28:
        return True
    weak = 0
    for word in words:
        w_letters = [c for c in word if c.isalpha()]
        if len(w_letters) < 3:
            continue
        vowels = sum(1 for c in w_letters if c in _VOWELS)
        if vowels == 0 or (len(w_letters) >= 4 and vowels / len(w_letters) < 0.2):
            weak += 1
    return weak >= 2 and weak * 2 >= len(words)


def _last_sentence_raw(text: str) -> str:
    parts = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", (text or "").strip()) if p.strip()]
    return parts[-1] if parts else (text or "")


def is_self_echo(heard: str, spoken: str) -> bool:
    """Колонки → микрофон → Groq. Не сравнивать со всем абзацем: Vosk коверкает, ловим хвост/последнюю фразу."""
    heard_n = normalize_utterance(heard)
    spoken_n = normalize_utterance(spoken)
    if not heard_n or not spoken_n:
        return False
    if heard_n == spoken_n:
        return True
    if len(heard_n) >= 6 and heard_n in spoken_n:
        return True
    last_n = normalize_utterance(_last_sentence_raw(spoken))
    if last_n and len(heard_n) >= 6 and (heard_n in last_n or last_n in heard_n):
        return True
    if last_n and SequenceMatcher(None, heard_n, last_n).ratio() >= 0.6:
        return True
    return False
