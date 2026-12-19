import unittest
from unittest import mock

import conky_markets


class TestConkyMarkets(unittest.TestCase):
    def test_plus_is_system_gray(self):
        text = conky_markets.render_lines(1234.4, 20.2)
        self.assertIn("${color c0c0c0}+1 234 ₽", text)
        self.assertIn("${color c0c0c0}+20 $$", text)
        self.assertNotIn("white", text)
        self.assertNotIn("eaeaea", text)
        self.assertNotIn("биржа", text)
        self.assertNotIn("крипта", text)

    def test_lifetime_adds_earn_interest(self):
        with (
            mock.patch.object(conky_markets, "_linear_is_paper", return_value=False),
            mock.patch("jarvis_markets.crypto.journal.read_lifetime_pnl", return_value=1.63),
            mock.patch.object(conky_markets, "crypto_earn_interest", return_value=0.42),
        ):
            self.assertAlmostEqual(conky_markets.crypto_lifetime_pnl(refresh=False), 2.05)

    def test_crypto_line_only_numbers(self):
        text = conky_markets.render_lines(10, 12.4, crypto_life=48.6)
        crypto = conky_markets.select_line(text, "crypto")
        self.assertEqual(crypto, "${color c0c0c0}+12 $$ / ${color c0c0c0}+49 $$")

    def test_stocks_line_adds_lifetime_like_crypto(self):
        text = conky_markets.render_lines(
            -32.05,
            5.0,
            stocks_life=1500.4,
            crypto_life=816.0,
        )
        stocks = conky_markets.select_line(text, "stocks")
        self.assertEqual(
            stocks,
            "${color 888888}-32 ₽ / ${color c0c0c0}+1 500 ₽",
        )
        crypto = conky_markets.select_line(text, "crypto")
        self.assertIn("+5 $$ / ${color c0c0c0}+816 $$", crypto)

    def test_minus_is_command_gray(self):
        text = conky_markets.render_lines(-50.2, -1.4)
        self.assertIn("${color 888888}-50 ₽", text)
        self.assertIn("${color 888888}-1 $$", text)

    def test_mixed_signs(self):
        text = conky_markets.render_lines(10, -3)
        self.assertIn("${color c0c0c0}+10 ₽", text)
        self.assertIn("${color 888888}-3 $$", text)

    def test_missing_is_dash_and_plus_color(self):
        text = conky_markets.render_lines(None, None)
        self.assertIn("—", text)
        self.assertEqual(conky_markets.color_for(None), "c0c0c0")
        self.assertEqual(conky_markets.color_for(0), "c0c0c0")

    def test_crypto_day_ignores_move_before_buy(self):
        now = 1_700_000_000.0
        # Сейчас $10, за сутки цена +200%. Купили час назад по $0.09 — день только $1.
        positions = [{"ticker": "DOOD", "qty": 100.0, "value": 10.0}]
        trades = [{
            "ticker": "DOOD",
            "side": "buy",
            "quote": 9.0,
            "price": 0.09,
            "ts_epoch": now - 3600,
        }]
        quotes = {"DOOD": {"price": 0.10, "chg": 200.0}}
        self.assertAlmostEqual(
            conky_markets.crypto_day_move(positions, trades, quotes, now),
            1.0,
        )

    def test_crypto_day_skips_coin_without_journal(self):
        now = 1_700_000_000.0
        positions = [{"ticker": "DOOD", "qty": 100.0, "value": 10.0}]
        quotes = {"DOOD": {"price": 0.10, "chg": 208.81}}
        self.assertEqual(
            conky_markets.crypto_day_move(positions, [], quotes, now),
            0.0,
        )

    def test_crypto_day_uses_24h_for_old_lot(self):
        now = 1_700_000_000.0
        positions = [{"ticker": "KII", "qty": 2.0, "value": 20.0}]
        trades = [{
            "ticker": "KII",
            "side": "buy",
            "quote": 16.0,
            "price": 8.0,
            "ts_epoch": now - 3 * 86400,
        }]
        quotes = {"KII": {"price": 10.0, "chg": 10.0}}
        # 2 * (10 - 10/1.1) = 20 * 10%
        self.assertAlmostEqual(
            conky_markets.crypto_day_move(positions, trades, quotes, now),
            20.0 * 0.10 / 1.10,
        )

    def test_caption_rows(self):
        stocks, crypto = conky_markets.caption_rows(-5, -2, 17840, 4310)
        self.assertEqual(stocks[0], ("-5 ₽", "888888"))
        self.assertEqual(stocks[1], (" / ", "c0c0c0"))
        self.assertEqual(stocks[2], ("17 840 ₽", "c0c0c0"))
        self.assertEqual(crypto[0], ("-2 $", "888888"))
        self.assertEqual(crypto[2], ("4 310 $", "c0c0c0"))
        empty, _crypto = conky_markets.caption_rows(None, None, None, None)
        self.assertEqual(empty[0][0], "—")
        self.assertEqual(empty[2][0], "—")
        zero, _crypto = conky_markets.caption_rows(0, None, None, None)
        self.assertEqual(zero[0], ("0 ₽", "c0c0c0"))

    def test_caption_rows_live_pct(self):
        _stocks, crypto = conky_markets.caption_rows(1, 1.41, 2000, 160.38, crypto_pct=0.88)
        self.assertEqual(crypto[0], ("+1 $ (0.88%)", "c0c0c0"))
        self.assertEqual(crypto[2], ("160 $", "c0c0c0"))

    def test_caption_rows_paper_tints_day_amount(self):
        _stocks, crypto = conky_markets.caption_rows(-2, -1, 17840, 243, paper=True)
        self.assertEqual(crypto[0], ("-1 $", conky_markets.COLOR_PAPER))
        self.assertEqual(crypto[1], (" / ", "c0c0c0"))
        self.assertEqual(crypto[2], ("243 $", "c0c0c0"))
        _s2, live = conky_markets.caption_rows(-2, -1, 17840, 243, paper=False)
        self.assertEqual(live[0], ("-1 $", "888888"))
        self.assertEqual(live[2], ("243 $", "c0c0c0"))

    def test_bybit_today_pnl_rolls_basis(self):
        import os
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "pnl.json")
        conky_markets.write_pnl_cache(
            0,
            0,
            cache_path=path,
            crypto_value=158.97,
            crypto_basis_day="2099-01-01",
            crypto_basis_equity=158.97,
        )
        with mock.patch.object(conky_markets, "_utc_day_key", return_value="2099-01-02"):
            pnl, pct, basis = conky_markets.bybit_today_pnl(160.38, cache_path=path)
        self.assertAlmostEqual(basis, 158.97)
        self.assertAlmostEqual(pnl, 1.41, places=2)
        self.assertAlmostEqual(pct, 1.41 / 158.97 * 100.0, places=2)

    def test_paper_result_from_daily_snap(self):
        import os
        import tempfile
        from pathlib import Path

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runtime = Path(tmp.name)
        (runtime / "paper_daily.jsonl").write_text(
            '{"type":"daily_snap","equity":120.65}\n',
            encoding="utf-8",
        )

        class _Cfg:
            def path(self, name: str):
                return runtime / name

        class _Settings:
            paper = True
            start_equity_usd = 120.0

        with (
            mock.patch.object(conky_markets, "_linear_is_paper", return_value=True),
            mock.patch(
                "jarvis_markets.crypto.linear.settings_store.current",
                return_value=_Settings(),
            ),
            mock.patch(
                "jarvis_markets.crypto.linear.config.default_config",
                return_value=_Cfg(),
            ),
        ):
            self.assertAlmostEqual(conky_markets.paper_linear_result(), 0.65)

    def test_select_line(self):
        text = conky_markets.render_lines(1, -2)
        self.assertEqual(conky_markets.select_line(text, "stocks"), "${color c0c0c0}+1 ₽")
        self.assertEqual(conky_markets.select_line(text, "crypto"), "${color 888888}-2 $$")

    def test_cache_age_is_90_minutes(self):
        self.assertEqual(conky_markets.CACHE_MAX_AGE, 5 * 60)

    def test_does_not_start_desks(self):
        src = __import__("inspect").getsource(conky_markets)
        self.assertNotIn("start_background", src)
        self.assertNotIn("_trade_auto", src)

    def test_speech_amount_and_mood(self):
        self.assertEqual(conky_markets.speech_amount(1234.4, rub=True), "+1 234 рублей")
        self.assertEqual(conky_markets.speech_amount(-50.2, rub=False), "минус 50 долларов")
        self.assertEqual(conky_markets.speech_amount(0, rub=True), "0 рублей")
        self.assertEqual(conky_markets.speech_amount(None, rub=False), "нет данных")
        briefing = conky_markets.mood_briefing_for_prompt(10, -3)
        self.assertIn("биржа +10 рублей", briefing)
        self.assertIn("крипта минус 3 долларов", briefing)
        self.assertIn("нормально", briefing.lower())
        spoken = conky_markets.mood_speech_from(0, 0, 0, 12)
        self.assertIn("0 рублей за день", spoken)
        self.assertIn("0 рублей с покупки", spoken)
        self.assertIn("0 долларов за сутки", spoken)
        self.assertIn("+12 долларов с покупки", spoken)
        self.assertNotIn("23", spoken)
        empty = conky_markets.mood_briefing_for_prompt(None, None)
        self.assertIn("цифр нет", empty)

    def test_failed_life_keeps_previous_slash(self):
        import os
        import tempfile

        folder = tempfile.mkdtemp()
        pnl = os.path.join(folder, "pnl.json")
        conky_markets.write_pnl_cache(0, 0, 0, 12, cache_path=pnl)
        with (
            mock.patch.object(conky_markets, "PNL_CACHE_PATH", pnl),
            mock.patch.object(conky_markets, "write_cache"),
            mock.patch.object(conky_markets, "fetch_stocks_life", return_value=None),
            mock.patch.object(conky_markets, "fetch_crypto_life", return_value=None),
        ):
            text = conky_markets._store(18, 0, stocks_life=None, crypto_life=None)
        stocks = conky_markets.select_line(text, "stocks")
        crypto = conky_markets.select_line(text, "crypto")
        self.assertIn("+18 ₽ / ", stocks)
        self.assertIn("0 ₽", stocks)
        self.assertIn("0 $$ / ", crypto)
        self.assertIn("+12 $$", crypto)

    def test_failed_day_keeps_previous_number(self):
        import os
        import tempfile

        folder = tempfile.mkdtemp()
        pnl = os.path.join(folder, "pnl.json")
        conky_markets.write_pnl_cache(18, 4, 0, 12, cache_path=pnl)
        with (
            mock.patch.object(conky_markets, "PNL_CACHE_PATH", pnl),
            mock.patch.object(conky_markets, "write_cache"),
            mock.patch.object(conky_markets, "fetch_stocks_life", return_value=None),
            mock.patch.object(conky_markets, "fetch_crypto_life", return_value=None),
        ):
            text = conky_markets._store(None, None, stocks_life=None, crypto_life=None)
        stocks = conky_markets.select_line(text, "stocks")
        crypto = conky_markets.select_line(text, "crypto")
        self.assertIn("+18 ₽", stocks)
        self.assertNotIn("—", stocks)
        self.assertIn("+4 $$", crypto)
        self.assertNotIn("—", crypto)
        saved = conky_markets._read_pnl_raw(pnl)
        self.assertTrue(saved.get("day_stale"))

    def test_how_are_you(self):
        self.assertTrue(conky_markets.is_how_are_you("как дела"))
        self.assertTrue(conky_markets.is_how_are_you("Ну как ты?"))
        self.assertTrue(conky_markets.is_how_are_you("как настроение"))
        self.assertFalse(conky_markets.is_how_are_you("какая погода"))
        self.assertFalse(conky_markets.is_how_are_you("как там акции"))

    def test_mood_followup_detectors(self):
        self.assertTrue(conky_markets.is_today_clarification("это за сегодня?"))
        self.assertTrue(conky_markets.is_today_clarification("за сутки?"))
        self.assertFalse(conky_markets.is_today_clarification("как дела"))
        self.assertTrue(conky_markets.is_all_time_ask("а за всё время?"))
        self.assertTrue(conky_markets.is_all_time_ask("с покупки сколько"))
        self.assertFalse(conky_markets.is_all_time_ask("как дела"))
        self.assertTrue(conky_markets.is_iron_pace_talk("такими темпами скоро переедешь на новое железо"))
        self.assertTrue(conky_markets.is_iron_pace_talk("не скоро"))
        self.assertFalse(conky_markets.is_iron_pace_talk("как дела"))

    def test_today_and_lifetime_briefings(self):
        today = conky_markets.today_clarification_briefing()
        self.assertIn("за сегодня", today.lower())
        self.assertIn("да", today.lower())
        life = conky_markets.lifetime_briefing_for_prompt(100, 20)
        self.assertIn("биржа +100 рублей", life)
        self.assertIn("крипта +20 долларов", life)
        self.assertIn("с покупки", life.lower())
        no_crypto = conky_markets.lifetime_briefing_for_prompt(50, None)
        self.assertIn("по крипте с покупки цифры нет", no_crypto)
        iron = conky_markets.iron_pace_briefing()
        self.assertIn("ради того и тружусь", iron)

    def test_pnl_cache_roundtrip(self):
        import os
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "pnl.json")
        conky_markets.write_pnl_cache(12.6, -4.1, cache_path=path)
        stocks, crypto = conky_markets.read_pnl_cache(cache_path=path)
        self.assertEqual(stocks, 12.6)
        self.assertEqual(crypto, -4.1)

    def test_cache_fresh_until_journal(self):
        import os
        import tempfile
        import time

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cache = os.path.join(tmp.name, "cache.txt")
        journal = os.path.join(tmp.name, "trades.json")
        with open(cache, "w", encoding="utf-8") as handle:
            handle.write("old")
        os.utime(cache, (time.time(), time.time()))
        fresh = {"stocks_value": 1, "crypto_value": 1, "crypto_day_rev": conky_markets._CRYPTO_DAY_REV}
        with (
            mock.patch.object(conky_markets, "JOURNAL_PATHS", (journal,)),
            mock.patch.object(conky_markets, "_read_pnl_raw", return_value=fresh),
        ):
            self.assertTrue(conky_markets.cache_is_fresh(cache_path=cache))
            time.sleep(0.02)
            with open(journal, "w", encoding="utf-8") as handle:
                handle.write("[]")
            self.assertFalse(conky_markets.cache_is_fresh(cache_path=cache))


if __name__ == "__main__":
    unittest.main()
