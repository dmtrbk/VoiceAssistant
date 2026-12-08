import unittest
from unittest import mock

from skills import ALL_SKILLS, crypto_brief_skill, crypto_skill
from skills.base import RequestContext
from jarvis_markets.crypto_brief import build_crypto_brief, wants_crypto_brief
from skill_settings import OPTIONAL_IDS, skill_id_of


class TestCryptoBrief(unittest.TestCase):
    def test_phrase(self):
        self.assertTrue(wants_crypto_brief("разбери крипту"))
        self.assertTrue(wants_crypto_brief("подробный отчёт по крипте"))
        self.assertTrue(wants_crypto_brief("подробный отчет"))
        self.assertTrue(wants_crypto_brief("отчет по крипте"))
        self.assertTrue(wants_crypto_brief("отчёт по крипте"))
        self.assertFalse(wants_crypto_brief("что с криптой"))

    def test_registered_before_crypto(self):
        self.assertLess(ALL_SKILLS.index(crypto_brief_skill), ALL_SKILLS.index(crypto_skill))
        self.assertIn("crypto_brief", OPTIONAL_IDS)
        self.assertEqual(skill_id_of(crypto_brief_skill), "crypto_brief")

    def test_brief_is_results_and_trades_only(self):
        with (
            mock.patch(
                "jarvis_markets.crypto_brief._crypto_results",
                return_value=(-2.0, -341.0),
            ),
            mock.patch(
                "jarvis_markets.crypto_brief._linear_trade_rows",
                return_value=[{
                    "event": "close",
                    "symbol": "ENAUSDT",
                    "side": "short",
                    "pnl": -1.2,
                    "reason": "sl",
                }],
            ),
        ):
            text = build_crypto_brief()
        self.assertIn("За сутки", text)
        self.assertIn("минус 2", text)
        self.assertIn("С покупки", text)
        self.assertIn("минус 341", text)
        self.assertIn("Последние сделки", text)
        self.assertIn("закрыл", text)
        self.assertIn("по стопу", text)
        self.assertNotIn("спот", text.lower())
        self.assertNotIn("карман", text.lower())
        self.assertNotIn("копитрейдинге", text)

    def test_brief_empty_journal(self):
        with (
            mock.patch(
                "jarvis_markets.crypto_brief._crypto_results",
                return_value=(None, None),
            ),
            mock.patch("jarvis_markets.crypto_brief._linear_trade_rows", return_value=[]),
        ):
            text = build_crypto_brief()
        self.assertIn("Цифр по крипте сейчас нет", text)
        self.assertIn("Сделок в журнале нет", text)

    def test_execute_speaks(self):
        spoken: list[str] = []
        with (
            mock.patch("jarvis_markets.crypto.skill.CryptoSkill", return_value=mock.Mock()),
            mock.patch("jarvis_markets.crypto_brief.build_portfolio_report", return_value="Готово."),
        ):
            crypto_brief_skill.execute(RequestContext(raw_text="разбери крипту", speak=spoken.append))
        self.assertEqual(spoken, ["Готово."])
