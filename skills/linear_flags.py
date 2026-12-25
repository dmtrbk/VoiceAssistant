"""Список и общее снятие флагов стола: чат и Telegram. Голосом не снимаются."""

from __future__ import annotations

import re

from skills.base import BaseSkill, RequestContext, VOICE_TRADE_BLOCK, voice_trade_blocked

_CLEAR_MARKERS = (
    "снять все флаги",
    "сними все флаги",
    "убери все флаги",
    "выключи все флаги",
    "выключить все флаги",
)
_LIST_MARKERS = (
    "какие флаги",
    "покажи флаги",
    "статус флагов",
    "список флагов",
)


def parse_flags_command(text: str) -> str | None:
    """Вернуть «list», «clear» или None, если это не команда флагов."""
    low = str(text or "").lower().replace("ё", "е")
    if not low.strip():
        return None
    if any(marker in low for marker in _CLEAR_MARKERS):
        return "clear"
    if any(marker in low for marker in _LIST_MARKERS):
        return "list"
    if re.search(r"(^|\s)флаги(\s|$|[.!?])", low):
        return "list"
    return None


class LinearFlagsSkill(BaseSkill):
    """Показывает флаги «не закрывать» и «сопровождать» и снимает их все сразу."""

    def can_handle(self, context: RequestContext) -> bool:
        return parse_flags_command(context.raw_text) is not None

    def execute(self, context: RequestContext) -> None:
        kind = parse_flags_command(context.raw_text)
        if kind is None:
            if context.speak:
                context.speak("Не понял команду флагов.")
            return
        if voice_trade_blocked(context.channel) and kind == "clear":
            if context.speak:
                context.speak(VOICE_TRADE_BLOCK)
            return
        source = "telegram" if context.channel == "telegram" else "ассистент"
        notify = context.channel != "telegram"
        if kind == "clear":
            text = clear_all_flags(source=source)
        else:
            text = flags_summary()
        if notify:
            _telegram(text)
        if context.speak:
            context.speak(text)


def flags_summary() -> str:
    holds, follows = _active_flags()
    if not holds and not follows:
        return "Флагов нет."
    parts: list[str] = []
    for symbol in sorted(set(holds) | set(follows)):
        names: list[str] = []
        if symbol in holds:
            names.append("не закрывать")
        if symbol in follows:
            names.append("сопровождать")
        parts.append(f"{symbol}: {', '.join(names)}")
    return ". ".join(parts) + "."


def clear_all_flags(*, source: str) -> str:
    from jarvis_markets.crypto.linear.hold_flags import set_no_close

    holds, follows = _active_flags()
    if not holds and not follows:
        return "Флагов нет."
    for symbol in holds:
        set_no_close(symbol, False, source=source, notify=False, why="сняты все флаги")
    if follows:
        from jarvis_markets.crypto.linear.xrp_follow import set_follow

        for symbol in follows:
            set_follow(symbol, False, source=source, notify=False, why="сняты все флаги")
    return "Все флаги сняты."


def _active_flags() -> tuple[list[str], list[str]]:
    from jarvis_markets.crypto.linear.hold_flags import load_flags

    holds = [
        str(symbol).upper()
        for symbol, row in load_flags().items()
        if isinstance(row, dict) and row.get("no_close")
    ]
    follows: list[str] = []
    try:
        from jarvis_markets.crypto.linear.xrp_follow import load_follow_flags
    except ImportError:
        return holds, follows
    follows = [
        str(symbol).upper()
        for symbol, row in load_follow_flags().items()
        if isinstance(row, dict) and row.get("follow")
    ]
    return holds, follows


def _telegram(text: str) -> None:
    try:
        from skills.utils import send_telegram_notification, telegram_configured

        if telegram_configured():
            send_telegram_notification(text, background=False)
    except Exception:
        return
