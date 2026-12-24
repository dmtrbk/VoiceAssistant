# Правила открытого лонга. Шорт здесь не проверяется.

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.close_policy import (
    BE_EXTRA_USD,
    MIN_TRAIL_PCT,
    TYPICAL_TAKER_FEE,
    ExitParams,
    ManageState,
    be_arm_threshold_usd,
    breakeven_price,
    decide_exit,
    trail_stop_price,
)
from jarvis_markets.crypto.linear.config import LinearConfig
from jarvis_markets.crypto.linear.desk_linear import LinearDesk
from jarvis_markets.crypto.linear.long_policy import (
    LONG_ADD_MAX_COUNT,
    add_qty_for_long,
    decide_long,
    fourth_threshold_price,
    long_add_trigger_usd,
    long_floor_stop,
)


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


class TestLongPolicy(unittest.TestCase):
    def test_trigger_follows_size_and_fees(self):
        params = ExitParams(loss_stop_pct=4.0, taker_fee=TYPICAL_TAKER_FEE)
        trigger = long_add_trigger_usd(size=100, entry=1.0, params=params, add_notional_usd=5.0)
        stop_usd = 100 * 1.0 * 4.0 / 100.0
        self.assertGreater(trigger, 0)
        self.assertLess(trigger, stop_usd)
        bigger = long_add_trigger_usd(size=200, entry=1.0, params=params, add_notional_usd=5.0)
        self.assertGreater(bigger, trigger)

    def test_add_qty_stays_within_cap(self):
        qty = add_qty_for_long(
            mark=1.0,
            min_qty=1,
            min_notional=5,
            qty_step=1,
            round_qty=lambda q: float(int(q)),
        )
        self.assertEqual(qty, 5.0)
        too_big = add_qty_for_long(
            mark=100.0,
            min_qty=1,
            min_notional=5,
            qty_step=1,
            round_qty=lambda q: float(int(q)),
        )
        self.assertIsNone(too_big)

    def test_long_adds_on_drop_not_on_rise(self):
        params = ExitParams(loss_stop_pct=2.0)
        trigger = long_add_trigger_usd(size=20, entry=1.0, params=params, add_notional_usd=5.0)
        state = ManageState(first_seen=0, best_mark=1.0)
        up = decide_long(
            entry=1.0,
            mark=1.01,
            pnl=0.2,
            liq=0.2,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=20,
            add_trigger_usd=trigger,
        )
        self.assertNotEqual(up.action, "add")
        down = decide_long(
            entry=1.0,
            mark=0.90,
            pnl=-(trigger + 0.05),
            liq=0.2,
            stop_loss=0,
            state=state,
            params=params,
            now=2,
            size=20,
            add_trigger_usd=trigger,
        )
        self.assertEqual(down.action, "add")
        self.assertEqual(down.reason, "long_add")

    def test_empty_liq_price_does_not_close_x25_on_leverage_estimate(self):
        params = ExitParams(liq_buffer_pct=8.0)
        # Оценка 1/25 даёт около 4% до ликвидации, меньше буфера 8%.
        estimated = 1.0 * (1.0 - 1.0 / 25.0)
        fresh = decide_long(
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
        self.assertNotEqual(fresh.reason, "liq_buffer")
        against = decide_long(
            entry=0.7738,
            mark=0.7737,
            pnl=-0.0018,
            liq=0.7738 * (1.0 - 1.0 / 25.0),
            stop_loss=0,
            state=ManageState(first_seen=0, best_mark=0.7738),
            params=params,
            now=1,
            size=18,
            exchange_liq=0.0,
        )
        self.assertNotEqual(against.reason, "liq_buffer")

    def test_exchange_liq_price_inside_buffer_still_closes_long(self):
        decision = decide_long(
            entry=1.0,
            mark=1.0,
            pnl=0.0,
            liq=0.95,
            stop_loss=0,
            state=ManageState(first_seen=0, best_mark=1.0),
            params=ExitParams(liq_buffer_pct=8.0),
            now=1,
            size=20,
            exchange_liq=0.95,
        )
        self.assertEqual(decision.action, "close_all")
        self.assertEqual(decision.reason, "liq_buffer")

    def test_three_long_adds_then_stop_on_fourth(self):
        params = ExitParams(loss_stop_pct=2.0)
        trigger = 0.30
        state = ManageState(first_seen=0, best_mark=1.0)
        hits = []
        for i in range(4):
            decision = decide_long(
                entry=1.0,
                mark=0.97,
                pnl=-0.40,
                liq=0.2,
                stop_loss=0,
                state=state,
                params=params,
                now=float(i),
                size=20,
                add_trigger_usd=trigger,
            )
            hits.append((decision.action, decision.reason))
            if decision.action == "add":
                state.add_count += 1
            decide_long(
                entry=1.0,
                mark=0.995,
                pnl=-0.10,
                liq=0.2,
                stop_loss=0,
                state=state,
                params=params,
                now=float(i) + 0.5,
                size=20,
                add_trigger_usd=trigger,
            )
        self.assertEqual(hits[:3], [("add", "long_add")] * 3)
        self.assertEqual(hits[3], ("close_all", "add_stop"))
        self.assertEqual(state.add_count, LONG_ADD_MAX_COUNT)

    def test_stop_is_not_closer_than_fourth_threshold(self):
        params = ExitParams(loss_stop_pct=4.0)
        size = 20.0
        entry = 1.0
        trigger = long_add_trigger_usd(size=size, entry=entry, params=params, add_notional_usd=5.0)
        fourth = fourth_threshold_price(entry=entry, size=size, trigger_usd=trigger)
        floor = long_floor_stop(entry=entry, size=size, trigger_usd=trigger, liq=0.2, params=params)
        self.assertGreater(fourth, 0)
        self.assertLessEqual(floor, fourth + 1e-12)
        state = ManageState(first_seen=0, best_mark=entry)
        decision = decide_long(
            entry=entry,
            mark=0.995,
            pnl=-0.10,
            liq=0.2,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=size,
            add_trigger_usd=trigger,
        )
        self.assertEqual(decision.action, "tighten_stop")
        self.assertLessEqual(float(decision.stop_price or 0), fourth + 1e-12)
        closer = decide_long(
            entry=entry,
            mark=0.995,
            pnl=-0.10,
            liq=0.2,
            stop_loss=fourth + 0.01,
            state=ManageState(first_seen=0, best_mark=entry),
            params=params,
            now=2,
            size=size,
            add_trigger_usd=trigger,
        )
        self.assertEqual(closer.action, "tighten_stop")
        self.assertLessEqual(float(closer.stop_price or 0), fourth + 1e-12)

    def test_breakeven_waits_for_one_percent_move(self):
        params = ExitParams(taker_fee=TYPICAL_TAKER_FEE, be_extra_usd=BE_EXTRA_USD)
        state = ManageState(first_seen=0, best_mark=100.4)
        decide_long(
            entry=100.0,
            mark=100.4,
            pnl=0.40,
            liq=40,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=1,
            add_trigger_usd=1.0,
        )
        self.assertFalse(state.be_armed)

    def test_dump_without_bounce_counts_each_step(self):
        params = ExitParams(loss_stop_pct=2.0)
        trigger = 0.30
        state = ManageState(first_seen=0, best_mark=1.0)
        hits = []
        for i, loss in enumerate((-0.31, -0.62, -0.93, -1.24)):
            decision = decide_long(
                entry=1.0,
                mark=0.90,
                pnl=loss,
                liq=0.2,
                stop_loss=0,
                state=state,
                params=params,
                now=float(i),
                size=20,
                add_trigger_usd=trigger,
            )
            hits.append((decision.action, decision.reason))
            if decision.action == "add":
                state.add_count += 1
        self.assertEqual(hits[:3], [("add", "long_add")] * 3)
        self.assertEqual(hits[3], ("close_all", "add_stop"))

    def test_step_narrows_when_liq_is_inside_fourth_step(self):
        from jarvis_markets.crypto.linear.close_policy import loss_step_pct

        params = ExitParams(loss_stop_pct=4.0)
        wide = loss_step_pct(side="long", entry=100.0, liq=70.0, params=params)
        self.assertEqual(wide, 4.0)
        narrow = loss_step_pct(side="long", entry=100.0, liq=90.0, params=params)
        self.assertEqual(narrow, 2.0)
        tight = loss_step_pct(side="long", entry=100.0, liq=96.0, params=params)
        self.assertEqual(tight, 1.5)

    def test_breakeven_closes_whole_long(self):
        params = ExitParams(taker_fee=TYPICAL_TAKER_FEE, be_extra_usd=BE_EXTRA_USD)
        size = 10.0
        entry = 100.0
        mark = 103.0
        threshold = be_arm_threshold_usd(size=size, entry=entry, mark=mark, params=params)
        pnl = (mark - entry) * size
        self.assertGreaterEqual(pnl, threshold)
        state = ManageState(first_seen=0, best_mark=mark)
        armed = decide_long(
            entry=entry,
            mark=mark,
            pnl=pnl,
            liq=40,
            stop_loss=0,
            state=state,
            params=params,
            now=1,
            size=size,
            add_trigger_usd=1.0,
        )
        self.assertTrue(state.be_armed)
        self.assertNotEqual(armed.action, "close_partial")
        be = breakeven_price("long", entry, params)
        self.assertGreater(be, entry)
        back = decide_long(
            entry=entry,
            mark=be,
            pnl=0.0,
            liq=40,
            stop_loss=0,
            state=state,
            params=params,
            now=2,
            size=size,
            add_trigger_usd=1.0,
        )
        self.assertEqual(back.action, "close_all")
        self.assertEqual(back.reason, "breakeven")

    def test_trail_closes_whole_long_and_is_not_narrower_than_floor(self):
        params = ExitParams(trail_pct=0.5, loss_stop_pct=2.0)
        state = ManageState(first_seen=0, best_mark=104.0)
        wide = trail_stop_price("long", 104.0, params)
        self.assertAlmostEqual(wide, 104.0 * (1.0 - MIN_TRAIL_PCT / 100.0))
        hold = decide_long(
            entry=100.0,
            mark=104.0 * (1.0 - 1.82 / 100.0),
            pnl=2.3,
            liq=40,
            stop_loss=101.0,
            state=ManageState(first_seen=0, best_mark=104.0),
            params=params,
            now=1,
            size=1,
            add_trigger_usd=1.0,
        )
        self.assertEqual(MIN_TRAIL_PCT, 2.2)
        self.assertNotEqual(hold.reason, "trail")
        decision = decide_long(
            entry=100.0,
            mark=101.6,
            pnl=2.3,
            liq=40,
            stop_loss=101.0,
            state=state,
            params=params,
            now=1,
            size=1,
            add_trigger_usd=1.0,
        )
        self.assertTrue(state.be_armed)
        self.assertEqual(decision.action, "close_all")
        self.assertEqual(decision.reason, "trail")
        self.assertNotEqual(decision.action, "close_partial")

    def test_short_module_still_rejects_long(self):
        with self.assertRaises(ValueError):
            decide_exit(
                side="long",
                entry=100,
                mark=99,
                pnl=-1,
                liq=40,
                stop_loss=0,
                state=ManageState(first_seen=0, best_mark=100),
                params=ExitParams(),
                now=1,
            )


class TestLongDesk(unittest.TestCase):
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
            _row("HOMEUSDT", side="Buy", size="20", entry="1", mark="0.97", pnl="-0.60", liq="0.2", sl="0")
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
        if path == "/v5/account/fee-rate":
            return {"retCode": 0, "result": {"list": [{"takerFeeRate": "0.00055"}]}}
        return {"retCode": 0, "result": {}}

    def _creates(self):
        return [body for _m, path, body in self.signed_calls if path == "/v5/order/create"]

    def test_long_adds_buy_then_closes_on_fourth(self):
        for i in range(3):
            self.positions[0]["unrealisedPnl"] = "-0.60"
            self.positions[0]["markPrice"] = "0.97"
            self.desk.supervise_once(now=100 + i * 2)
            self.positions[0]["unrealisedPnl"] = "-0.10"
            self.positions[0]["markPrice"] = "0.995"
            self.desk.supervise_once(now=101 + i * 2)
        self.positions[0]["unrealisedPnl"] = "-1.20"
        self.positions[0]["markPrice"] = "0.97"
        self.positions[0]["size"] = "38"
        self.desk.supervise_once(now=200)
        created = self._creates()
        adds = [body for body in created if not body.get("reduceOnly")]
        closes = [body for body in created if body.get("reduceOnly")]
        self.assertEqual(len(adds), 3)
        for body in adds:
            self.assertEqual(body["side"], "Buy")
            self.assertFalse(body["reduceOnly"])
            self.assertLessEqual(float(body["qty"]) * 0.97, 7.0 + 1e-6)
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["side"], "Sell")
        self.assertTrue(closes[0]["reduceOnly"])
        self.assertEqual(closes[0]["qty"], "38")

    def test_skipped_long_add_still_counts_touch(self):
        self.positions[0]["markPrice"] = "0.50"
        self.positions[0]["unrealisedPnl"] = "-10"
        self.desk.instruments.get = lambda _symbol: type(  # type: ignore[method-assign]
            "Inst",
            (),
            {"min_qty": 1, "min_notional": 20, "qty_step": 1},
        )()
        self.desk.supervise_once(now=100)
        self.assertEqual(self._creates(), [])
        self.assertEqual(self.desk._manage[("HOMEUSDT", 0)].add_count, 1)

    def test_long_add_refused_without_open_long(self):
        self.positions = []
        with self.assertRaises(RuntimeError):
            self.desk.executor.add_to_open_long(symbol="HOMEUSDT", qty="5", position_idx=0)
        self.assertEqual(self._creates(), [])

    def test_short_add_is_not_sent_as_long(self):
        self.positions = [
            _row("HOMEUSDT", side="Sell", size="20", entry="1", mark="1.06", pnl="-1.2", liq="3", sl="0")
        ]
        self.desk.supervise_once(now=100)
        created = self._creates()
        self.assertTrue(created)
        self.assertEqual(created[0]["side"], "Sell")
        self.assertFalse(created[0]["reduceOnly"])

    def test_desk_x25_empty_liq_price_does_not_close_fresh_long(self):
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="20", entry="1", mark="1", pnl="0", liq="0", sl="0")
        ]
        self.positions[0]["leverage"] = "25"
        self.desk.supervise_once(now=100)
        closes = [body for body in self._creates() if body.get("reduceOnly")]
        self.assertEqual(closes, [])

    def test_desk_exchange_liq_inside_buffer_closes_long(self):
        self.positions = [
            _row("HOMEUSDT", side="Buy", size="20", entry="1", mark="1", pnl="0", liq="0.95", sl="0")
        ]
        self.positions[0]["leverage"] = "25"
        self.desk.supervise_once(now=100)
        closes = [body for body in self._creates() if body.get("reduceOnly")]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["side"], "Sell")
        self.assertTrue(closes[0]["reduceOnly"])
