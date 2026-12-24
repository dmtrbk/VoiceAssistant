# Сопровождение открытых linear-позиций без реальных ордеров.

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.desk_owned import remember_order, remember_stop
from jarvis_markets.crypto.linear.close_policy import (
    ADD_MAX_COUNT,
    BE_EXTRA_USD,
    MIN_MARK_GAP_PCT,
    MIN_TRAIL_PCT,
    TYPICAL_TAKER_FEE,
    ExitParams,
    ManageState,
    add_qty_for_short,
    be_arm_threshold_usd,
    breakeven_price,
    decide_exit,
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
    def test_long_is_not_decided_by_short_module(self):
        params = ExitParams()
        state = ManageState(first_seen=0, best_mark=90, partial_done=False)
        with self.assertRaises(ValueError):
            decide_exit(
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

    def test_liq_buffer_closes(self):
        params = ExitParams(liq_buffer_pct=8)
        state = ManageState(first_seen=0, best_mark=100)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=100,
            pnl=0,
            liq=105,
            stop_loss=110,
            state=state,
            params=params,
            now=1,
        )
        self.assertEqual(decision.reason, "liq_buffer")

    def test_empty_liq_price_does_not_close_x25_short_on_leverage_estimate(self):
        params = ExitParams(liq_buffer_pct=8.0)
        estimated = 1.0 * (1.0 + 1.0 / 25.0)
        decision = decide_exit(
            side="short",
            entry=1.0,
            mark=1.0,
            pnl=0.0,
            liq=estimated,
            stop_loss=0,
            state=ManageState(first_seen=0, best_mark=1.0),
            params=params,
            now=1,
            size=20,
            exchange_liq=0.0,
        )
        self.assertNotEqual(decision.reason, "liq_buffer")

    def test_exchange_liq_price_inside_buffer_still_closes_short(self):
        decision = decide_exit(
            side="short",
            entry=1.0,
            mark=1.0,
            pnl=0.0,
            liq=1.05,
            stop_loss=0,
            state=ManageState(first_seen=0, best_mark=1.0),
            params=ExitParams(liq_buffer_pct=8.0),
            now=1,
            size=20,
            exchange_liq=1.05,
        )
        self.assertEqual(decision.reason, "liq_buffer")

    def test_trail_only_tightens(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=0.5, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=96.0, partial_done=True)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=96.4,
            pnl=3.6,
            liq=200,
            stop_loss=97.0,
            state=state,
            params=params,
            now=1,
            size=1,
        )
        self.assertTrue(state.be_armed)
        self.assertIn(decision.action, {"hold", "tighten_stop"})
        if decision.action == "tighten_stop":
            self.assertLessEqual(decision.stop_price or 0, 97.0)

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
            size=1,
        )
        self.assertTrue(state.be_armed)
        self.assertIn(decision.reason, {"trail", "breakeven"})
        self.assertNotEqual(decision.action, "close_all")
        self.assertNotEqual(decision.action, "close_partial")
        if decision.action == "tighten_stop":
            stop = float(decision.stop_price or 0)
            self.assertGreaterEqual(stop, 96.7 * (1.0 + MIN_MARK_GAP_PCT / 100.0) - 1e-9)
        wide = trail_stop_price("short", 96.2, params)
        self.assertAlmostEqual(wide, 96.2 * (1.0 + MIN_TRAIL_PCT / 100.0))
        self.assertGreater(wide, 96.7)

    def test_trail_touch_closes_whole_not_part(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=2.2, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=96.0, partial_done=False)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=98.2,
            pnl=2.4,
            liq=200,
            stop_loss=98.5,
            state=state,
            params=params,
            now=1,
            size=1,
        )
        self.assertEqual(decision.action, "close_all")
        self.assertEqual(decision.reason, "trail")
        self.assertNotEqual(decision.action, "close_partial")

    def test_trail_1_82_pct_does_not_close_short(self):
        params = ExitParams(profit_arm_pct=1.0, trail_pct=1.5, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=96.0, partial_done=False)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=96.0 * (1.0 + 1.82 / 100.0),
            pnl=2.2,
            liq=200,
            stop_loss=98.5,
            state=state,
            params=params,
            now=1,
            size=1,
        )
        self.assertEqual(MIN_TRAIL_PCT, 2.2)
        self.assertNotEqual(decision.reason, "trail")
        self.assertNotEqual(decision.action, "close_all")

    def test_profit_near_two_pct_does_not_close(self):
        params = ExitParams(trail_pct=2.2, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=97.8)
        decision = decide_exit(
            side="short",
            entry=100,
            mark=97.8,
            pnl=2.2,
            liq=200,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=1,
        )
        self.assertTrue(state.be_armed)
        self.assertNotEqual(decision.action, "close_all")
        self.assertNotEqual(decision.action, "close_partial")

    def test_breakeven_not_armed_below_fee_plus_dime(self):
        params = ExitParams(taker_fee=TYPICAL_TAKER_FEE, be_extra_usd=BE_EXTRA_USD)
        size = 1.0
        entry = 100.0
        mark = 99.9
        threshold = be_arm_threshold_usd(size=size, entry=entry, mark=mark, params=params)
        fees = size * entry * TYPICAL_TAKER_FEE + size * mark * TYPICAL_TAKER_FEE
        self.assertAlmostEqual(threshold, fees + 0.10)
        self.assertGreater(threshold, 0.10)
        state = ManageState(first_seen=0, best_mark=mark)
        decision = decide_exit(
            side="short",
            entry=entry,
            mark=mark,
            pnl=0.10,
            liq=200,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=size,
        )
        self.assertFalse(state.be_armed)
        self.assertNotEqual(decision.reason, "breakeven")
        if decision.action == "tighten_stop":
            self.assertGreater(float(decision.stop_price or 0), entry)

    def test_breakeven_arms_and_closes_on_return(self):
        params = ExitParams(taker_fee=TYPICAL_TAKER_FEE, be_extra_usd=BE_EXTRA_USD)
        size = 10.0
        entry = 100.0
        mark = 97.5
        threshold = be_arm_threshold_usd(size=size, entry=entry, mark=mark, params=params)
        pnl = (entry - mark) * size
        self.assertGreaterEqual(pnl, threshold)
        state = ManageState(first_seen=0, best_mark=mark)
        armed = decide_exit(
            side="short",
            entry=entry,
            mark=mark,
            pnl=pnl,
            liq=200,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=size,
        )
        self.assertTrue(state.be_armed)
        self.assertNotEqual(armed.action, "close_partial")
        be = breakeven_price("short", entry, params)
        self.assertLess(be, entry)
        back = decide_exit(
            side="short",
            entry=entry,
            mark=be,
            pnl=0.0,
            liq=200,
            stop_loss=0,
            state=state,
            params=params,
            now=2,
            size=size,
        )
        self.assertEqual(back.action, "close_all")
        self.assertEqual(back.reason, "breakeven")

    def test_zero_fee_falls_back_to_typical_taker(self):
        params = ExitParams(taker_fee=0.0)
        threshold = be_arm_threshold_usd(size=10, entry=100, mark=100, params=params)
        self.assertAlmostEqual(threshold, 10 * 100 * TYPICAL_TAKER_FEE * 2 + 0.10)

    def test_short_add_qty_stays_within_cap(self):
        qty = add_qty_for_short(
            mark=1.0,
            min_qty=1,
            min_notional=5,
            qty_step=1,
            round_qty=lambda q: float(int(q)),
        )
        self.assertEqual(qty, 5.0)
        too_big = add_qty_for_short(
            mark=100.0,
            min_qty=1,
            min_notional=5,
            qty_step=1,
            round_qty=lambda q: float(int(q)),
        )
        self.assertIsNone(too_big)

    def test_breakeven_waits_for_one_percent_even_if_fees_covered(self):
        params = ExitParams(taker_fee=TYPICAL_TAKER_FEE, be_extra_usd=BE_EXTRA_USD)
        state = ManageState(first_seen=0, best_mark=99.6)
        decide_exit(
            side="short",
            entry=100.0,
            mark=99.6,
            pnl=0.40,
            liq=200,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=1,
        )
        self.assertFalse(state.be_armed)

    def test_short_dump_without_bounce_counts_each_step(self):
        state = ManageState(first_seen=0, best_mark=1.0)
        hits = []
        for i, loss in enumerate((-1.1, -2.2, -3.3, -4.4)):
            decision = decide_exit(
                side="short",
                entry=1.0,
                mark=1.06,
                pnl=loss,
                liq=3.0,
                stop_loss=0,
                state=state,
                params=ExitParams(),
                now=float(i),
                size=20,
                add_trigger_usd=1.0,
            )
            hits.append((decision.action, decision.reason))
            if decision.action == "add":
                state.add_count += 1
        self.assertEqual(hits[:3], [("add", "short_add")] * 3)
        self.assertEqual(hits[3], ("close_all", "add_stop"))

    def test_three_short_adds_then_stop_on_fourth(self):
        params = ExitParams()
        state = ManageState(first_seen=0, best_mark=1.0)
        hits = []
        for i in range(4):
            decision = decide_exit(
                side="short",
                entry=1.0,
                mark=1.06,
                pnl=-1.2,
                liq=3.0,
                stop_loss=0,
                state=state,
                params=params,
                now=float(i),
                size=20,
            )
            hits.append((decision.action, decision.reason))
            if decision.action == "add":
                state.add_count += 1
            decide_exit(
                side="short",
                entry=1.0,
                mark=1.0,
                pnl=-0.2,
                liq=3.0,
                stop_loss=0,
                state=state,
                params=params,
                now=float(i) + 0.5,
                size=20,
            )
        self.assertEqual(hits[:3], [("add", "short_add")] * 3)
        self.assertEqual(hits[3], ("close_all", "add_stop"))
        self.assertEqual(state.add_count, ADD_MAX_COUNT)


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
            trail_pct=2.2,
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
        tg_off = patch("skills.utils.telegram_configured", return_value=False)
        tg_send = patch("skills.utils.send_telegram_notification", return_value=True)
        tg_off.start()
        tg_send.start()
        self.addCleanup(tg_off.stop)
        self.addCleanup(tg_send.stop)
        self.desk = LinearDesk(self.cfg)
        self.desk.rest.api_key = "k"
        self.desk.rest.api_secret = "s"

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

    def test_sees_manual_home_long_and_does_not_close_small_loss(self):
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertFalse(any(body.get("reduceOnly") for body in created))
        self.assertEqual(self.positions[0]["size"], "9")

    def test_short_closes_with_buy(self):
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="1.06", pnl="-1.2", liq="3", sl="0")
        ]
        state_key = ("HOMEUSDT", 0)
        for i in range(3):
            self.positions[0]["unrealisedPnl"] = "-1.2"
            self.positions[0]["markPrice"] = "1.06"
            self.desk.supervise_once(now=100 + i * 2)
            self.positions[0]["unrealisedPnl"] = "-0.2"
            self.positions[0]["markPrice"] = "1.01"
            self.desk.supervise_once(now=101 + i * 2)
        self.positions[0]["unrealisedPnl"] = "-1.2"
        self.positions[0]["markPrice"] = "1.06"
        self.positions[0]["size"] = "35"
        self.desk.supervise_once(now=200)
        created = self._creates()
        adds = [body for body in created if not body.get("reduceOnly")]
        closes = [body for body in created if body.get("reduceOnly")]
        self.assertEqual(len(adds), 3)
        for body in adds:
            self.assertEqual(body["side"], "Sell")
            self.assertEqual(body["category"], "linear")
            self.assertLessEqual(float(body["qty"]) * 1.06, 7.0 + 1e-6)
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["side"], "Buy")
        self.assertTrue(closes[0]["reduceOnly"])
        self.assertEqual(closes[0]["qty"], "35")
        self.assertEqual(self.desk._manage[state_key].add_count, 3)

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
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| вход | HOMEUSDT | long |", trades)
        self.assertIn("qty=9", trades)
        self.assertIn("цена=100", trades)

    def test_paper_stop_is_written_without_order(self):
        self.desk.cfg.paper = True
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.96", pnl="0.8", liq="3", sl="0")
        ]
        self.desk.supervise_once(now=100)
        paths = [path for _m, path, _b in self.signed_calls]
        self.assertNotIn("/v5/order/create", paths)
        self.assertNotIn("/v5/position/trading-stop", paths)
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| вход | HOMEUSDT | short |", trades)
        self.assertIn("| стоп | HOMEUSDT | short |", trades)

    def test_paper_stop_sends_telegram(self):
        sent: list[str] = []
        self.desk.cfg.paper = True
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.96", pnl="0.8", liq="3", sl="0")
        ]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=100)
        self.assertTrue(any("Linear открытие" in text for text in sent))
        stops = [text for text in sent if text.startswith("Linear стоп")]
        self.assertEqual(len(stops), 1)
        self.assertIn("HOMEUSDT short", stops[0])
        self.assertIn("причина", stops[0])
        paths = [path for _m, path, _b in self.signed_calls]
        self.assertNotIn("/v5/position/trading-stop", paths)

    def test_telegram_summary_on_open_and_close(self):
        sent: list[str] = []
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1.25", mark="1.20", pnl="1", liq="3", sl="1.30")
        ]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=100)
            opened = next(text for text in sent if text.startswith("Linear открытие"))
            self.assertIn("Linear открытие", opened)
            self.assertIn("HOMEUSDT short", opened)
            self.assertIn("qty 20", opened)
            self.assertIn("вход 1.25", opened)
            self.assertIn("стоп 1.3", opened)
            self.assertIn("Almaty", opened)
            self.positions = []

            def closed(method, path, params=None):
                body = dict(params or {})
                self.signed_calls.append((method, path, body))
                if path == "/v5/position/list":
                    return {"retCode": 0, "result": {"list": []}}
                if path == "/v5/execution/list":
                    return {
                        "retCode": 0,
                        "result": {
                            "list": [
                                {
                                    "symbol": "HOMEUSDT",
                                    "orderId": "desk-close",
                                    "orderLinkId": "jvdesk-close-1",
                                    "side": "Buy",
                                    "execPrice": "1.10",
                                    "execQty": "20",
                                    "closedSize": "20",
                                    "execTime": "100000",
                                    "createType": "CreateByUser",
                                    "stopOrderType": "",
                                }
                            ]
                        },
                    }
                if path == "/v5/position/closed-pnl":
                    return {
                        "retCode": 0,
                        "result": {
                            "list": [
                                {
                                    "symbol": "HOMEUSDT",
                                    "orderId": "desk-close",
                                    "avgExitPrice": "1.10",
                                    "closedPnl": "2.5",
                                    "qty": "20",
                                }
                            ]
                        },
                    }
                return self._signed(method, path, params)

            self.desk.rest.signed = closed  # type: ignore[method-assign]
            self.desk.executor.rest.signed = closed  # type: ignore[method-assign]
            self.desk.supervise_once(now=110)
        closed_text = next(text for text in sent if text.startswith("Linear закрытие"))
        self.assertIn("Linear закрытие", closed_text)
        self.assertIn("HOMEUSDT short", closed_text)
        self.assertIn("qty 20", closed_text)
        self.assertIn("вход 1.25", closed_text)
        self.assertIn("выход 1.1", closed_text)
        self.assertIn("pnl с комиссиями 2.5", closed_text)
        self.assertIn("причина закрытие столом", closed_text)
        self.assertEqual(self._creates(), [])

    def test_telegram_summary_on_stop_close(self):
        sent: list[str] = []
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="9", entry="100", mark="99.2", pnl="-0.07", liq="40", sl="0")
        ]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=100)
            self.positions = []

            def stopped(method, path, params=None):
                body = dict(params or {})
                self.signed_calls.append((method, path, body))
                if path == "/v5/position/list":
                    return {"retCode": 0, "result": {"list": []}}
                if path == "/v5/execution/list":
                    return {
                        "retCode": 0,
                        "result": {
                            "list": [
                                {
                                    "symbol": "HOMEUSDT",
                                    "orderId": "stop-home",
                                    "side": "Sell",
                                    "execPrice": "98",
                                    "execQty": "9",
                                    "closedSize": "9",
                                    "execTime": "100000",
                                    "createType": "CreateByStopLoss",
                                    "stopOrderType": "StopLoss",
                                }
                            ]
                        },
                    }
                if path == "/v5/position/closed-pnl":
                    return {
                        "retCode": 0,
                        "result": {
                            "list": [
                                {
                                    "symbol": "HOMEUSDT",
                                    "orderId": "stop-home",
                                    "avgExitPrice": "98",
                                    "closedPnl": "-0.4",
                                    "qty": "9",
                                }
                            ]
                        },
                    }
                return self._signed(method, path, params)

            self.desk.rest.signed = stopped  # type: ignore[method-assign]
            self.desk.executor.rest.signed = stopped  # type: ignore[method-assign]
            self.desk.supervise_once(now=110)
        closed_text = next(text for text in sent if text.startswith("Linear закрытие"))
        self.assertIn("Linear закрытие", closed_text)
        self.assertIn("HOMEUSDT long", closed_text)
        self.assertIn("вход 100", closed_text)
        self.assertIn("выход 98", closed_text)
        self.assertIn("pnl с комиссиями -0.4", closed_text)
        self.assertIn("причина fourth_floor", closed_text)
        self.assertEqual(self._creates(), [])

    def test_paper_telegram_summary_on_open_and_close(self):
        sent: list[str] = []
        self.desk.cfg.paper = True
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="9", entry="100", mark="97", pnl="-0.2", liq="40", sl="0")
        ]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=100)
            opened = next(text for text in sent if text.startswith("Linear открытие"))
            self.assertIn("Linear открытие", opened)
            self.assertIn("HOMEUSDT long", opened)
            self.positions = []

            def closed(method, path, params=None):
                body = dict(params or {})
                self.signed_calls.append((method, path, body))
                if path == "/v5/position/list":
                    return {"retCode": 0, "result": {"list": []}}
                if path == "/v5/execution/list":
                    return {
                        "retCode": 0,
                        "result": {
                            "list": [
                                {
                                    "symbol": "HOMEUSDT",
                                    "orderId": "user-home",
                                    "side": "Sell",
                                    "execPrice": "96",
                                    "execQty": "9",
                                    "closedSize": "9",
                                    "execTime": "100000",
                                    "createType": "CreateByUser",
                                    "stopOrderType": "",
                                }
                            ]
                        },
                    }
                if path == "/v5/position/closed-pnl":
                    return {
                        "retCode": 0,
                        "result": {
                            "list": [
                                {
                                    "symbol": "HOMEUSDT",
                                    "orderId": "user-home",
                                    "avgExitPrice": "96",
                                    "closedPnl": "-0.5",
                                    "qty": "9",
                                }
                            ]
                        },
                    }
                return self._signed(method, path, params)

            self.desk.rest.signed = closed  # type: ignore[method-assign]
            self.desk.executor.rest.signed = closed  # type: ignore[method-assign]
            self.desk.supervise_once(now=110)
        closed_text = next(text for text in sent if text.startswith("Linear закрытие"))
        self.assertIn("Linear закрытие", closed_text)
        self.assertIn("HOMEUSDT long", closed_text)
        self.assertIn("вход 100", closed_text)
        self.assertIn("выход 96", closed_text)
        self.assertIn("pnl с комиссиями -0.5", closed_text)
        self.assertIn("причина ручное", closed_text)
        paths = [path for _m, path, _b in self.signed_calls]
        self.assertNotIn("/v5/order/create", paths)
        self.assertNotIn("/v5/position/trading-stop", paths)

    def test_profit_does_not_close_partial(self):
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="9", entry="100", mark="103", pnl="2", liq="40", sl="101.6")
        ]
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertEqual(created, [])
        self.assertTrue(self.desk._manage[("HOMEUSDT", 0)].be_armed)

    def test_paper_add_does_not_send_order(self):
        self.desk.cfg.paper = True
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="1.06", pnl="-1.2", liq="3", sl="0")
        ]
        self.desk.supervise_once(now=100)
        paths = [path for _m, path, _b in self.signed_calls]
        self.assertNotIn("/v5/order/create", paths)
        self.assertEqual(self.desk._manage[("HOMEUSDT", 0)].add_count, 1)

    def test_long_loss_does_not_add(self):
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="9", entry="100", mark="99", pnl="-1.2", liq="40", sl="0")
        ]
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertTrue(all(body.get("reduceOnly") for body in created))
        self.assertFalse(any(body.get("side") == "Buy" and not body.get("reduceOnly") for body in created))

    def test_no_entry_order_from_signal_path(self):
        self.positions = []
        self.desk.supervise_once(now=100)
        self.assertFalse(hasattr(self.desk, "_emit_signal"))
        self.assertFalse(hasattr(self.desk.executor, "place_entry_postonly"))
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

    def test_paper_clears_only_desk_stop(self):
        self.desk.cfg.paper = True
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="9", entry="100", mark="101", pnl="-1", liq="200", sl="101.5")
        ]
        remember_stop(
            self.cfg.runtime_dir,
            symbol="HOMEUSDT",
            position_idx=0,
            stop_loss="101.5",
        )
        self.desk.release_owned_on_paper()
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["stopLoss"], "0")
        self.assertEqual(stops[0]["symbol"], "HOMEUSDT")

    def test_paper_leaves_user_stop(self):
        self.desk.cfg.paper = True
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="9", entry="100", mark="101", pnl="-1", liq="200", sl="103")
        ]
        remember_stop(
            self.cfg.runtime_dir,
            symbol="HOMEUSDT",
            position_idx=0,
            stop_loss="101.5",
        )
        self.desk.release_owned_on_paper()
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertEqual(stops, [])

    def test_paper_cancels_only_desk_reduce_only(self):
        self.desk.cfg.paper = True
        self.positions = []
        remember_order(
            self.cfg.runtime_dir,
            symbol="HOMEUSDT",
            order_id="desk-1",
            order_link_id="jvdesk-abc",
        )

        def orders(method, path, params=None):
            if path == "/v5/order/realtime":
                self.signed_calls.append((method, path, dict(params or {})))
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "HOMEUSDT",
                                "orderId": "desk-1",
                                "orderLinkId": "jvdesk-abc",
                                "reduceOnly": True,
                            },
                            {
                                "symbol": "HOMEUSDT",
                                "orderId": "user-1",
                                "orderLinkId": "",
                                "reduceOnly": True,
                            },
                        ]
                    },
                }
            return self._signed(method, path, params)

        self.desk.rest.signed = orders  # type: ignore[method-assign]
        self.desk.executor.rest.signed = orders  # type: ignore[method-assign]
        self.desk.release_owned_on_paper()
        cancelled = [body.get("orderId") for _m, path, body in self.signed_calls if path == "/v5/order/cancel"]
        self.assertEqual(cancelled, ["desk-1"])

    def _events(self) -> list[dict]:
        path = self.cfg.runtime_dir / "live_events.jsonl"
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def _stop_fills(self) -> list[dict]:
        return [row for row in self._events() if row.get("type") == "stop_fill"]

    def test_exchange_stop_fill_is_logged(self):
        self.positions = [
            _row("ZESTUSDT", side="Buy", size="55", entry="0.1075", mark="0.1092", pnl="0.09", liq="0", sl="0.1091")
        ]
        self.desk.supervise_once(now=1_797_937_460)
        self.positions = []
        exec_ms = 1_797_937_468_462

        def closed(method, path, params=None):
            body = dict(params or {})
            self.signed_calls.append((method, path, body))
            if path == "/v5/position/list":
                return {"retCode": 0, "result": {"list": []}}
            if path == "/v5/execution/list":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "ZESTUSDT",
                                "orderId": "stop-1",
                                "orderLinkId": "",
                                "side": "Sell",
                                "execPrice": "0.109",
                                "execQty": "55",
                                "closedSize": "55",
                                "execTime": str(exec_ms),
                                "createType": "CreateByStopLoss",
                                "stopOrderType": "StopLoss",
                            }
                        ]
                    },
                }
            if path == "/v5/position/closed-pnl":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "ZESTUSDT",
                                "orderId": "stop-1",
                                "avgExitPrice": "0.109",
                                "closedPnl": "0.06940175",
                                "qty": "55",
                            }
                        ]
                    },
                }
            return self._signed(method, path, params)

        self.desk.rest.signed = closed  # type: ignore[method-assign]
        self.desk.executor.rest.signed = closed  # type: ignore[method-assign]
        with self.assertLogs("jarvis_markets.crypto.linear.desk_linear", level="INFO") as caught:
            self.desk.supervise_once(now=1_797_937_470)
        fills = self._stop_fills()
        self.assertEqual(len(fills), 1)
        row = fills[0]
        self.assertEqual(row["symbol"], "ZESTUSDT")
        self.assertEqual(row["qty"], 55.0)
        self.assertEqual(row["exec_price"], 0.109)
        self.assertEqual(row["pnl"], 0.06940175)
        self.assertEqual(row["exec_time_ms"], exec_ms)
        self.assertEqual(row["create_type"], "CreateByStopLoss")
        self.assertEqual(row["stop_order_type"], "StopLoss")
        self.assertTrue(any("стоп сработал ZESTUSDT" in line and "0.109" in line for line in caught.output))
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| вход | ZESTUSDT | long |", trades)
        self.assertIn("| стоп сработал | ZESTUSDT | long |", trades)
        self.assertIn("qty=55", trades)
        self.assertIn("цена=0.109", trades)
        self.assertIn("pnl=0.06940175", trades)
        self.assertEqual(self._creates(), [])
        self.assertFalse(any(path == "/v5/order/create" for _m, path, _b in self.signed_calls))

    def test_manual_close_is_not_logged_as_stop(self):
        sent: list[str] = []
        self.positions = [
            _row("ZESTUSDT", side="Buy", size="55", entry="0.1075", mark="0.1100", pnl="0.14", liq="0", sl="0.1091")
        ]
        self.desk.supervise_once(now=1_797_937_460)
        self.positions = []

        def manual(method, path, params=None):
            body = dict(params or {})
            self.signed_calls.append((method, path, body))
            if path == "/v5/position/list":
                return {"retCode": 0, "result": {"list": []}}
            if path == "/v5/execution/list":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "ZESTUSDT",
                                "orderId": "user-close",
                                "side": "Sell",
                                "execPrice": "0.110",
                                "execQty": "55",
                                "closedSize": "55",
                                "execTime": "1797937468462",
                                "createType": "CreateByClosing",
                                "stopOrderType": "",
                            }
                        ]
                    },
                }
            if path == "/v5/position/closed-pnl":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "ZESTUSDT",
                                "orderId": "user-close",
                                "avgExitPrice": "0.110",
                                "closedPnl": "0.12",
                                "qty": "55",
                            }
                        ]
                    },
                }
            return self._signed(method, path, params)

        self.desk.rest.signed = manual  # type: ignore[method-assign]
        self.desk.executor.rest.signed = manual  # type: ignore[method-assign]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=1_797_937_470)
        self.assertEqual(self._stop_fills(), [])
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| ручное закрытие | ZESTUSDT | long |", trades)
        self.assertIn("цена=0.11", trades)
        self.assertIn("pnl=0.12", trades)
        self.assertNotIn("| стоп сработал |", trades)
        closed = [text for text in sent if text.startswith("Linear закрытие")]
        self.assertEqual(len(closed), 1)
        self.assertIn("ZESTUSDT long", closed[0])
        self.assertIn("причина ручное", closed[0])
        self.assertEqual(self._creates(), [])

    def test_not_modified_stop_does_not_hide_manual_close(self):
        sent: list[str] = []
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.96", pnl="0.8", liq="3", sl="0"),
            _row("ZESTUSDT", side="Buy", size="55", entry="0.1075", mark="0.1100", pnl="0.14", liq="0", sl="0.1091"),
        ]
        self.desk.supervise_once(now=1_797_937_460)
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.96", pnl="0.8", liq="3", sl="0"),
        ]

        def blocked(method, path, params=None):
            body = dict(params or {})
            self.signed_calls.append((method, path, body))
            if path == "/v5/position/trading-stop":
                raise RuntimeError("/v5/position/trading-stop 34040 not modified")
            if path == "/v5/position/list":
                return {"retCode": 0, "result": {"list": list(self.positions)}}
            if path == "/v5/execution/list":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "ZESTUSDT",
                                "orderId": "user-close",
                                "side": "Sell",
                                "execPrice": "0.110",
                                "execQty": "55",
                                "closedSize": "55",
                                "execTime": "1797937468462",
                                "createType": "CreateByClosing",
                                "stopOrderType": "",
                            }
                        ]
                    },
                }
            if path == "/v5/position/closed-pnl":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "ZESTUSDT",
                                "orderId": "user-close",
                                "avgExitPrice": "0.110",
                                "closedPnl": "0.12",
                                "qty": "55",
                            }
                        ]
                    },
                }
            return self._signed(method, path, params)

        self.desk.rest.signed = blocked  # type: ignore[method-assign]
        self.desk.executor.rest.signed = blocked  # type: ignore[method-assign]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=1_797_937_470)
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| ручное закрытие | ZESTUSDT | long |", trades)
        closed = [text for text in sent if text.startswith("Linear закрытие")]
        self.assertEqual(len(closed), 1)
        self.assertIn("причина ручное", closed[0])

    def test_side_flip_logs_manual_close_and_new_entry(self):
        sent: list[str] = []
        self.positions = [
            _row("BMTUSDT", side="Buy", size="853", entry="0.016384", mark="0.0163", pnl="-0.07", liq="0.01", sl="0.01393")
        ]
        self.desk.supervise_once(now=1_797_937_460)
        self.positions = [
            _row("BMTUSDT", side="Sell", size="869", entry="0.016098", mark="0.0162", pnl="-0.09", liq="0.05", sl="0")
        ]

        def flipped(method, path, params=None):
            body = dict(params or {})
            self.signed_calls.append((method, path, body))
            if path == "/v5/position/list":
                return {"retCode": 0, "result": {"list": list(self.positions)}}
            if path == "/v5/execution/list":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "BMTUSDT",
                                "orderId": "manual-bmt",
                                "side": "Sell",
                                "execPrice": "0.016118",
                                "execQty": "853",
                                "closedSize": "853",
                                "execTime": "1797937468462",
                                "createType": "CreateByClosing",
                                "stopOrderType": "",
                            }
                        ]
                    },
                }
            if path == "/v5/position/closed-pnl":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "BMTUSDT",
                                "orderId": "manual-bmt",
                                "avgExitPrice": "0.016118",
                                "closedPnl": "-0.25739463",
                                "qty": "853",
                            }
                        ]
                    },
                }
            return self._signed(method, path, params)

        self.desk.rest.signed = flipped  # type: ignore[method-assign]
        self.desk.executor.rest.signed = flipped  # type: ignore[method-assign]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=1_797_937_470)
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| ручное закрытие | BMTUSDT | long |", trades)
        self.assertIn("| вход | BMTUSDT | short |", trades)
        closed = [text for text in sent if text.startswith("Linear закрытие")]
        self.assertEqual(len(closed), 1)
        self.assertIn("BMTUSDT long", closed[0])
        self.assertIn("причина ручное", closed[0])
        opened = [text for text in sent if text.startswith("Linear открытие") and "BMTUSDT short" in text]
        self.assertEqual(len(opened), 1)

    def test_manual_add_logs_and_sends_telegram(self):
        sent: list[str] = []
        self.positions = [
            _row("LONGXIAUSDT", side="Sell", size="592", entry="0.01182", mark="0.01207", pnl="-0.15", liq="0.04", sl="0")
        ]
        self.desk.supervise_once(now=100)
        self.positions = [
            _row("LONGXIAUSDT", side="Sell", size="1170", entry="0.0119435", mark="0.01211", pnl="-0.19", liq="0.04", sl="0")
        ]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=130)
            self.desk.supervise_once(now=140)
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertEqual(trades.count("| докупка | LONGXIAUSDT | short |"), 1)
        self.assertIn("qty=578", trades)
        self.assertIn("размер=1170", trades)
        self.assertIn("цена=0.0119435", trades)
        added = [text for text in sent if text.startswith("Linear докупка")]
        self.assertEqual(len(added), 1)
        self.assertIn("LONGXIAUSDT short", added[0])
        self.assertIn("добавлено 578", added[0])
        self.assertIn("размер 1170", added[0])
        self.assertIn("вход 0.0119435", added[0])
        self.assertIn("Almaty", added[0])
        self.assertEqual(self._creates(), [])

    def test_unknown_close_does_not_log_stop(self):
        self.positions = [
            _row("ZESTUSDT", side="Buy", size="55", entry="0.1075", mark="0.1100", pnl="0.14", liq="0", sl="0.1091")
        ]
        self.desk.supervise_once(now=1_797_937_460)
        self.positions = []
        for i in range(5):
            self.desk.supervise_once(now=1_797_937_470 + i)
        self.assertEqual(self._stop_fills(), [])
        self.assertEqual(self._creates(), [])

    def test_no_close_flag_blocks_liq_close_and_clears_stop(self):
        from jarvis_markets.crypto.linear.hold_flags import set_no_close

        set_no_close("HOMEUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="1.02", pnl="-0.4", liq="1.05", sl="1.08")
        ]
        self.desk.supervise_once(now=100)
        self.assertEqual(self._creates(), [])
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertTrue(stops)
        self.assertEqual(stops[-1].get("stopLoss"), "0")
        self.assertEqual(stops[-1].get("symbol"), "HOMEUSDT")
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("| флаг | HOMEUSDT |", trades)
        self.assertIn("не закрывать включён", trades)

    def test_no_close_flag_stays_at_desk_breakeven(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        set_no_close("HOMEUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.98", pnl="0.4", liq="3", sl="1.08")
        ]
        self.desk.supervise_once(now=100)
        self.assertTrue(no_close_enabled("HOMEUSDT", self.cfg.runtime_dir))
        self.assertEqual(self._creates(), [])
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertNotIn("не закрывать снят", trades)
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertTrue(stops)
        self.assertEqual(stops[-1].get("stopLoss"), "0")

    def test_no_close_flag_clears_at_four_percent_profit(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        sent: list[str] = []
        set_no_close("HOMEUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        # Шорт в плюсе 1% — флаг «не закрывать» держится.
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.99", pnl="0.2", liq="3", sl="0")
        ]
        self.desk.supervise_once(now=100)
        self.assertTrue(no_close_enabled("HOMEUSDT", self.cfg.runtime_dir))
        self.assertEqual(self._creates(), [])
        # Плюс 5% — флаг снимается автоматически (прибыль +4%).
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="0.95", pnl="1.0", liq="3", sl="0")
        ]
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=110)
        self.assertFalse(no_close_enabled("HOMEUSDT", self.cfg.runtime_dir))
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("не закрывать снят, прибыль +4%", trades)
        self.assertIn("источник=стол", trades)
        cleared = [text for text in sent if "прибыли +4%" in text]
        self.assertEqual(len(cleared), 1)
        self.assertIn("HOMEUSDT", cleared[0])
        self.assertIn("обычные правила", cleared[0])

    def test_no_close_flag_stays_while_short_in_loss(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        set_no_close("LONGXIAUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        self.positions = [
            _row("LONGXIAUSDT", side="Sell", size="1749", entry="0.01198538", mark="0.01218", pnl="-0.34", liq="0.02", sl="0")
        ]
        self.desk.supervise_once(now=100)
        self.assertTrue(no_close_enabled("LONGXIAUSDT", self.cfg.runtime_dir))
        self.assertEqual(self._creates(), [])
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertNotIn("не закрывать снят", trades)

    def test_no_close_flag_clears_when_position_closes(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        sent: list[str] = []
        set_no_close("LONGXIAUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        self.positions = [
            _row("LONGXIAUSDT", side="Sell", size="567", entry="0.01233", mark="0.01240", pnl="-0.04", liq="0.02", sl="0")
        ]
        self.desk.supervise_once(now=100)
        self.assertTrue(no_close_enabled("LONGXIAUSDT", self.cfg.runtime_dir))
        self.positions = []
        with patch("skills.utils.telegram_configured", return_value=True), patch(
            "skills.utils.send_telegram_notification",
            side_effect=lambda text, **_k: sent.append(text) or True,
        ):
            self.desk.supervise_once(now=110)
        self.assertFalse(no_close_enabled("LONGXIAUSDT", self.cfg.runtime_dir))
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("не закрывать снят, позиция закрыта", trades)
        cleared = [text for text in sent if "позиция закрыта" in text]
        self.assertEqual(len(cleared), 1)
        self.assertIn("LONGXIAUSDT", cleared[0])

    def test_new_position_does_not_inherit_no_close_flag(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        set_no_close("LONGXIAUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        self.positions = [
            _row("LONGXIAUSDT", side="Sell", size="567", entry="0.01233", mark="0.01240", pnl="-0.04", liq="0.02", sl="0")
        ]
        self.desk.supervise_once(now=100)
        self.positions = [
            _row("LONGXIAUSDT", side="Buy", size="551", entry="0.01273", mark="0.01270", pnl="-0.02", liq="0.006", sl="0")
        ]
        self.desk.supervise_once(now=110)
        self.assertFalse(no_close_enabled("LONGXIAUSDT", self.cfg.runtime_dir))
        trades = (self.cfg.runtime_dir / "trades.log").read_text(encoding="utf-8")
        self.assertIn("не закрывать снят, позиция закрыта", trades)
        stops = [body for _m, path, body in self.signed_calls if path == "/v5/position/trading-stop"]
        self.assertTrue(stops)
        self.assertNotEqual(stops[-1].get("stopLoss"), "0")

    def test_no_close_flag_off_allows_close(self):
        from jarvis_markets.crypto.linear.hold_flags import set_no_close

        set_no_close("HOMEUSDT", True, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        set_no_close("HOMEUSDT", False, source="test", runtime_dir=self.cfg.runtime_dir, notify=False)
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="1.02", pnl="-0.4", liq="1.05", sl="0")
        ]
        self.desk.supervise_once(now=100)
        closes = [body for body in self._creates() if body.get("reduceOnly")]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["side"], "Buy")

    def test_desk_disabled_does_not_start(self):
        with patch(
            "jarvis_markets.crypto.linear.settings_store.current",
            return_value=type("S", (), {"desk_enabled": False, "paper": True})(),
        ):
            ensure_started()
            self.assertFalse(is_running())
        # Живой файл не трогаем: тест не должен включать контур.
        self.assertIsInstance(linear_current().desk_enabled, bool)


if __name__ == "__main__":
    unittest.main()
