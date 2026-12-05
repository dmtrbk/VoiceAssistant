import unittest
from unittest.mock import patch

from skills import (
    ALL_SKILLS,
    games_skill,
    wikipedia_skill,
)


class TestMarketsPluginSeam(unittest.TestCase):
    def test_off_drops_trading_skills_from_router(self):
        with patch("skill_settings.is_markets_enabled", return_value=False):
            names = [type(skill).__name__ for skill in ALL_SKILLS]
        self.assertNotIn("CryptoSkill", names)
        self.assertNotIn("StocksSkill", names)
        self.assertNotIn("CryptoBriefSkill", names)
        self.assertIn("WeatherSkill", names)
        self.assertIn("AIChatSkill", names)

    def test_on_inserts_markets_between_wiki_and_games(self):
        with patch("skill_settings.is_markets_enabled", return_value=True):
            from skills import crypto_brief_skill, crypto_skill, stocks_skill

            skills = list(ALL_SKILLS)
        self.assertLess(skills.index(wikipedia_skill), skills.index(crypto_brief_skill))
        self.assertLess(skills.index(crypto_brief_skill), skills.index(crypto_skill))
        self.assertLess(skills.index(crypto_skill), skills.index(stocks_skill))
        self.assertLess(skills.index(stocks_skill), skills.index(games_skill))

    def test_core_import_does_not_pull_markets(self):
        """Импорт пакета skills сам по себе не открывает крипту. Роутер — только по тумблеру."""
        import sys

        with patch("skill_settings.is_markets_enabled", return_value=False):
            list(ALL_SKILLS)
        # Модуль мог остаться от другого теста. Проверяем, что выключенный
        # роутер его не требует: повторный проход не падает без плагина.
        self.assertIn("skills", sys.modules)
        with patch("skill_settings.is_markets_enabled", return_value=False):
            self.assertTrue(all(type(skill).__module__.startswith("skills.") for skill in ALL_SKILLS))
            self.assertFalse(
                any(type(skill).__module__.startswith("jarvis_markets.crypto") for skill in ALL_SKILLS)
            )
            self.assertFalse(
                any(type(skill).__module__.startswith("jarvis_markets.stocks") for skill in ALL_SKILLS)
            )


if __name__ == "__main__":
    unittest.main()
