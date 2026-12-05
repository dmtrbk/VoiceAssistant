# tests/test_crypto_lifetime.py
# Учёт lifetime_pnl_usd в журнале крипты: одна цифра, перезапись.

import json
import os
import tempfile
import unittest
from unittest import mock

from jarvis_markets.crypto import journal as crypto_journal


class TestCryptoLifetime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "jarvis_crypto_trades.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_compute_buy_hold_mark(self):
        trades = [
            {"ticker": "BTC", "side": "buy", "quote": 100.0, "price": 50.0},
        ]
        # qty=2, cost=100; mark 60 → value 120 → pnl +20
        pnl = crypto_journal.compute_lifetime_from_trades(trades, {"BTC": 60.0})
        self.assertEqual(pnl, 20.0)

    def test_compute_realized_sell(self):
        trades = [
            {"ticker": "ETH", "side": "buy", "quote": 100.0, "price": 10.0},
            {"ticker": "ETH", "side": "sell", "quote": 80.0, "price": 16.0},
        ]
        # bought 10 @10 cost 100; sold 5 @16 proceeds 80; cost_sold 50; realized +30; left 5 cost 50
        pnl = crypto_journal.compute_lifetime_from_trades(trades, {"ETH": 10.0})
        # unrealized 5*10-50=0 → total 30
        self.assertEqual(pnl, 30.0)

    def test_empty_trades_none(self):
        self.assertIsNone(crypto_journal.compute_lifetime_from_trades([], {"BTC": 1}))

    def test_realized_ignores_open_position_markup(self):
        trades = [
            {"ticker": "ETH", "side": "buy", "quote": 100.0, "price": 10.0},
            {"ticker": "ETH", "side": "sell", "quote": 80.0, "price": 16.0},
        ]
        # Закрыто +30; остаток 5 монет по себестоимости 10 — в цифру не идёт даже при цене 20.
        self.assertEqual(crypto_journal.compute_realized_from_trades(trades), 30.0)
        self.assertEqual(crypto_journal.compute_lifetime_from_trades(trades, {"ETH": 20.0}), 80.0)

    def test_recompute_without_prices_is_realized_only(self):
        trades = [{"ticker": "SOL", "side": "buy", "quote": 50.0, "price": 25.0}]
        crypto_journal._write_trades(trades, path=self.path, lifetime_pnl_usd=99.0)
        value = crypto_journal.recompute_lifetime_pnl(path=self.path)
        self.assertEqual(value, 0.0)  # позиция открыта — заработанного ещё нет
        self.assertEqual(crypto_journal.read_lifetime_pnl(self.path), 0.0)

    def test_recompute_overwrites_single_number(self):
        trades = [
            {"ticker": "SOL", "side": "buy", "quote": 50.0, "price": 25.0},
        ]
        crypto_journal._write_trades(trades, path=self.path, lifetime_pnl_usd=1.0)
        self.assertEqual(crypto_journal.read_lifetime_pnl(self.path), 1.0)
        value = crypto_journal.recompute_lifetime_pnl(
            mark_prices={"SOL": 30.0},
            path=self.path,
        )
        # qty=2 cost=50 mark=60 → +10
        self.assertEqual(value, 10.0)
        self.assertEqual(crypto_journal.read_lifetime_pnl(self.path), 10.0)
        with open(self.path, encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["lifetime_pnl_usd"], 10.0)
        self.assertEqual(len(raw["trades"]), 1)
        # second overwrite
        value2 = crypto_journal.recompute_lifetime_pnl(
            mark_prices={"SOL": 20.0},
            path=self.path,
        )
        self.assertEqual(value2, -10.0)
        self.assertEqual(crypto_journal.read_lifetime_pnl(self.path), -10.0)

    def test_preserves_lifetime_when_appending_trades_until_recompute(self):
        crypto_journal._write_trades(
            [{"ticker": "BTC", "side": "buy", "quote": 10.0, "price": 1.0}],
            path=self.path,
            lifetime_pnl_usd=7.5,
        )
        trades = crypto_journal._read_trades(self.path)
        trades.append({"ticker": "BTC", "side": "buy", "quote": 10.0, "price": 1.0})
        crypto_journal._write_trades(trades, path=self.path)  # KEEP lifetime
        self.assertEqual(crypto_journal.read_lifetime_pnl(self.path), 7.5)

    def test_keeps_more_than_two_hundred_trades(self):
        from jarvis_markets.crypto import common as crypto_common

        self.assertGreaterEqual(crypto_common._TRADE_HISTORY_KEEP, 5000)
        trades = [
            {"ticker": "BTC", "side": "buy", "quote": 1.0, "price": 1.0}
            for _ in range(250)
        ]
        crypto_journal._write_trades(trades, path=self.path)
        self.assertEqual(len(crypto_journal._read_trades(self.path)), 250)

    def test_sell_line_includes_pnl(self):
        buys = [{"ticker": "WOO", "side": "buy", "quote": 40.0, "price": 0.01}]
        pnl = crypto_journal.realized_pnl_for_sell(
            buys, ticker="WOO", quote=39.0, price=0.01144
        )
        self.assertIsNotNone(pnl)
        self.assertGreater(pnl, 0)
        line = crypto_journal.format_trade_line(
            {
                "ts": "02.11 10:15",
                "side": "sell",
                "name": "WOO",
                "ticker": "WOO",
                "quote": 39.0,
                "price": 0.01144,
                "pnl_usd": pnl,
            }
        )
        self.assertIn("продал", line)
        self.assertIn(f"({pnl:+.2f}$)", line)
        buy_line = crypto_journal.format_trade_line(
            {
                "ts": "02.11 09:00",
                "side": "buy",
                "name": "WOO",
                "ticker": "WOO",
                "quote": 40.0,
                "price": 0.01,
            }
        )
        self.assertNotIn("$)", buy_line)

    def test_fees_cut_realized_pnl(self):
        trades = [
            {"ticker": "WOO", "side": "buy", "quote": 40.0, "price": 0.01, "fee_usd": 0.07},
            {"ticker": "WOO", "side": "sell", "quote": 40.0, "price": 0.01, "fee_usd": 0.07},
        ]
        self.assertEqual(crypto_journal.compute_realized_from_trades(trades), -0.14)
        pnl = crypto_journal.realized_pnl_for_sell(
            trades[:1], ticker="WOO", quote=40.0, price=0.01, fee_usd=0.07
        )
        self.assertEqual(pnl, -0.14)

    def test_sync_adds_missing_sell_and_fees(self):
        trades = [
            {
                "ts": "03.11 16:07",
                "ts_epoch": 1793711256,
                "ticker": "PARTI",
                "name": "PARTI",
                "side": "buy",
                "quote": 40.0,
                "price": 0.04547,
            }
        ]
        fills = [
            {
                "symbol": "PARTIUSDT",
                "side": "Buy",
                "orderId": "b1",
                "execQty": "879.7",
                "execPrice": "0.04547",
                "execValue": "40.0",
                "execFee": "1.58346",
                "feeCurrency": "PARTI",
                "execTime": "1793711256000",
            },
            {
                "symbol": "PARTIUSDT",
                "side": "Sell",
                "orderId": "s1",
                "execQty": "878.1",
                "execPrice": "0.04505",
                "execValue": "39.56",
                "execFee": "0.071",
                "feeCurrency": "USDT",
                "execTime": "1793713656000",
            },
        ]
        updated, notes, changed = crypto_journal.sync_journal_with_fills(
            trades, fills, {"PARTI": 0.05}
        )
        self.assertTrue(changed)
        self.assertTrue(any("PARTI" in n for n in notes))
        self.assertEqual(len(updated), 2)
        self.assertEqual(updated[1]["side"], "sell")
        self.assertAlmostEqual(float(updated[0]["fee_usd"]), 1.58346 * 0.04547, places=3)
        self.assertAlmostEqual(float(updated[1]["fee_usd"]), 0.071, places=3)
        self.assertLess(float(updated[1]["pnl_usd"]), 0)
        self.assertNotIn("PARTI", crypto_journal.open_lots(updated))
        self.assertAlmostEqual(
            crypto_journal.compute_realized_from_trades(updated),
            float(updated[1]["pnl_usd"]),
        )

    def test_sync_keeps_open_lot_if_wallet_holds(self):
        trades = [
            {
                "ts": "03.11 16:34",
                "ts_epoch": 1793712875,
                "ticker": "LTC",
                "side": "buy",
                "quote": 40.0,
                "price": 55.12,
                "fee_usd": 0.07,
            }
        ]
        updated, notes, changed = crypto_journal.sync_journal_with_fills(
            trades, [], {"LTC": 0.72}
        )
        self.assertFalse(changed)
        self.assertEqual(notes, [])
        self.assertEqual(len(updated), 1)

    def test_journal_price_keeps_pepe_digits(self):
        self.assertEqual(crypto_journal._journal_price(5.166e-06), 5.166e-06)
        self.assertNotEqual(round(5.166e-06, 6), 5.166e-06)
        self.assertAlmostEqual(crypto_journal._journal_price(0.03121), 0.03121, places=8)

    def test_spot_fill_history_chunks_by_7_days(self):
        """Bybit не принимает окно >7 дней — режем на чанки."""
        span_ms = 7 * 24 * 60 * 60 * 1000
        now_ms = 1_800_000_000_000
        start_ms = now_ms - (span_ms * 2) - 60_000
        calls: list[tuple[int, int]] = []

        class _Fake(crypto_journal.CryptoJournalMixin):
            def _signed(self, method, path, params=None):
                start = int(params["startTime"])
                end = int(params["endTime"])
                calls.append((start, end))
                return {"result": {"list": [], "nextPageCursor": ""}}

        with mock.patch("jarvis_markets.crypto.journal.time.time", return_value=now_ms / 1000.0):
            rows = _Fake()._spot_fill_history(start_ms)

        self.assertEqual(rows, [])
        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(calls[0][0], start_ms)
        self.assertEqual(calls[-1][1], now_ms)
        for start, end in calls:
            self.assertLessEqual(end - start, span_ms)
        for i in range(1, len(calls)):
            self.assertEqual(calls[i][0], calls[i - 1][1] + 1)


if __name__ == "__main__":
    unittest.main()
