"""Флаг сопровождения XRP: голос, чат и Telegram. По умолчанию выключен."""

from skills.base import BaseSkill, RequestContext


class LinearFollowSkill(BaseSkill):
    """Включает и снимает сопровождение XRP после закрытия лонга трейлом."""

    def can_handle(self, context: RequestContext) -> bool:
        from jarvis_markets.crypto.linear.xrp_follow import parse_follow_command

        return parse_follow_command(context.raw_text) is not None

    def execute(self, context: RequestContext) -> None:
        from jarvis_markets.crypto.linear.xrp_follow import parse_follow_command, set_follow

        parsed = parse_follow_command(context.raw_text)
        if parsed is None:
            if context.speak:
                context.speak("Не понял команду сопровождения.")
            return
        symbol, enabled = parsed
        source = "telegram" if context.channel == "telegram" else "ассистент"
        notify = context.channel != "telegram"
        if enabled:
            text = _enable_for_open_long(symbol, source=source, notify=notify)
        else:
            text = set_follow(symbol, False, source=source, notify=notify)
        if context.speak:
            context.speak(text)


def _enable_for_open_long(symbol: str, *, source: str, notify: bool) -> str:
    from jarvis_markets.crypto.linear.bybit_rest import BybitRest
    from jarvis_markets.crypto.linear.close_policy import position_side
    from jarvis_markets.crypto.linear.xrp_follow import FOLLOW_SYMBOL, set_follow

    if symbol != FOLLOW_SYMBOL:
        return "Сопровождение после трейла есть только для XRP."
    try:
        data = BybitRest().signed(
            "GET",
            "/v5/position/list",
            {"category": "linear", "symbol": FOLLOW_SYMBOL},
        )
    except Exception:
        return "XRPUSDT: позицию не прочитал, сопровождение не включал."
    live = None
    for row in (data.get("result") or {}).get("list") or []:
        try:
            size = abs(float(row.get("size") or 0))
        except (TypeError, ValueError):
            size = 0.0
        if size > 0:
            live = row
            break
    if live is None or position_side(str(live.get("side") or "")) != "long":
        return "XRPUSDT: открытого лонга нет, сопровождение включается только на текущую позицию."
    return set_follow(
        FOLLOW_SYMBOL,
        True,
        source=source,
        notify=notify,
        side="long",
        position_idx=int(live.get("positionIdx") or 0),
    )
