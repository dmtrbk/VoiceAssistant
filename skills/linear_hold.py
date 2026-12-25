"""Флаг «не закрывать» по тикеру: чат и Telegram. Голосом не ставится."""

from skills.base import BaseSkill, RequestContext, VOICE_TRADE_BLOCK, voice_trade_blocked


class LinearHoldSkill(BaseSkill):
    """Включает и снимает удержание позиции, чтобы стол её сам не закрывал."""

    def can_handle(self, context: RequestContext) -> bool:
        from jarvis_markets.crypto.linear.hold_flags import parse_hold_command

        return parse_hold_command(context.raw_text) is not None

    def execute(self, context: RequestContext) -> None:
        if voice_trade_blocked(context.channel):
            if context.speak:
                context.speak(VOICE_TRADE_BLOCK)
            return
        from jarvis_markets.crypto.linear.hold_flags import parse_hold_command, set_no_close

        parsed = parse_hold_command(context.raw_text)
        if parsed is None:
            if context.speak:
                context.speak("Не понял тикер для флага.")
            return
        symbol, enabled = parsed
        source = "telegram" if context.channel == "telegram" else "ассистент"
        # В Telegram ответ и так уходит в чат. Отдельное уведомление не дублируем.
        notify = context.channel != "telegram"
        if enabled and _clear_follow(symbol, source=source):
            text = set_no_close(symbol, True, source=source, notify=notify)
            text = f"{text} Сопровождение снято."
        else:
            text = set_no_close(symbol, enabled, source=source, notify=notify)
        if context.speak:
            context.speak(text)


def _clear_follow(symbol: str, *, source: str) -> bool:
    try:
        from jarvis_markets.crypto.linear.xrp_follow import follow_enabled, set_follow
    except ImportError:
        return False

    if not follow_enabled(symbol):
        return False
    set_follow(
        symbol,
        False,
        source=source,
        notify=False,
        why="включён флаг не закрывать",
    )
    return True
