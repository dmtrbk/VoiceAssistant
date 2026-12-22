# tests/test_linear_infra.py
# TZ5: fill_through_pct, TTL=2 бара, изоляция Core/Shadow, инкрементальный HTF.

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jarvis_markets.crypto.linear.config import LinearConfig
from jarvis_markets.crypto.linear.journals import LinearJournals
from jarvis_markets.crypto.linear.paper_engine import PaperEngine
from jarvis_markets.crypto.linear.portfolio import PortfolioGuard
from jarvis_markets.crypto.linear.strategy_core import Signal
import pandas as pd


def _sig(symbol: str, bar_ts: int, *, side: str = "short", limit: float = 100.0) -> Signal:
    return Signal(
        symbol=symbol,
        side=side,
        bar_ts=bar_ts,
        limit_px=limit,
        sl=limit * 1.02 if side == "short" else limit * 0.98,
        tp=limit * 0.95 if side == "short" else limit * 1.05,
        risk_px=abs(limit * 0.02),
        atr15=1.0,
        er_4h=0.3,
        confirm_close=limit,
    )


class TestLinearInfra(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = LinearConfig(
            paper=True,
            start_equity_usd=120.0,
            kill_equity_floor_usd=100.0,
            entry_ttl_bars_15m=2,
            fill_through_pct=0.0002,
            runtime_dir=Path(self.tmp.name),
        )
        self.cfg.runtime_dir.mkdir(parents=True, exist_ok=True)

    def _engine(self, *, shadow: bool = False) -> PaperEngine:
        port = PortfolioGuard(self.cfg)
        journals = LinearJournals(self.cfg, prefix="paper")
        return PaperEngine(self.cfg, port, journals, shadow=shadow)

    def test_config_fill_through_attr_name(self):
        """Ловит опечатку fills_through_pct до старта сервиса."""
        self.assertTrue(hasattr(self.cfg, "fill_through_pct"))
        self.assertFalse(hasattr(self.cfg, "fills_through_pct"))
        # paper_engine обязан читать то же имя
        import jarvis_markets.crypto.linear.paper_engine as pe

        src = Path(pe.__file__).read_text(encoding="utf-8")
        self.assertNotIn("fills_through_pct", src)
        self.assertIn("fill_through_pct", src)
        eng = self._engine()
        # getattr как в рантайме — не должен кидать AttributeError
        self.assertEqual(float(eng.cfg.fill_through_pct), 0.0002)  # fill_through_pct

    def test_ttl_cancels_after_exactly_2_bars_before_slot_free(self):
        eng = self._engine()
        t0 = 1_700_000_000_000
        period = 15 * 60_000
        sig = _sig("HYPEUSDT", t0)
        eng.on_signal(sig, bbo_bid=99.0, bbo_ask=99.5, last=99.2)
        self.assertIn("HYPEUSDT", eng.book.pending)
        self.assertFalse(eng.portfolio.can_add_entry("HYPEUSDT")[0])

        # +1 бар — ещё держим
        cancelled = eng.expire_pendings_at_bar(t0 + period)
        self.assertEqual(cancelled, [])
        self.assertIn("HYPEUSDT", eng.book.pending)

        # +2 бара — TTL, слот свободен
        cancelled = eng.expire_pendings_at_bar(t0 + 2 * period)
        self.assertEqual(cancelled, ["HYPEUSDT"])
        self.assertNotIn("HYPEUSDT", eng.book.pending)
        ok, why = eng.portfolio.can_add_entry("HYPEUSDT")
        self.assertTrue(ok, why)

    def test_core_shadow_portfolio_isolation(self):
        core = self._engine(shadow=False)
        shadow = self._engine(shadow=True)
        t0 = 1_700_000_000_000
        core.on_signal(_sig("ZECUSDT", t0), bbo_bid=700, bbo_ask=701, last=700.5)
        # shadow свой portfolio — ZEC не блокирует Core... wait, separate engines
        self.assertIn("ZECUSDT", core.book.pending)
        ok, _ = shadow.portfolio.can_add_entry("ZECUSDT")
        self.assertTrue(ok)
        shadow.on_signal(_sig("AAVEUSDT", t0, limit=90), bbo_bid=89, bbo_ask=90, last=89.5)
        self.assertIn("AAVEUSDT", shadow.book.pending)
        self.assertNotIn("AAVEUSDT", core.book.pending)
        # kill/equity независимы
        shadow.portfolio.update_equity(50.0)  # below floor → shadow kill
        self.assertTrue(shadow.portfolio.state.kill)
        self.assertFalse(core.portfolio.state.kill)

    def test_paper_book_atomic_core_shadow_roundtrip(self):
        from jarvis_markets.crypto.linear import paper_book_store as store

        core = self._engine(shadow=False)
        shadow = self._engine(shadow=True)
        t0 = 1_700_000_000_000
        core.on_signal(_sig("ZECUSDT", t0, side="short", limit=100.0), bbo_bid=99, bbo_ask=100, last=99.5)
        shadow.on_signal(
            _sig("AAVEUSDT", t0, side="short", limit=200.0), bbo_bid=199, bbo_ask=201, last=200
        )
        # fill shadow via bar (high пробивает limit, но не SL=204)
        shadow.on_bar_close_15m(
            "AAVEUSDT",
            {"ts": t0, "open": 200, "high": 201, "low": 199.5, "close": 200.5, "volume": 1},
        )
        self.assertIn("AAVEUSDT", shadow.book.positions)

        cp = Path(self.tmp.name) / "paper_book_core.json"
        sp = Path(self.tmp.name) / "paper_book_shadow.json"
        store.save_engine(core, cp)
        store.save_engine(shadow, sp)
        self.assertTrue(cp.is_file())
        self.assertTrue(sp.is_file())
        self.assertFalse(cp.with_suffix(".json.tmp").exists())

        core2 = self._engine(shadow=False)
        shadow2 = self._engine(shadow=True)
        self.assertTrue(store.load_into_engine(core2, store.try_load(cp)))
        self.assertTrue(store.load_into_engine(shadow2, store.try_load(sp)))
        self.assertIn("ZECUSDT", core2.book.pending)
        self.assertIn("AAVEUSDT", shadow2.book.positions)
        self.assertAlmostEqual(shadow2.book.positions["AAVEUSDT"].entry, 200.0)
        self.assertEqual(core2.portfolio.open_plus_pending(), 1)
        self.assertEqual(shadow2.portfolio.open_plus_pending(), 1)

    def test_funding_applies_to_all_open_symbols_same_slot(self):
        """TZ7: итерация tape.funding по 4 тикерам не должна глотать funding остальных."""
        from jarvis_markets.crypto.linear.paper_engine import PaperPos
        from jarvis_markets.crypto.linear.strategy_core import Signal

        eng = self._engine()
        slot = "2026-100-8"
        for sym, entry, qty in (("ZECUSDT", 100.0, 0.4), ("HYPEUSDT", 50.0, 0.8)):
            sig = Signal(
                symbol=sym,
                side="short",
                bar_ts=1,
                limit_px=entry,
                sl=entry * 1.02,
                tp=entry * 0.95,
                risk_px=entry * 0.02,
                atr15=1.0,
                er_4h=0.3,
                confirm_close=entry,
            )
            eng.book.positions[sym] = PaperPos(
                signal=sig,
                side="short",
                qty=qty,
                entry=entry,
                sl=sig.sl,
                tp=sig.tp,
                leg_usd=40.0,
                open_ts=1,
            )

        # как desk._funding_tick: BTC → ZEC → HYPE → AAVE
        rates = {
            "BTCUSDT": 0.0001,
            "ZECUSDT": 0.0002,
            "HYPEUSDT": 0.0003,
            "AAVEUSDT": 0.0004,
        }
        for sym, rate in rates.items():
            eng.on_funding(sym, rate, slot)

        zec = eng.book.positions["ZECUSDT"]
        hype = eng.book.positions["HYPEUSDT"]
        # short: cash = notion * rate
        self.assertAlmostEqual(zec.funding, 100.0 * 0.4 * 0.0002, places=10)
        self.assertAlmostEqual(hype.funding, 50.0 * 0.8 * 0.0003, places=10)
        self.assertEqual(eng.book.last_funding_by_symbol["ZECUSDT"], slot)
        self.assertEqual(eng.book.last_funding_by_symbol["HYPEUSDT"], slot)
        # повтор того же slot — no-op
        eng.on_funding("ZECUSDT", 0.01, slot)
        self.assertAlmostEqual(zec.funding, 100.0 * 0.4 * 0.0002, places=10)

    def test_signed_get_sends_sorted_query_params(self):
        """TZ7: signed GET передаёт params в алфавитном порядке (= подпись)."""
        from jarvis_markets.crypto.linear.bybit_rest import BybitRest

        rest = BybitRest(testnet=False, api_key="k", api_secret="s")
        captured: dict = {}

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"retCode": 0, "result": {}}

        def fake_get(url, params=None, headers=None, timeout=30):
            captured["params"] = params
            captured["url"] = url
            return _Resp()

        rest.session.get = fake_get  # type: ignore[method-assign]
        # порядок вставки: category, symbol, orderId — не алфавит (o < s)
        rest.signed(
            "GET",
            "/v5/order/realtime",
            {"category": "linear", "symbol": "ZECUSDT", "orderId": "abc"},
        )
        params = captured["params"]
        self.assertIsInstance(params, list)
        keys = [k for k, _ in params]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(keys, ["category", "orderId", "symbol"])

    def test_live_reconcile_ttl_uses_closed_bar_not_open(self):
        """TZ7B: TTL в reconcile по closed_bar_ts (не текущему open) — 2 бара, не 1."""
        from jarvis_markets.crypto.linear.execution import LinearExecutor, LiveOrderState, closed_15m_bar_ts, _15M
        from jarvis_markets.crypto.linear.strategy_core import Signal

        t0 = (1_700_000_000_000 // _15M) * _15M
        # «сейчас» = внутри бара t0+2×15m (второй бар жизни ещё открыт)
        now_ms = t0 + 2 * _15M + 60_000
        closed = closed_15m_bar_ts(now_ms)
        self.assertEqual(closed, t0 + _15M)  # последний закрытый = бар №1
        # expire_bar = created + 2×15m → ещё рано
        expire = t0 + 2 * _15M
        self.assertLess(closed, expire)
        # старый баг: now_open = t0+2×15m >= expire → ложная отмена
        now_open = (now_ms // _15M) * _15M
        self.assertGreaterEqual(now_open, expire)

        # smoke: expire_pendings с closed не трогает pending до 2-го закрытого
        from jarvis_markets.crypto.linear.bybit_rest import BybitRest
        from jarvis_markets.crypto.linear.account import AccountGuard
        from jarvis_markets.crypto.linear.instruments import InstrumentCache
        from jarvis_markets.crypto.linear.portfolio import PortfolioGuard

        rest = BybitRest(testnet=True, api_key="k", api_secret="s")
        cfg = self.cfg
        cfg.paper = False
        port = PortfolioGuard(cfg)
        ex = LinearExecutor(rest, cfg, InstrumentCache(rest.public_get), AccountGuard(rest, cfg), portfolio=port)
        sig = _sig("ZECUSDT", t0)
        st = LiveOrderState(
            symbol="ZECUSDT",
            side="Sell",
            signal=sig,
            entry_order_id="x",
            created_bar_ts=t0,
            expire_bar_ts=expire,
            status="pending",
        )
        ex.orders["ZECUSDT"] = st
        port.set_pending("ZECUSDT", {"limit": 100})
        # не ходим в сеть: подменим on_ttl_expire
        called = {"n": 0}
        ex.on_ttl_expire = lambda sym: called.__setitem__("n", called["n"] + 1)  # type: ignore
        ex.expire_pendings_at_bar(closed)
        self.assertEqual(called["n"], 0)
        ex.expire_pendings_at_bar(expire)
        self.assertEqual(called["n"], 1)

    def test_live_executor_has_no_entry(self):
        """Стол вход не ставит: метода place_entry_postonly больше нет."""
        from jarvis_markets.crypto.linear.execution import LinearExecutor

        self.assertFalse(hasattr(LinearExecutor, "place_entry_postonly"))

    def test_funding_interval_4h_ena_vs_8h_zec(self):
        """TZ9: ENA funding каждые 4ч, ZEC — только 0/8/16."""
        from jarvis_markets.crypto.linear.instruments import InstrumentCache, funding_due

        def fake_get(path, params=None):
            return {
                "result": {
                    "list": [
                        {
                            "symbol": "ENAUSDT",
                            "status": "Trading",
                            "fundingInterval": "240",
                            "priceFilter": {"tickSize": "0.0001"},
                            "lotSizeFilter": {"qtyStep": "1", "minOrderQty": "1", "minNotionalValue": "5"},
                        },
                        {
                            "symbol": "ZECUSDT",
                            "status": "Trading",
                            "fundingInterval": "480",
                            "priceFilter": {"tickSize": "0.01"},
                            "lotSizeFilter": {"qtyStep": "0.01", "minOrderQty": "0.01", "minNotionalValue": "5"},
                        },
                    ]
                }
            }

        cache = InstrumentCache(fake_get)
        cache.refresh(["ENAUSDT", "ZECUSDT"])
        ena = cache.funding_interval_min("ENAUSDT")
        zec = cache.funding_interval_min("ZECUSDT")
        self.assertEqual(ena, 240)
        self.assertEqual(zec, 480)
        for hour in (0, 4, 8, 12, 16, 20):
            self.assertTrue(funding_due(hour, ena), hour)
        for hour in (1, 2, 3, 5, 6, 7):
            self.assertFalse(funding_due(hour, ena), hour)
        self.assertTrue(funding_due(0, zec))
        self.assertTrue(funding_due(8, zec))
        self.assertTrue(funding_due(16, zec))
        self.assertFalse(funding_due(4, zec))
        self.assertFalse(funding_due(12, zec))
        self.assertFalse(funding_due(20, zec))

class TestLinearStartCloseOnly(unittest.TestCase):
    """Старт сопровождения не греет вход и без ключей не крутит цикл."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_start_without_keys_does_not_open(self):
        from jarvis_markets.crypto.linear.desk_linear import LinearDesk

        cfg = LinearConfig(
            paper=True,
            start_equity_usd=120.0,
            kill_equity_floor_usd=100.0,
            symbols=("ZECUSDT",),
            runtime_dir=Path(self.tmp.name),
        )
        cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
        desk = LinearDesk(cfg)
        desk.rest.api_key = ""
        desk.rest.api_secret = ""
        desk._loop = lambda: (_ for _ in ()).throw(AssertionError("loop must not start"))  # type: ignore
        desk.start()
        self.assertIsNone(desk.paper)


if __name__ == "__main__":
    unittest.main()
