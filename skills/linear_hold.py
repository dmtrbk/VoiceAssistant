"""Флаг «не закрывать» по тикеру: голос, чат и Telegram."""

from skills.base import BaseSkill, RequestContext


class LinearHoldSkill(BaseSkill):
    """Включает и снимает удержание позиции, чтобы стол её сам не закрывал."""

    def can_handle(self, context: RequestContext) -> bool:
        from jarvis_markets.crypto.linear.hold_flags import parse_hold_command

        return parse_hold_command(context.raw_text) is not None

    def execute(self, context: RequestContext) -> None:
        from jarvis_markets.crypto.linear.hold_flags import parse_hold_command, set_no_close

        parsed = parse_hold_command(context.raw_text)
        if parsed is None:
            if context.speak:
                context.speak("Не понял тикер для флага.")
            return
        symbol, enabled = parsed
        # В Telegram ответ и так уходит в чат. Отдельное уведомление не дублируем.
        text = set_no_close(
            symbol,
            enabled,
            source="telegram" if context.channel == "telegram" else "ассистент",
            notify=context.channel != "telegram",
        )
        if context.speak:
            context.speak(text)
