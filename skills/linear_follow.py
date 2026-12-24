"""Флаг сопровождения монеты: голос, чат и Telegram. По умолчанию выключен."""

from skills.base import BaseSkill, RequestContext


class LinearFollowSkill(BaseSkill):
    """Включает и снимает сопровождение после закрытия лонга трейлом."""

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
    from jarvis_markets.crypto.linear.hold_flags import normalize_symbol
    from jarvis_markets.crypto.linear.xrp_follow import set_follow

    want = normalize_symbol(symbol)
    if not want:
        return "Не понял монету для сопровождения."
    try:
        data = BybitRest().signed(
            "GET",
            "/v5/position/list",
            {"category": "linear", "symbol": want},
        )
    except Exception:
        return f"{want}: позицию не прочитал, сопровождение не включал."
    live = None
    for row in (data.get("result") or {}).get("list") or []:
        if str(row.get("symbol") or want).upper() != want:
            continue
        try:
            size = abs(float(row.get("size") or 0))
        except (TypeError, ValueError):
            size = 0.0
        if size > 0:
            live = row
            break
    if live is None:
        return f"{want}: открытого лонга нет, сопровождение включается только на текущую позицию."
    if position_side(str(live.get("side") or "")) != "long":
        return f"{want}: сопровождение только для лонга. На шорт флаг не ставлю."
    cleared_hold = _clear_hold(want, source=source)
    text = set_follow(
        want,
        True,
        source=source,
        notify=notify,
        side="long",
        position_idx=int(live.get("positionIdx") or 0),
    )
    if cleared_hold:
        return f"{text} Флаг «не закрывать» снят."
    return text


def _clear_hold(symbol: str, *, source: str) -> bool:
    from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

    if not no_close_enabled(symbol):
        return False
    set_no_close(
        symbol,
        False,
        source=source,
        notify=False,
        why="включено сопровождение",
    )
    return True
