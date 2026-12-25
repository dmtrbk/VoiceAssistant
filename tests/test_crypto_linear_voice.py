# Закрытие linear-позиций без реальных ордеров. Голосом действия запрещены — только Telegram/чат.

from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest.mock import patch

from skills.base import RequestContext, VOICE_TRADE_BLOCK
from jarvis_markets.crypto.skill import CryptoSkill
from jarvis_markets.crypto.quotes import is_crypto_command


def _instrument_payload(*symbols: str) -> dict:
    rows = []
    for symbol in symbols:
        rows.append(
            {
                "symbol": symbol,
                "status": "Trading",
                "settleCoin": "USDT",
                "priceFilter": {"tickSize": "0.0001"},
                "lotSizeFilter": {
                    "qtyStep": "1",
                    "minOrderQty": "1",
                    "minNotionalValue": "5",
                },
                "leverageFilter": {"maxLeverage": "10"},
            }
        )
    return {"retCode": 0, "result": {"list": rows}}


def _position(
    symbol: str,
    *,
    side: str,
    size: str,
    pnl: str = "1.5",
    liq: str = "0.8",
) -> dict:
    return {
        "symbol": symbol,
        "side": side,
        "size": size,
        "avgPrice": "1.2",
        "markPrice": "1.25",
        "unrealisedPnl": pnl,
        "liqPrice": liq,
        "leverage": "2",
        "takeProfit": "1.5",
        "stopLoss": "1.0",
        "positionIdx": 0,
    }


class TestLinearVoiceClose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for attr, name in (
            ("_HOLD_PATH", "holds.json"),
            ("_BOUGHT_PATH", "bought.json"),
            ("_TRADE_PATH", "trades.json"),
        ):
            patcher = patch(
                f"jarvis_markets.crypto.common.{attr}",
                os.path.join(self.tmp.name, name),
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        self.skill = CryptoSkill()
        self.positions = [_position("HOMEUSDT", side="Buy", size="10")]
        self.signed_calls: list[tuple[str, str, dict]] = []
        self.env = patch.dict(
            os.environ,
            {"BYBIT_API_KEY": "k", "BYBIT_API_SECRET": "s"},
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.voice = patch(
            "jarvis_markets.crypto.common._voice_trade_enabled",
            return_value=True,
        )
        self.voice.start()
        self.addCleanup(self.voice.stop)
        pub = patch(
            "jarvis_markets.crypto.linear.bybit_rest.BybitRest.public_get",
            side_effect=self._public_get,
        )
        signed = patch(
            "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
            side_effect=self._signed,
        )
        pub.start()
        signed.start()
        self.addCleanup(pub.stop)
        self.addCleanup(signed.stop)
        journal = patch.object(self.skill, "_journal_trade")
        journal.start()
        self.addCleanup(journal.stop)

    def _public_get(self, path, params=None):
        return _instrument_payload("HOMEUSDT", "BTCUSDT", "ETHUSDT")

    def _signed(self, method, path, params=None):
        body = dict(params or {})
        self.signed_calls.append((method, path, body))
        if path == "/v5/position/list":
            self.assertEqual(body.get("category"), "linear")
            self.assertEqual(body.get("settleCoin"), "USDT")
            return {"retCode": 0, "result": {"list": list(self.positions)}}
        if path == "/v5/order/create":
            return {"retCode": 0, "result": {"orderId": "oid-1"}}
        if path == "/v5/position/trading-stop":
            return {"retCode": 0, "result": {}}
        return {"retCode": 0, "result": {}}

    def _speak(self, text: str, channel: str = "telegram") -> list[str]:
        spoken: list[str] = []
        self.skill.execute(RequestContext(raw_text=text, speak=spoken.append, channel=channel))
        return spoken

    def _creates(self) -> list[dict]:
        return [body for _m, path, body in self.signed_calls if path == "/v5/order/create"]

    def test_close_long_needs_confirm_then_reduce_only(self):
        spoken = self._speak("закрой home")
        self.assertTrue(spoken)
        self.assertIn("Подтверди", spoken[0])
        self.assertIn("HOMEUSDT", spoken[0])
        self.assertEqual(self._creates(), [])
        self.assertTrue(self.skill.accepts_followup(RequestContext(raw_text="да")))
        spoken = self._speak("да")
        created = self._creates()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["category"], "linear")
        self.assertEqual(created[0]["symbol"], "HOMEUSDT")
        self.assertEqual(created[0]["side"], "Sell")
        self.assertTrue(created[0]["reduceOnly"])
        self.assertEqual(created[0]["qty"], "10")
        self.assertIn("Закрыл", spoken[0])

    def test_close_short_uses_buy(self):
        self.positions = [_position("HOMEUSDT", side="Sell", size="7")]
        self._speak("закрой позицию по home")
        self._speak("подтверждаю")
        created = self._creates()
        self.assertEqual(created[0]["side"], "Buy")
        self.assertEqual(created[0]["qty"], "7")
        self.assertTrue(created[0]["reduceOnly"])

    def test_partial_close_percent(self):
        self._speak("закрой 30% home")
        self.assertEqual(self._creates(), [])
        self._speak("выполняй")
        created = self._creates()
        self.assertEqual(created[0]["qty"], "3")
        self.assertTrue(created[0]["reduceOnly"])

    def test_partial_close_half(self):
        self._speak("закрой половину home")
        self._speak("закрывай")
        self.assertEqual(self._creates()[0]["qty"], "5")

    def test_missing_position_does_not_order(self):
        self.positions = []
        spoken = self._speak("закрой home")
        self.assertIn("нет", spoken[0].lower())
        self.assertEqual(self._creates(), [])
        self.assertIsNone(self.skill._pending_action)

    def test_cancel_and_ttl(self):
        self._speak("закрой home")
        spoken = self._speak("нет")
        self.assertIn("Отменил", spoken[0])
        self.assertEqual(self._creates(), [])
        self._speak("закрой home")
        self.skill._pending_action["expires"] = time.time() - 1
        spoken = self._speak("да")
        self.assertIn("истекло", spoken[0])
        self.assertEqual(self._creates(), [])

    def test_new_command_clears_pending(self):
        self._speak("закрой home")
        with patch.object(self.skill, "_speak_one", return_value="Биткоин 1 доллар."):
            spoken = self._speak("сколько стоит биткоин")
        self.assertEqual(spoken, ["Биткоин 1 доллар."])
        self.assertIsNone(self.skill._pending_action)
        self.assertEqual(self._creates(), [])

    def test_read_pnl_and_liq(self):
        spoken = self._speak("покажи home")
        self.assertIn("HOMEUSDT", spoken[0])
        self.assertIn("PnL", spoken[0])
        self.assertIn("ликвидация", spoken[0])
        self.assertEqual(self._creates(), [])

    def test_set_and_clear_stops(self):
        spoken = self._speak("поставь стоп по home на 1.1")
        self.assertIn("Подтверди", spoken[0])
        self._speak("да")
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["category"], "linear")
        self.assertEqual(stops[0]["symbol"], "HOMEUSDT")
        self.assertIn("stopLoss", stops[0])
        self.signed_calls.clear()
        self._speak("убери стоп по home")
        self._speak("да")
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertEqual(stops[0]["stopLoss"], "0")

    def test_voice_trade_off(self):
        with patch("jarvis_markets.crypto.common._voice_trade_enabled", return_value=False):
            spoken = self._speak("закрой home")
        self.assertEqual(spoken, ["Сделки крипты выключены."])
        self.assertEqual(self._creates(), [])

    def test_homeusdt_and_open_refused(self):
        self.assertTrue(is_crypto_command("закрой homeusdt"))
        spoken = self._speak("открой шорт homeusdt на 20 долларов")
        self.assertIn("выключено", spoken[0])
        self.assertEqual(self._creates(), [])
        self.assertFalse(is_crypto_command("закрой окно"))
        self.assertFalse(is_crypto_command("закрой браузер"))

    def test_voice_actions_blocked(self):
        # Голос не должен закрывать позицию и не должен ставить стоп.
        spoken = self._speak("закрой home", channel="voice")
        self.assertEqual(spoken, [VOICE_TRADE_BLOCK])
        self.assertEqual(self._creates(), [])
        spoken = self._speak("поставь стоп по home на 1.1", channel="voice")
        self.assertEqual(spoken, [VOICE_TRADE_BLOCK])
        self.assertEqual(self._creates(), [])

    def test_voice_reading_still_works(self):
        # Чтение (курс/позиция) голосом не блокируется.
        spoken = self._speak("покажи home", channel="voice")
        self.assertIn("HOMEUSDT", spoken[0])
        self.assertEqual(self._creates(), [])


if __name__ == "__main__":
    unittest.main()
