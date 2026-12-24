"""Команда сопровождения XRP и отказ без открытого лонга."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.xrp_follow import follow_enabled, parse_follow_command
from skills.base import RequestContext
from skills.linear_follow import LinearFollowSkill


class TestFollowFlagCommand(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_follow_command("сопровождать XRP"), ("XRPUSDT", True))
        self.assertEqual(parse_follow_command("не сопровождать XRPUSDT"), ("XRPUSDT", False))
        self.assertIsNone(parse_follow_command("не закрывать XRP"))

    def test_enable_requires_open_long_and_stays_off_otherwise(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать XRP", speak=spoken.append, channel="telegram")
            self.assertTrue(skill.can_handle(ctx))
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": []}},
            ):
                skill.execute(ctx)
            self.assertFalse(follow_enabled("XRPUSDT", root))
            self.assertTrue(spoken)
            self.assertIn("лонга нет", spoken[0])

    def test_enable_binds_open_long(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearFollowSkill()
            ctx = RequestContext(raw_text="сопровождать XRP", speak=spoken.append, channel="telegram")
            live = {
                "symbol": "XRPUSDT",
                "side": "Buy",
                "size": "18",
                "positionIdx": 0,
            }
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                return_value={"retCode": 0, "result": {"list": [live]}},
            ):
                skill.execute(ctx)
            self.assertTrue(follow_enabled("XRPUSDT", root))
            self.assertIn("включено", spoken[0])
            off = RequestContext(raw_text="не сопровождать XRP", speak=spoken.append, channel="telegram")
            with patch(
                "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
                return_value=root,
            ):
                skill.execute(off)
            self.assertFalse(follow_enabled("XRPUSDT", root))
