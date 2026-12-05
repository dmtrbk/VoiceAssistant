# tests/test_crypto_desk_settings.py
# Пороги стола: диск, пределы, живое чтение политикой. Linear + спот-архив.

import os
import tempfile
import unittest

from jarvis_markets.crypto import desk_policy as policy
from jarvis_markets.crypto import desk_policy_legacy as policy_legacy
from jarvis_markets.crypto.linear import settings_store as linear_store
from jarvis_markets.crypto.settings import store as settings_store
from jarvis_markets.crypto.settings.schema import DEFAULTS, from_payload, merge_settings


class TestDeskSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "settings.json")
        self._old = settings_store._PATH
        settings_store._PATH = self.path
        settings_store.reset_cache()
        self.addCleanup(self._restore)

    def _restore(self):
        settings_store._PATH = self._old
        settings_store.reset_cache()

    def test_defaults_without_file(self):
        data = settings_store.current()
        self.assertEqual(data.pocket_pct, DEFAULTS.pocket_pct)
        self.assertEqual(data.sleeve_max_pct, DEFAULTS.sleeve_max_pct)
        self.assertFalse(data.probe_on)
        self.assertFalse(data.probe_paper)
        self.assertFalse(data.ai_radar_on)
        self.assertFalse(policy.probe_places_buys())
        self.assertFalse(data.sleeve_on)
        self.assertFalse(data.second_on)
        self.assertEqual(data.second_ticker, "AVA")
        self.assertEqual(data.pocket_from_probe_max, 3)
        self.assertEqual(policy.btc_dip_quote(1000.0), 250.0)
        self.assertEqual(policy.probe_quote(), 40.0)

    def test_update_links_pocket_and_sleeve(self):
        data = settings_store.update(pocket_pct=30)
        self.assertEqual(data.pocket_pct, 30.0)
        self.assertEqual(data.sleeve_max_pct, 50.0)
        self.assertTrue(os.path.isfile(self.path))
        settings_store.reset_cache()
        loaded = settings_store.current()
        self.assertEqual(loaded.pocket_pct, 30.0)
        self.assertEqual(policy.btc_dip_quote(1000.0), 300.0)
        self.assertEqual(policy_legacy.cash_floor_pct(btc_chg_7=1.0, btc_chg_day=0.5), 30.0)

    def test_clamp_and_reset(self):
        settings_store.update(probe_usd=500, pocket_bounce_pct=0.01)
        data = settings_store.current()
        self.assertEqual(data.probe_usd, 100.0)
        self.assertEqual(data.pocket_bounce_pct, 0.3)
        settings_store.reset()
        self.assertEqual(settings_store.current().probe_usd, DEFAULTS.probe_usd)

    def test_live_pocket_day_and_probe_off(self):
        settings_store.update(pocket_day_pct=-5, probe_on=False)
        self.assertTrue(policy.btc_dip_should_buy(day_chg=-5.0, qty=0))
        self.assertFalse(policy.btc_dip_should_buy(day_chg=-3.0, qty=0))
        self.assertFalse(settings_store.current().probe_on)
        self.assertFalse(policy.probe_places_buys())

    def test_sleeve_off_blocks_score(self):
        settings_store.update(sleeve_on=False)
        self.assertFalse(settings_store.current().sleeve_on)
        self.assertEqual(policy_legacy.alt_slot_pct(), 0.0)
        alloc, why = policy_legacy.score_alloc(
            [{"ticker": "ENA", "bb_z": -2.8, "chg": -5.0, "turnover": 1e7}]
        )
        self.assertEqual(alloc, {})
        self.assertIn("выключен", why.lower())

    def test_payload_roundtrip(self):
        raw = {
            "pocket": {"pct": 20, "day_pct": -4},
            "sleeve": {"max_names": 2, "entry_z": -3, "on": False},
            "probe": {"usd": 40, "on": True, "paper": True},
        }
        data = from_payload(raw)
        self.assertEqual(data.pocket_pct, 20.0)
        self.assertEqual(data.sleeve_max_pct, 50.0)
        self.assertEqual(data.sleeve_max_names, 2)
        self.assertEqual(data.sleeve_entry_z, -3.0)
        self.assertFalse(data.sleeve_on)
        self.assertEqual(data.probe_usd, 40.0)
        self.assertTrue(data.probe_paper)
        self.assertEqual(data.probe_candle_min_pct, 0.6)
        self.assertEqual(data.probe_candle_max_pct, 2.0)
        tuned = from_payload({"probe": {"candle_min_pct": 0.8, "candle_max_pct": 1.8}})
        self.assertEqual(tuned.probe_candle_min_pct, 0.8)
        self.assertEqual(tuned.probe_candle_max_pct, 1.8)
        self.assertFalse(data.second_on)
        self.assertEqual(from_payload({"sui": {"ticker": "DOGE", "on": True}}).second_ticker, "AVA")
        self.assertTrue(from_payload({"sui": {"ticker": "SUI", "on": True}}).second_on)

    def test_probe_buys_always_off(self):
        from jarvis_markets.crypto.settings import store as settings_status

        settings_store.update(probe_on=True, probe_paper=False)
        self.assertFalse(policy.probe_places_buys())
        self.assertEqual(policy.probe_reserve_quote(open_legs=0), 0.0)
        settings_store.update(probe_paper=True)
        self.assertTrue(policy.probe_is_paper())
        self.assertFalse(policy.probe_places_buys())
        line = settings_status.status_line()
        self.assertIn("Спот архив", line)

    def test_probe_paper_journal(self):
        from jarvis_markets.crypto import journal as crypto_journal

        path = os.path.join(self.tmp.name, "paper.json")
        crypto_journal.record_probe_paper(
            kind="buy",
            ticker="SKY",
            algo="candle",
            shelf=0.05,
            price=0.051,
            quote=40.0,
            reason="взял бы",
            extra={"obi": 0.62, "stair": 1.0},
            now=1_700_000_000.0,
            path=path,
        )
        open_legs = crypto_journal.probe_paper_open_legs(path)
        self.assertEqual(len(open_legs), 1)
        self.assertEqual(open_legs[0]["ticker"], "SKY")
        self.assertTrue(
            crypto_journal.probe_paper_recent(
                "SKY", "buy", now=1_700_000_100.0, path=path
            )
        )
        crypto_journal.record_probe_paper(
            kind="exit",
            ticker="SKY",
            algo="candle",
            shelf=0.05,
            price=0.049,
            reason="полка",
            now=1_700_000_200.0,
            path=path,
        )
        self.assertEqual(crypto_journal.probe_paper_open_legs(path), [])

    def test_merge_sleeve_updates_pocket(self):
        data = merge_settings(DEFAULTS, sleeve_max_pct=80)
        self.assertEqual(data.sleeve_max_pct, 80.0)
        self.assertEqual(data.pocket_pct, 20.0)


class TestLinearSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "linear.json")
        self._old = linear_store._PATH
        linear_store._PATH = self.path
        linear_store.reset_cache()
        self.addCleanup(self._restore)

    def _restore(self):
        linear_store._PATH = self._old
        linear_store.reset_cache()

    def test_defaults_and_update(self):
        data = linear_store.current()
        self.assertTrue(data.paper)
        self.assertTrue(data.desk_enabled)
        self.assertEqual(data.symbols, "ZECUSDT,HYPEUSDT")
        self.assertEqual(data.sizing_mode, "fixed")
        self.assertEqual(data.leg_usd, 40.0)
        self.assertEqual(data.start_equity_usd, 120.0)
        self.assertLess(data.kill_equity_floor_usd, data.start_equity_usd)
        tuned = linear_store.update(leg_usd=55, sizing_mode="risk_clamp", paper=False)
        self.assertEqual(tuned.leg_usd, 55.0)
        self.assertEqual(tuned.sizing_mode, "risk_clamp")
        self.assertFalse(tuned.paper)
        linear_store.reset_cache()
        loaded = linear_store.current()
        self.assertEqual(loaded.leg_usd, 55.0)
        self.assertIn("LIVE", linear_store.status_line())

    def test_to_linear_config(self):
        linear_store.update(symbols="ZECUSDT", shadow_on=False, kill_daily_loss_usd=10)
        cfg = linear_store.to_linear_config()
        self.assertEqual(cfg.symbols, ("ZECUSDT",))
        self.assertFalse(cfg.shadow_enabled)
        self.assertEqual(cfg.kill_daily_loss_usd, 10.0)

    def test_clamp(self):
        data = linear_store.update(leg_usd=999, postonly_policy="nope")
        self.assertEqual(data.leg_usd, 100.0)
        self.assertEqual(data.postonly_policy, "reprice_1tick")
