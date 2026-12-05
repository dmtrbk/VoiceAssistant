# Подмешивание рынков в реплику Groq. Раньше жило в skills/ai_chat.py
# и тянуло conky_markets с каждым ответом, даже когда торговля выключена.

from __future__ import annotations

import logging
import os
from dataclasses import dataclass


@dataclass
class MarketDialogue:
    instant: str | None = None
    extra: str = ""
    mood_thread: bool = False
    temperature: float = 0.7
    clip: tuple[int, int] | None = None


def build_dialogue(text: str) -> MarketDialogue:
    hint = MarketDialogue()
    try:
        import conky_markets

        if conky_markets.is_how_are_you(text):
            hint.instant = conky_markets.mood_speech()
            return hint
    except Exception as exc:
        logging.warning("[Groq] День рынков без модели не собрался: %s", exc)

    how_are_you = False
    today_ask = False
    all_time_ask = False
    iron_pace = False
    try:
        import conky_markets

        how_are_you = conky_markets.is_how_are_you(text)
        today_ask = conky_markets.is_today_clarification(text)
        all_time_ask = conky_markets.is_all_time_ask(text)
        iron_pace = conky_markets.is_iron_pace_talk(text)
    except Exception:
        pass
    hint.mood_thread = how_are_you or today_ask or all_time_ask or iron_pace

    market_markers = (
        "акци", "акцы", "портфел", "бирж", "котиров",
        "тихий счет", "тихий счёт", "ценные бумаг", "мои бумаг",
    )
    status_ask = (
        "что там", "как там", "покажи", "сколько",
        "портфел", "котиров", "в плюсе", "в минусе",
    )
    text_lower = (text or "").lower()
    mentions_market = any(marker in text_lower for marker in market_markers)
    wants_report = mentions_market and any(phrase in text_lower for phrase in status_ask)
    extra = ""

    if wants_report:
        try:
            from skill_settings import is_skill_enabled
            from skills import stocks_skill

            if is_skill_enabled(stocks_skill):
                stocks_skill._token = (
                    os.getenv("TINKOFF_INVEST_TOKEN") or os.getenv("TINKOFF_TOKEN") or ""
                ).strip()
                ticker = stocks_skill._ticker_from_text(text_lower)
                if ticker:
                    broker_report = stocks_skill._speak_one(ticker)
                elif stocks_skill._token:
                    broker_report = stocks_skill._speak_portfolio(emphasize_yield=True)
                else:
                    broker_report = stocks_skill._speak_watch(emphasize_yield=True)
                if broker_report:
                    extra += f"\n[Реальное состояние твоего фонда на этот момент]: {broker_report}"
        except Exception as exc:
            logging.warning("[Groq] Не удалось получить сводку брокера: %s", exc)
    elif all_time_ask:
        try:
            import conky_markets

            extra += conky_markets.lifetime_briefing()
        except Exception as exc:
            logging.warning("[Groq] Не удалось получить рынки с покупки: %s", exc)
            extra += (
                "\n[Рынки с покупки]: цифр нет. Скажи коротко, что цифр сейчас нет, не выдумывай."
            )
    elif today_ask:
        try:
            import conky_markets

            extra += conky_markets.today_clarification_briefing()
        except Exception:
            extra += "\n[День рынков]: да, те цифры были за сегодня. Ответь коротко «да»."
    elif iron_pace:
        try:
            import conky_markets

            extra += conky_markets.iron_pace_briefing()
        except Exception:
            extra += "\n[Железо]: коротко про темпы фонда, можно «ради того и тружусь», без сроков."
    elif how_are_you:
        try:
            import conky_markets

            extra += conky_markets.mood_briefing()
        except Exception as exc:
            logging.warning("[Groq] Не удалось получить день рынков: %s", exc)
            extra += (
                "\n[День рынков]: цифр нет. На «как дела» ответь коротко вроде «нормально», "
                "без выдуманного плюса и минуса."
            )
    elif mentions_market or any(word in text_lower for word in ("торг", "токен", "айди", "закину", "кэш")):
        extra += (
            " Хозяин говорит про фонд или планы торговли, сводку не просил. "
            "Не зачитывай бумаги и проценты заново. "
            "Торговать хочешь, но без токена, айди счёта и кэша заявки не выставишь — ответь по смыслу."
        )

    try:
        from jarvis_markets.stocks import trading_clip_limit, trading_reason_hint, trading_temperature

        extra += " " + trading_reason_hint()
        hint.temperature = trading_temperature(0.7)
        if wants_report or mentions_market:
            try:
                hint.clip = trading_clip_limit()
            except Exception:
                hint.clip = None
    except Exception:
        hint.temperature = 0.7
    hint.extra = extra
    return hint
