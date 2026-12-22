import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from skill_settings import (
    CRYPTO_AUTO_TRADE_KEY,
    CRYPTO_VOICE_TRADE_KEY,
    OPTIONAL_IDS,
    skill_id_of,
)
from skills import ALL_SKILLS, crypto_skill, stocks_skill, wikipedia_skill
from skills.base import RequestContext
from jarvis_markets.crypto import (
    CryptoSkill,
    _extract_quote,
    _format_usd,
    is_crypto_command,
)
from jarvis_markets.stocks import StocksSkill
from skills.wikipedia import is_wiki_command


def _ticker_payload(symbol: str, last: str = "100000", chg: str = "0.012") -> dict:
    return {
        "retCode": 0,
        "result": {
            "list": [
                {
                    "symbol": symbol,
                    "lastPrice": last,
                    "price24hPcnt": chg,
                    "turnover24h": "1000000",
                }
            ]
        },
    }


class TestCryptoSkill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        hold_path = os.path.join(self.tmp.name, "holds.json")
        bought_path = os.path.join(self.tmp.name, "bought.json")
        trade_path = os.path.join(self.tmp.name, "trades.json")
        patcher_hold = patch("jarvis_markets.crypto.common._HOLD_PATH", hold_path)
        patcher_bought = patch("jarvis_markets.crypto.common._BOUGHT_PATH", bought_path)
        patcher_trade = patch("jarvis_markets.crypto.common._TRADE_PATH", trade_path)
        patcher_hold.start()
        patcher_bought.start()
        patcher_trade.start()
        self.addCleanup(patcher_hold.stop)
        self.addCleanup(patcher_bought.stop)
        self.addCleanup(patcher_trade.stop)
        self.skill = CryptoSkill()

    def _patch_ticker(self):
        def public_get(path, params, cache_key):
            symbol = str((params or {}).get("symbol") or "BTCUSDT")
            last = "4000" if "ETH" in symbol else "100000"
            if "instruments-info" in path:
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "lotSizeFilter": {
                                    "minOrderQty": "0.001",
                                    "minOrderAmt": "5",
                                    "qtyStep": "0.001",
                                }
                            }
                        ]
                    },
                }
            if "kline" in path:
                return {"retCode": 0, "result": {"list": [["1", "1", "1", "1", "110"], ["0", "1", "1", "1", "100"]]}}
            if path.endswith("/tickers") and not (params or {}).get("symbol"):
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {"symbol": "BTCUSDT", "lastPrice": "100000", "price24hPcnt": "0.01", "turnover24h": "9"},
                            {"symbol": "ETHUSDT", "lastPrice": "4000", "price24hPcnt": "0.02", "turnover24h": "8"},
                        ]
                    },
                }
            return _ticker_payload(symbol, last=last)

        return patch.object(self.skill, "_public_get", side_effect=public_get)

    def test_command_positive(self):
        self.assertTrue(is_crypto_command("сколько стоит биткоин"))
        self.assertTrue(is_crypto_command("курс эфира"))
        self.assertTrue(is_crypto_command("как там солана"))
        self.assertTrue(is_crypto_command("что с криптой"))
        self.assertTrue(is_crypto_command("покажи крипту"))
        self.assertTrue(is_crypto_command("биткоин"))
        self.assertTrue(is_crypto_command("купи биткоин"))
        self.assertTrue(is_crypto_command("продай эфир"))
        self.assertTrue(is_crypto_command("поторгуй криптой"))
        self.assertTrue(is_crypto_command("сколько стоит тонкоин"))
        self.assertTrue(is_crypto_command("курс грама"))
        self.assertFalse(is_crypto_command("купи сто грамм сыра"))
        self.assertTrue(self.skill.can_handle(RequestContext(raw_text="сколько стоит биткоин")))

    def test_command_negative(self):
        self.assertFalse(is_crypto_command("что такое биткоин"))
        self.assertFalse(is_crypto_command("что такое криптовалюта"))
        self.assertFalse(is_crypto_command("эфир"))
        self.assertFalse(is_crypto_command("в эфире рекорд"))
        self.assertFalse(is_crypto_command("включи эфир"))
        self.assertFalse(is_crypto_command("купи сбер"))
        self.assertFalse(is_crypto_command("как там портфель"))
        self.assertFalse(is_crypto_command("поторгуй"))
        self.assertFalse(is_crypto_command("посоветуй по крипте"))
        self.assertFalse(is_crypto_command("зачем тебе крипта"))
        self.assertFalse(is_crypto_command("зачем тебе биткоин"))
        self.assertFalse(self.skill.can_handle(RequestContext(raw_text="какая погода")))

    def test_wiki_keeps_encyclopedia(self):
        self.assertTrue(is_wiki_command("что такое биткоин"))
        self.assertFalse(is_crypto_command("что такое биткоин"))

    def test_stocks_yields_crypto_phrases(self):
        stocks = StocksSkill()
        self.assertTrue(stocks.can_handle(RequestContext(raw_text="поторгуй")))
        self.assertTrue(stocks.can_handle(RequestContext(raw_text="купи сбер")))
        self.assertFalse(stocks.can_handle(RequestContext(raw_text="поторгуй криптой")))
        self.assertFalse(stocks.can_handle(RequestContext(raw_text="купи биткоин")))
        self.assertFalse(stocks.can_handle(RequestContext(raw_text="сколько стоит биткоин")))
        self.assertFalse(stocks.can_handle(RequestContext(raw_text="посоветуй по крипте")))

    def test_router_order(self):
        wiki_i = ALL_SKILLS.index(wikipedia_skill)
        crypto_i = ALL_SKILLS.index(crypto_skill)
        stocks_i = ALL_SKILLS.index(stocks_skill)
        self.assertLess(wiki_i, crypto_i)
        self.assertLess(crypto_i, stocks_i)

    def test_format_usd(self):
        self.assertIn("доллар", _format_usd(80))
        self.assertIn("млн", _format_usd(1_200_000))

    def test_extract_quote(self):
        self.assertEqual(_extract_quote("купи биткоин"), 0.0)
        self.assertEqual(_extract_quote("купи биткоин на 20 долларов"), 20.0)
        self.assertIsNone(_extract_quote("купи все биткоин"))

    def test_execute_quote(self):
        spoken: list[str] = []
        with self._patch_ticker():
            self.skill.execute(RequestContext(raw_text="сколько стоит биткоин", speak=spoken.append))
        self.assertEqual(len(spoken), 1)
        self.assertIn("Биткоин", spoken[0])
        self.assertIn("доллар", spoken[0])

    def test_voice_trade_off_blocks_orders(self):
        spoken: list[str] = []
        with (
            patch("jarvis_markets.crypto.common._voice_trade_enabled", return_value=False),
            patch("jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed") as signed,
            self._patch_ticker(),
        ):
            self.skill.execute(RequestContext(raw_text="закрой биткоин", speak=spoken.append))
            signed.assert_not_called()
        self.assertEqual(spoken, ["Сделки крипты выключены."])

    def test_voice_open_commands_do_not_place(self):
        spoken: list[str] = []
        with (
            patch.dict(os.environ, {"BYBIT_API_KEY": "k", "BYBIT_API_SECRET": "s"}, clear=False),
            patch("jarvis_markets.crypto.common._voice_trade_enabled", return_value=True),
            patch("jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed") as signed,
            self._patch_ticker(),
        ):
            for phrase in (
                "купи биткоин",
                "продай эфир",
                "открой лонг home на 20 долларов",
                "открой шорт home на 20 долларов",
            ):
                spoken.clear()
                self.skill.execute(RequestContext(raw_text=phrase, speak=spoken.append))
                self.assertEqual(
                    spoken,
                    ["Открытие фьючерсов голосом выключено. Могу закрыть уже открытую позицию."],
                )
            signed.assert_not_called()

    def test_desk_period_is_six_hours(self):
        from jarvis_markets.crypto import common as crypto_common

        self.assertEqual(crypto_common._DESK_PERIOD_SEC, 6 * 60 * 60)
        self.assertEqual(crypto_common._WATCH_PERIOD_SEC, 12 * 60)

    def test_http_session_pool(self):
        adapter = self.skill._session.get_adapter("https://api.bybit.com")
        self.assertGreaterEqual(adapter._pool_maxsize, 16)
        self.assertGreaterEqual(adapter._pool_connections, 16)

    def test_public_get_retries_502(self):
        bad = Mock(status_code=502, content=b"gateway", text="gateway")
        good = Mock(status_code=200, content=b'{"retCode":0,"result":{}}')
        good.json.return_value = {"retCode": 0, "result": {}}
        self.skill._session.get = Mock(side_effect=[bad, good])
        with patch("jarvis_markets.crypto.quotes.time.sleep"):
            data = self.skill._public_get("/v5/market/tickers", {"category": "spot"}, "retry502")
        self.assertEqual(data["retCode"], 0)
        self.assertEqual(self.skill._session.get.call_count, 2)

    def test_public_get_bad_json(self):
        resp = Mock(status_code=200, content=b"<html>")
        resp.json.side_effect = json.JSONDecodeError("x", "doc", 0)
        self.skill._session.get = Mock(return_value=resp)
        with patch("jarvis_markets.crypto.quotes.time.sleep"):
            with self.assertRaises(RuntimeError) as ctx:
                self.skill._public_get("/v5/x", {}, "bad-json")
        self.assertIn("json", str(ctx.exception).lower())

    def test_window_close_is_not_crypto(self):
        for phrase in (
            "закрой браузер",
            "закрой окно",
            "закрой все окна",
            "закрой фильм",
            "закрой телеграм",
        ):
            self.assertFalse(is_crypto_command(phrase), phrase)
            self.assertFalse(self.skill.can_handle(RequestContext(raw_text=phrase)), phrase)

    def test_execute_watchlist(self):
        spoken: list[str] = []
        with (
            patch.dict(
                os.environ,
                {
                    "CRYPTO_WATCHLIST": "bitcoin,ethereum",
                    "BYBIT_API_KEY": "",
                    "BYBIT_API_SECRET": "",
                    "CRYPTO_API_KEY": "",
                    "CRYPTO_API_SECRET": "",
                },
                clear=False,
            ),
            self._patch_ticker(),
        ):
            self.skill._api_key = ""
            self.skill.execute(RequestContext(raw_text="что с криптой", speak=spoken.append))
        self.assertIn("Биткоин", spoken[0])
        self.assertIn("Эфир", spoken[0])

    def test_followup_after_quote(self):
        spoken: list[str] = []
        with (
            patch.dict(
                os.environ,
                {
                    "BYBIT_API_KEY": "",
                    "BYBIT_API_SECRET": "",
                    "CRYPTO_API_KEY": "",
                    "CRYPTO_API_SECRET": "",
                },
                clear=False,
            ),
            self._patch_ticker(),
        ):
            self.skill.execute(RequestContext(raw_text="биткоин", speak=spoken.append))
            self.assertTrue(self.skill.accepts_followup(RequestContext(raw_text="подробнее")))
            self.skill.execute(RequestContext(raw_text="подробнее", speak=spoken.append))
        self.assertIn("Биткоин", spoken[1])

    def test_timeout(self):
        spoken: list[str] = []
        with patch.object(self.skill, "_ticker", side_effect=__import__("requests").Timeout):
            self.skill.execute(RequestContext(raw_text="курс биткоина", speak=spoken.append))
        self.assertEqual(spoken, ["Крипта молчит."])

    def test_init_does_not_start_desk(self):
        self.assertFalse(getattr(self.skill, "_desk_thread", None) and self.skill._desk_thread.is_alive())

    def test_registered_as_optional(self):
        self.assertIn("crypto", OPTIONAL_IDS)
        self.assertEqual(skill_id_of(crypto_skill), "crypto")

    def test_separate_trade_toggles(self):
        import skill_settings

        self.assertTrue(hasattr(CryptoSkill, "start_background"))
        self.assertEqual(skill_settings.CRYPTO_VOICE_TRADE_KEY, "crypto_voice_trade")
        self.assertEqual(skill_settings.CRYPTO_AUTO_TRADE_KEY, "crypto_auto_trade")
        self.assertEqual(skill_settings.VOICE_TRADE_KEY, "stocks_voice_trade")
        self.assertNotEqual(CRYPTO_VOICE_TRADE_KEY, skill_settings.VOICE_TRADE_KEY)
        self.assertNotEqual(CRYPTO_AUTO_TRADE_KEY, skill_settings.AUTO_TRADE_KEY)
        import inspect
        from pathlib import Path

        trades_src = Path(__import__("jarvis_markets.crypto.trades", fromlist=["trades"]).__file__).read_text(
            encoding="utf-8"
        )
        self.assertNotIn('"category": "spot"', trades_src)
        self.assertFalse(hasattr(CryptoSkill, "_place_order"))
        close_src = inspect.getsource(CryptoSkill._send_close_orders)
        self.assertIn("/v5/order/create", close_src)
        self.assertIn("reduceOnly", close_src)
        self.assertIn('"linear"', close_src)


if __name__ == "__main__":
    unittest.main()
