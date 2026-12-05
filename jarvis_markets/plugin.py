# Плагин торговли: три навыка, фон столов, сводка для чата и цифры виджета.

from __future__ import annotations

import logging

from jarvis_markets.dialogue import MarketDialogue, build_dialogue


class MarketsPlugin:
    def __init__(self) -> None:
        self._skills: dict[str, object] = {}

    def load(self) -> None:
        if self._skills:
            return
        from skill_settings import register_optional_skill
        from jarvis_markets.crypto.skill import CryptoSkill
        from jarvis_markets.crypto_brief import CryptoBriefSkill
        from jarvis_markets.stocks.skill import StocksSkill

        brief = CryptoBriefSkill()
        crypto = CryptoSkill()
        stocks = StocksSkill()
        self._skills = {
            "crypto_brief": brief,
            "crypto": crypto,
            "stocks": stocks,
        }
        for skill_id, skill in self._skills.items():
            register_optional_skill(skill_id, skill)
        logging.info("[Плагин] Торговля загружена: акции, крипта, разбор.")

    def skills(self) -> list:
        self.load()
        return [self._skills["crypto_brief"], self._skills["crypto"], self._skills["stocks"]]

    def skill(self, skill_id: str):
        self.load()
        try:
            return self._skills[skill_id]
        except KeyError as exc:
            raise AttributeError(skill_id) from exc

    def start_background(self) -> None:
        self.load()
        self._skills["stocks"].start_background()
        self._skills["crypto"].start_background()

    def stop_background(self) -> None:
        if not self._skills:
            return
        for skill_id in ("stocks", "crypto"):
            skill = self._skills.get(skill_id)
            if skill is None:
                continue
            try:
                skill.on_disabled()
            except Exception as exc:
                logging.warning("[Плагин] on_disabled %s: %s", skill_id, exc)

    def dialogue(self, text: str) -> MarketDialogue:
        return build_dialogue(text)

    def widget_snapshot(self):
        import conky_markets

        day = conky_markets.read_pnl_cache() or (None, None)
        value = conky_markets.read_value_cache()
        pct = conky_markets.read_crypto_pct_cache()
        return (day[0], day[1], value[0], value[1], pct)

    def widget_rows(self, pnl) -> list:
        import conky_markets

        stocks, crypto, stocks_value, crypto_value, crypto_pct = pnl
        return conky_markets.caption_rows(
            stocks, crypto, stocks_value, crypto_value, crypto_pct=crypto_pct
        )

    def widget_cache_fresh(self) -> bool:
        import conky_markets

        return conky_markets.cache_is_fresh()

    def widget_refresh(self) -> None:
        import conky_markets

        conky_markets.load_text()
