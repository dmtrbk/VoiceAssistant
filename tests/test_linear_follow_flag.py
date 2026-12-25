"""Команда сопровождения любой монеты и отказ без открытого лонга."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.xrp_follow import follow_binding, follow_enabled, parse_follow_command
from skills.base import RequestContext, VOICE_TRADE_BLOCK
from skills.linear_follow import LinearFollowSkill


class TestFollowFlagCommand(unittest.TestCase):
    def test_voice_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="voice")
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ):
                skill.execute(ctx)
            self.assertEqual(spoken, [VOICE_TRADE_BLOCK])
            self.assertFalse(follow_enabled("SOLUSDT", root))

    def test_parse_any_coin(self):
        self.assertEqual(parse_follow_command("сопровождать XRP"), ("XRPUSDT", True))
        self.assertEqual(parse_follow_command("сопровождать SOL"), ("SOLUSDT", True))
        self.assertEqual(parse_follow_command("не сопровождать BTCUSDT"), ("BTCUSDT", False))
        self.assertIsNone(parse_follow_command("не закрывать SOL"))

    def test_enable_without_long_arms_bare_follow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")
            self.assertTrue(skill.can_handle(ctx))

            def fake_public(path, params=None):
                if "tickers" in path:
                    return {"retCode": 0, "result": {"list": [{"markPrice": "2", "lastPrice": "2"}]}}
                if "instruments-info" in path:
                    return {"retCode": 0, "result": {"list": [{"lotSizeFilter": {"minOrderQty": "1", "minNotionalValue": "5"}}]}}
                return {"retCode": 0, "result": {"list": []}}

            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": []}},
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.public_get",
                side_effect=fake_public,
            ):
                skill.execute(ctx)
            self.assertTrue(follow_enabled("SOLUSDT", root))
            saved = json.loads((root / "follow_flags.json").read_text(encoding="utf-8"))
            self.assertTrue(saved["SOLUSDT"]["bare"])
            self.assertEqual(saved["SOLUSDT"]["slot_usd"], 10.0)
            self.assertEqual(saved["SOLUSDT"]["leverage"], 5)
            self.assertIn("без лонга", spoken[0])

    def test_enable_without_long_and_no_price_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")

            def boom_public(path, params=None):
                raise RuntimeError("net down")

            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": []}},
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.public_get",
                side_effect=boom_public,
            ):
                skill.execute(ctx)
            self.assertFalse(follow_enabled("SOLUSDT", root))
            self.assertIn("цену не прочитал", spoken[0])

    def test_short_is_refused_and_flag_file_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")
            live = {
                "symbol": "SOLUSDT",
                "side": "Sell",
                "size": "2",
                "positionIdx": 0,
            }
            flag_path = root / "follow_flags.json"
            flag_path.write_text('{"XRPUSDT": {"follow": false}}\n', encoding="utf-8")
            before = flag_path.read_text(encoding="utf-8")
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": [live]}},
            ):
                skill.execute(ctx)
            self.assertEqual(flag_path.read_text(encoding="utf-8"), before)
            self.assertFalse(follow_enabled("SOLUSDT", root))
            self.assertEqual(
                spoken,
                ["SOLUSDT: сопровождение только для лонга. На шорт флаг не ставлю."],
            )

    def test_enable_binds_open_long_of_requested_coin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")
            live = {
                "symbol": "SOLUSDT",
                "side": "Buy",
                "size": "2",
                "positionIdx": 0,
            }
            seen: list[dict] = []

            def fake_signed(method, path, params=None):
                seen.append(dict(params or {}))
                return {"retCode": 0, "result": {"list": [live]}}

            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                side_effect=fake_signed,
            ):
                skill.execute(ctx)
            self.assertEqual(seen, [{"category": "linear", "symbol": "SOLUSDT"}])
            self.assertTrue(follow_enabled("SOLUSDT", root))
            self.assertEqual(
                follow_binding("SOLUSDT", root),
                {"side": "long", "position_idx": 0, "open_time": 0},
            )
            self.assertFalse(follow_enabled("XRPUSDT", root))
            saved = json.loads((root / "follow_flags.json").read_text(encoding="utf-8"))
            self.assertTrue(saved["SOLUSDT"]["follow"])
            self.assertEqual(saved["SOLUSDT"]["side"], "long")
            self.assertEqual(saved["SOLUSDT"]["position_idx"], 0)
            self.assertIn("включено", spoken[0])
            self.assertIn("SOLUSDT", spoken[0])
            off = RequestContext(raw_text="не сопровождать SOL", speak=spoken.append, channel="telegram")
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ):
                skill.execute(off)
            self.assertFalse(follow_enabled("SOLUSDT", root))
            self.assertIsNone(follow_binding("SOLUSDT", root))

    def test_follow_clears_hold_on_same_coin(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            set_no_close("SOLUSDT", True, source="test", runtime_dir=root, notify=False)
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")
            live = {
                "symbol": "SOLUSDT",
                "side": "Buy",
                "size": "2",
                "positionIdx": 0,
            }
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": [live]}},
            ):
                skill.execute(ctx)
            self.assertTrue(follow_enabled("SOLUSDT", root))
            self.assertFalse(no_close_enabled("SOLUSDT", root))
            self.assertIn("Флаг «не закрывать» снят", spoken[0])

    def test_short_refusal_does_not_clear_hold(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            set_no_close("SOLUSDT", True, source="test", runtime_dir=root, notify=False)
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")
            live = {
                "symbol": "SOLUSDT",
                "side": "Sell",
                "size": "2",
                "positionIdx": 0,
            }
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": [live]}},
            ):
                skill.execute(ctx)
            self.assertFalse(follow_enabled("SOLUSDT", root))
            self.assertTrue(no_close_enabled("SOLUSDT", root))
            self.assertIn("только для лонга", spoken[0])
