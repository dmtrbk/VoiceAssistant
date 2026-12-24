"""Команда сопровождения любой монеты и отказ без открытого лонга."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.xrp_follow import follow_binding, follow_enabled, parse_follow_command
from skills.base import RequestContext
from skills.linear_follow import LinearFollowSkill


class TestFollowFlagCommand(unittest.TestCase):
    def test_parse_any_coin(self):
        self.assertEqual(parse_follow_command("сопровождать XRP"), ("XRPUSDT", True))
        self.assertEqual(parse_follow_command("сопровождать SOL"), ("SOLUSDT", True))
        self.assertEqual(parse_follow_command("не сопровождать BTCUSDT"), ("BTCUSDT", False))
        self.assertIsNone(parse_follow_command("не закрывать SOL"))

    def test_enable_requires_open_long_and_stays_off_otherwise(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать SOL", speak=spoken.append, channel="telegram")
            self.assertTrue(skill.can_handle(ctx))
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": []}},
            ):
                skill.execute(ctx)
            self.assertFalse(follow_enabled("SOLUSDT", root))
            self.assertTrue(spoken)
            self.assertIn("лонга нет", spoken[0])
            self.assertIn("SOLUSDT", spoken[0])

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
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                side_effect=fake_signed,
            ):
                skill.execute(ctx)
            self.assertEqual(seen, [{"category": "linear", "symbol": "SOLUSDT"}])
            self.assertTrue(follow_enabled("SOLUSDT", root))
            self.assertEqual(follow_binding("SOLUSDT", root), {"side": "long", "position_idx": 0})
            self.assertFalse(follow_enabled("XRPUSDT", root))
            saved = json.loads((root / "follow_flags.json").read_text(encoding="utf-8"))
            self.assertEqual(
                saved["SOLUSDT"],
                {"follow": True, "side": "long", "position_idx": 0},
            )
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
