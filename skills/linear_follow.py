"""Флаг сопровождения монеты: чат и Telegram. Голосом не ставится.

Если у монеты открыт лонг — флаг ставится на него (шорт после стопа/трейла).
Если лонга нет — ставится bare-сопровождение: стол ждёт подтверждённого падения
от текущей цены и открывает шорт слотом из настроек на заданном плече.
"""

from __future__ import annotations

import re

from skills.base import BaseSkill, RequestContext, VOICE_TRADE_BLOCK, voice_trade_blocked

_MAX_SLOT_MULT = 5.0  # минимум лота не выше 5 × слота, иначе требовать сумму

# Сумма в команде: «на 30 долларов», «30 баксов», «30$», «30 usdt». Без неё — слот по умолчанию.
_AMOUNT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:доллар(?:ов|а)?|бакс(?:ов|а)?|у\.?е\.?|\$|usdt)",
    re.IGNORECASE,
)


class LinearFollowSkill(BaseSkill):
    """Включает и снимает сопровождение монеты."""

    def can_handle(self, context: RequestContext) -> bool:
        from jarvis_markets.crypto.linear.xrp_follow import parse_follow_command

        return parse_follow_command(context.raw_text) is not None

    def execute(self, context: RequestContext) -> None:
        if voice_trade_blocked(context.channel):
            if context.speak:
                context.speak(VOICE_TRADE_BLOCK)
            return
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
            text = _enable_follow(symbol, context.raw_text, source=source, notify=notify)
        else:
            text = set_follow(symbol, False, source=source, notify=notify)
        if context.speak:
            context.speak(text)


def _enable_follow(symbol: str, raw_text: str, *, source: str, notify: bool) -> str:
    """Открытый лонг — флаг на него; нет лонга — bare-сопровождение."""
    from jarvis_markets.crypto.linear.close_policy import position_side
    from jarvis_markets.crypto.linear.hold_flags import normalize_symbol
    from jarvis_markets.crypto.linear.xrp_follow import set_follow

    want = normalize_symbol(symbol)
    if not want:
        return "Не понял монету для сопровождения."
    live = _open_position(want)
    if live is not None and position_side(str(live.get("side") or "")) == "long":
        cleared_hold = _clear_hold(want, source=source)
        text = set_follow(
            want,
            True,
            source=source,
            notify=notify,
            side="long",
            position_idx=int(live.get("positionIdx") or 0),
        )
        return f"{text} Флаг «не закрывать» снят." if cleared_hold else text
    if live is not None:
        return f"{want}: сопровождение только для лонга. На шорт флаг не ставлю."
    return _arm_bare(want, raw_text, source=source, notify=notify)


def _open_position(symbol: str) -> dict | None:
    from jarvis_markets.crypto.linear.bybit_rest import BybitRest

    try:
        data = BybitRest().signed(
            "GET",
            "/v5/position/list",
            {"category": "linear", "symbol": symbol},
        )
    except Exception:
        return None
    for row in (data.get("result") or {}).get("list") or []:
        if str(row.get("symbol") or symbol).upper() != symbol:
            continue
        try:
            if abs(float(row.get("size") or 0)) > 0:
                return row
        except (TypeError, ValueError):
            continue
    return None


def _amount_usd(raw_text: str) -> float | None:
    match = _AMOUNT_RE.search(str(raw_text or ""))
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _min_usd(symbol: str, mark: float) -> float:
    from jarvis_markets.crypto.linear.bybit_rest import BybitRest

    data = BybitRest().public_get(
        "/v5/market/instruments-info", {"category": "linear", "symbol": symbol}
    )
    rows = (data.get("result") or {}).get("list") or []
    if not rows:
        return 0.0
    lf = rows[0].get("lotSizeFilter") or {}
    min_qty = float(lf.get("minOrderQty") or 0)
    min_notional = float(lf.get("minNotionalValue") or 0)
    return max(min_notional, min_qty * mark if mark > 0 else 0.0)


def _mark_price(symbol: str) -> float:
    from jarvis_markets.crypto.linear.bybit_rest import BybitRest

    data = BybitRest().public_get(
        "/v5/market/tickers", {"category": "linear", "symbol": symbol}
    )
    rows = (data.get("result") or {}).get("list") or []
    if not rows:
        return 0.0
    return float(rows[0].get("markPrice") or rows[0].get("lastPrice") or 0)


def _arm_bare(symbol: str, raw_text: str, *, source: str, notify: bool) -> str:
    from jarvis_markets.crypto.linear.settings_store import current as linear_settings
    from jarvis_markets.crypto.linear.xrp_follow import set_follow_bare

    data = linear_settings()
    base_slot = float(data.bare_slot_usd or 10.0)
    leverage = int(data.bare_leverage or 5)
    try:
        mark = _mark_price(symbol)
    except Exception:
        return f"{symbol}: цену не прочитал, сопровождение не включал."
    if mark <= 0:
        return f"{symbol}: цены нет, сопровождение не включал."
    try:
        min_usd = _min_usd(symbol, mark)
    except Exception:
        min_usd = 0.0
    amount = _amount_usd(raw_text)
    if amount is not None:
        if min_usd > 0 and amount + 1e-9 < min_usd:
            return f"{symbol}: минимум сделки {min_usd:g}$, меньше не возьму."
        slot = max(base_slot, amount)
    else:
        cap = base_slot * _MAX_SLOT_MULT
        if min_usd > 0 and min_usd > cap:
            return (
                f"{symbol}: минимум лота {min_usd:g}$ больше {cap:g}$. "
                "Скажи сумму, например «сопровождать BTC на 90 долларов»."
            )
        slot = max(base_slot, min_usd)
    return set_follow_bare(
        symbol,
        ref_price=mark,
        slot_usd=slot,
        leverage=leverage,
        source=source,
        notify=notify,
    )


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
