# voice_timing.py
# Компактный тайминг голосового хода: конец фразы → STT → первый токен LLM → первый звук.

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_marks: dict[str, float] = {}
_order = ("endpoint", "stt", "llm", "tts")


def reset() -> None:
    with _lock:
        _marks.clear()


def mark(stage: str) -> None:
    """Первая отметка стадии в текущем ходе. Повтор той же стадии не сдвигает время."""
    now = time.perf_counter()
    with _lock:
        if stage == "endpoint":
            _marks.clear()
        if stage not in _marks:
            _marks[stage] = now
        snapshot = dict(_marks)
    if stage == "tts":
        _log(snapshot)


def snapshot() -> dict[str, float]:
    with _lock:
        return dict(_marks)


def _log(marks: dict[str, float]) -> None:
    if "endpoint" not in marks or "tts" not in marks:
        return
    start = marks["endpoint"]

    def delta(a: str, b: str) -> str:
        if a not in marks or b not in marks:
            return "—"
        return f"{(marks[b] - marks[a]) * 1000:.0f}"

    logger.info(
        "[Тайминг] stt=%s llm=%s tts=%s total=%s мс",
        delta("endpoint", "stt"),
        delta("stt", "llm") if "llm" in marks else "—",
        delta("llm", "tts") if "llm" in marks else delta("stt", "tts"),
        f"{(marks['tts'] - start) * 1000:.0f}",
    )
