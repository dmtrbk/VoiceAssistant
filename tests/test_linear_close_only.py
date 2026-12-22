# Сопровождение открытых linear-позиций без реальных ордеров.

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.close_policy import (
    MIN_MARK_GAP_PCT,
    MIN_TRAIL_PCT,
    ExitParams,
    ManageState,
    decide_exit,
    partial_close_qty,
    trail_stop_price,
)
from jarvis_markets.crypto.linear.config import LinearConfig
from jarvis_markets.crypto.linear.desk_linear import LinearDesk
from jarvis_markets.crypto.linear.service import ensure_started, is_running
from jarvis_markets.crypto.linear.settings_store import current as linear_current


def _row(
    symbol: str,
    *,
    side: str,
    size: str,
    entry: str,
    mark: str,
    pnl: str,
    liq: str,
    sl: str = "0",
    idx: int = 0,
) -> dict:
    return {
        "symbol": symbol,
        "side": side,
        "size": size,
        "avgPrice": entry,
        "markPrice": mark,
        "unrealisedPnl": pnl,
        "liqPrice": liq,
        "stopLoss": sl,
        "takeProfit": "0",
        "positionIdx": idx,
        "leverage": "2",
    }


class TestClosePolicy(unittest.TestCase):
    def test_loss_beats_profit(self):
        params = ExitParams()
        state = ManageState(first_seen=0, best_mark=90, partial_done=False)
        decision = decide_exit(
            side="long",
            entry=100,
            mark=97,
            pnl=-3,
            liq=50,
            stop_loss=0,
            state=state,
            params=params,
            now=10,
        )
        self.assertEqual(decision.action, "close_all")
        self.assertEqual(decision.reason, "loss_stop")

    def test_liq_buffer_closes(self):
        params = ExitParams(liq_buffer_pct=8)
        state = ManageState(first_seen=0, best_mark=100)
        decision = decide_exit(
            side="long",
            entry=100,
            mark=100,
            pnl=0,
            liq=95,
            stop_loss=90,
            state=state,
            params=params,
            now=1,
        )
        self.assertEqual(decision.reason, "liq_buffer")

    def test_trail_only_tightens(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=0.5, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=110, partial_done=True)
        decision = decide_exit(
            side="long",
            entry=100,
            mark=109.6,
            pnl=9,
            liq=40,
            stop_loss=109.0,
            state=state,
            params=params,
            now=1,
        )
        self.assertIn(decision.action, {"hold", "tighten_stop"})
        if decision.action == "tighten_stop":
            self.assertGreaterEqual(decision.stop_price or 0, 109.0)

    def test_saved_tight_trail_does_not_sit_on_mark(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=0.5, loss_stop_pct=2.0)
        # Шорт как HOME: плюс уже есть, лучший mark 96.2, обычный отскок до 96.7.
        state = ManageState(first_seen=0, best_mark=96.2, partial_done=True)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=96.7,
            pnl=3.3,
            liq=200,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
        )
        self.assertNotEqual(decision.reason, "trail")
        self.assertNotEqual(decision.action, "close_all")
        if decision.action == "tighten_stop":
            stop = float(decision.stop_price or 0)
            self.assertGreaterEqual(stop, 96.7 * (1.0 + MIN_MARK_GAP_PCT / 100.0) - 1e-9)
        wide = trail_stop_price("short", 96.2, params)
        self.assertAlmostEqual(wide, 96.2 * (1.0 + MIN_TRAIL_PCT / 100.0))
        self.assertGreater(wide, 96.7)

    def test_first_trail_touch_closes_only_part(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=1.5, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=96.0, partial_done=False)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=97.6,
            pnl=2.4,
            liq=200,
            stop_loss=98.5,
            state=state,
            params=params,
            now=1,
        )
        self.assertEqual(decision.action, "close_partial")
        self.assertEqual(decision.reason, "profit_partial")

    def test_trail_after_partial_closes_remainder(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=1.5, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=96.0, partial_done=True)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=97.6,
            pnl=2.4,
            liq=200,
            stop_loss=98.5,
            state=state,
            params=params,
            now=1,
        )
        self.assertEqual(decision.action, "close_all")
        self.assertEqual(decision.reason, "trail")

    def test_partial_respects_lot(self):
        qty = partial_close_qty(10, 1 / 3, round_qty=lambda q: float(int(q)), min_qty=1)
        self.assertEqual(qty, 3.0)
        skipped = partial_close_qty(1, 1 / 3, round_qty=lambda q: float(int(q)), min_qty=1)
        self.assertIsNone(skipped)


class TestCloseOnlyDesk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = LinearConfig(
            paper=False,
            kill_equity_floor_usd=1.0,
            kill_daily_loss_usd=1000.0,
            loss_stop_pct=2.0,
            profit_arm_pct=1.0,
            profit_partial_frac=1.0 / 3.0,
            trail_pct=1.5,
            liq_buffer_pct=8.0,
            runtime_dir=Path(self.tmp.name),
        )
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="9", entry="100", mark="97", pnl="-3", liq="40", sl="0")
        ]
        self.signed_calls: list[tuple[str, str, dict]] = []
        pub = patch(
            "jarvis_markets.crypto.linear.bybit_rest.BybitRest.public_get",
            side_effect=self._public,
        )
        signed = patch(
            "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
            side_effect=self._signed,
        )
        pub.start()
        signed.start()
        self.addCleanup(pub.stop)
        self.addCleanup(signed.stop)
        self.desk = LinearDesk(self.cfg)
        self.desk.rest.api_key = "k"
        self.desk.rest.api_secret = "s"
        self.desk._closes_15m = lambda _symbol: None  # type: ignore[method-assign]

    def _public(self, path, params=None):
        return {
            "retCode": 0,
            "result": {
                "list": [
                    {
                        "symbol": "HOMEUSDT",
                        "status": "Trading",
                        "settleCoin": "USDT",
                        "priceFilter": {"tickSize": "0.01"},
                        "lotSizeFilter": {"qtyStep": "1", "minOrderQty": "1", "minNotionalValue": "5"},
                    }
                ]
            },
        }

    def _signed(self, method, path, params=None):
        body = dict(params or {})
        self.signed_calls.append((method, path, body))
        if path == "/v5/position/list":
            self.assertEqual(body.get("category"), "linear")
            self.assertEqual(body.get("settleCoin"), "USDT")
            return {"retCode": 0, "result": {"list": list(self.positions)}}
        if path == "/v5/account/wallet-balance":
            return {
                "retCode": 0,
                "result": {"list": [{"totalEquity": "200", "totalAvailableBalance": "200", "totalWalletBalance": "200"}]},
            }
        if path == "/v5/asset/asset-overview":
            return {
                "retCode": 0,
                "result": {
                    "totalEquity": "200",
                    "list": [{"accountType": "FundingAccount", "totalEquity": "0"}],
                },
            }
        if path == "/v5/order/realtime":
            return {"retCode": 0, "result": {"list": []}}
        return {"retCode": 0, "result": {}}

    def _creates(self):
        return [body for _m, path, body in self.signed_calls if path == "/v5/order/create"]

    def test_sees_manual_home_and_closes_long_reduce_only(self):
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["symbol"], "HOMEUSDT")
        self.assertEqual(created[0]["side"], "Sell")
        self.assertTrue(created[0]["reduceOnly"])
        self.assertEqual(created[0]["qty"], "9")
        self.assertEqual(created[0]["category"], "linear")

    def test_short_closes_with_buy(self):
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="6", entry="100", mark="103", pnl="-3", liq="200", sl="0")
        ]
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertEqual(created[0]["side"], "Buy")
        self.assertTrue(created[0]["reduceOnly"])
        self.assertEqual(created[0]["qty"], "6")

    def test_missing_position_sends_nothing(self):
        self.positions = []
        self.desk.supervise_once(now=100)
        self.assertEqual(self._creates(), [])

    def test_position_list_error_sends_nothing(self):
        def boom(method, path, params=None):
            if path == "/v5/position/list":
                raise RuntimeError("network")
            return self._signed(method, path, params)

        self.desk.executor.rest.signed = boom  # type: ignore[method-assign]
        self.desk.rest.signed = boom  # type: ignore[method-assign]
        self.desk.supervise_once(now=100)
        self.assertEqual(self._creates(), [])

    def test_paper_logs_without_orders(self):
        self.desk.cfg.paper = True
        self.desk.supervise_once(now=100)
        paths = [path for _m, path, _b in self.signed_calls]
        self.assertNotIn("/v5/order/create", paths)
        self.assertNotIn("/v5/position/trading-stop", paths)
        self.assertNotIn("/v5/position/switch-isolated", paths)
        self.assertNotIn("/v5/position/set-leverage", paths)

    def test_partial_profit_does_not_exceed_size(self):
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="9", entry="100", mark="102", pnl="2", liq="40", sl="101.6")
        ]
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0]["reduceOnly"])
        self.assertLessEqual(float(created[0]["qty"]), 9)
        self.assertGreater(float(created[0]["qty"]), 0)
        self.assertLess(float(created[0]["qty"]), 9)

    def test_no_entry_order_from_signal_path(self):
        self.positions = []
        self.desk._emit_signal("HOMEUSDT")
        with self.assertRaises(RuntimeError):
            self.desk.executor.place_entry_postonly(None, bar_ts=1, bbo_bid=1, bbo_ask=2)  # type: ignore[arg-type]
        self.assertEqual(self._creates(), [])

    def test_kill_uses_unified_plus_funding(self):
        self.cfg.kill_equity_floor_usd = 100.0
        self.positions = []

        def funded(method, path, params=None):
            if path == "/v5/account/wallet-balance":
                return {
                    "retCode": 0,
                    "result": {"list": [{"totalEquity": "33", "totalAvailableBalance": "33", "totalWalletBalance": "33"}]},
                }
            if path == "/v5/asset/asset-overview":
                return {
                    "retCode": 0,
                    "result": {"list": [{"accountType": "FundingAccount", "totalEquity": "170"}]},
                }
            return self._signed(method, path, params)

        self.desk.executor.rest.signed = funded  # type: ignore[method-assign]
        self.desk.rest.signed = funded  # type: ignore[method-assign]
        self.desk.account.rest.signed = funded  # type: ignore[method-assign]
        self.desk.supervise_once(now=100)
        self.assertFalse(self.desk._kill)
        self.assertEqual(self.cfg.kill_equity_floor_usd, 100.0)

    def test_incomplete_capital_does_not_kill(self):
        self.cfg.kill_equity_floor_usd = 100.0
        self.positions = []

        def unified_only(method, path, params=None):
            if path == "/v5/account/wallet-balance":
                return {
                    "retCode": 0,
                    "result": {"list": [{"totalEquity": "33", "totalAvailableBalance": "33", "totalWalletBalance": "33"}]},
                }
            if path == "/v5/asset/asset-overview":
                raise RuntimeError("overview down")
            return self._signed(method, path, params)

        self.desk.executor.rest.signed = unified_only  # type: ignore[method-assign]
        self.desk.rest.signed = unified_only  # type: ignore[method-assign]
        self.desk.account.rest.signed = unified_only  # type: ignore[method-assign]
        self.desk.supervise_once(now=100)
        self.assertFalse(self.desk._kill)
        self.assertEqual(self.cfg.kill_equity_floor_usd, 100.0)

    def test_kill_still_fires_when_full_capital_below_floor(self):
        self.cfg.kill_equity_floor_usd = 100.0
        self.positions = []

        def thin(method, path, params=None):
            if path == "/v5/account/wallet-balance":
                return {
                    "retCode": 0,
                    "result": {"list": [{"totalEquity": "20", "totalAvailableBalance": "20", "totalWalletBalance": "20"}]},
                }
            if path == "/v5/asset/asset-overview":
                return {
                    "retCode": 0,
                    "result": {"list": [{"accountType": "FundingAccount", "totalEquity": "10"}]},
                }
            return self._signed(method, path, params)

        self.desk.executor.rest.signed = thin  # type: ignore[method-assign]
        self.desk.rest.signed = thin  # type: ignore[method-assign]
        self.desk.account.rest.signed = thin  # type: ignore[method-assign]
        self.desk.supervise_once(now=100)
        self.assertTrue(self.desk._kill)
        self.assertEqual(self.cfg.kill_equity_floor_usd, 100.0)

    def test_desk_disabled_does_not_start(self):
        self.assertFalse(linear_current().desk_enabled)
        ensure_started()
        self.assertFalse(is_running())


if __name__ == "__main__":
    unittest.main()
