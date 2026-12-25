"""Команда флага «не закрывать» и сохранение состояния."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_markets.crypto.linear.hold_flags import (
    bind_no_close,
    flag_binding,
    no_close_enabled,
    parse_hold_command,
    set_no_close,
)
from skills.linear_hold import LinearHoldSkill
from skills.base import RequestContext, VOICE_TRADE_BLOCK


class TestHoldFlagCommand(unittest.TestCase):
    def test_parse_on_and_off(self):
        self.assertEqual(parse_hold_command("не закрывать LONGXIA"), ("LONGXIAUSDT", True))
        self.assertEqual(parse_hold_command("не закрывай лонгсию"), ("LONGXIAUSDT", True))
        self.assertEqual(parse_hold_command("можно закрывать LONGXIAUSDT"), ("LONGXIAUSDT", False))
        self.assertEqual(parse_hold_command("сними флаг не закрывать LONGXIA"), ("LONGXIAUSDT", False))
        self.assertIsNone(parse_hold_command("какой стоп у LONGXIA"))

    def test_flag_survives_reload_and_skill_replies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearHoldSkill()
            ctx = RequestContext(
                raw_text="не закрывать LONGXIA",
                speak=spoken.append,
                channel="telegram",
            )
            self.assertTrue(skill.can_handle(ctx))
            with _flag_runtime(root):
                skill.execute(ctx)
            self.assertTrue(no_close_enabled("LONGXIAUSDT", root))
            self.assertTrue(spoken)
            self.assertIn("включён", spoken[0])
            self.assertIn("LONGXIAUSDT", spoken[0])
            saved = (root / "hold_flags.json").read_text(encoding="utf-8")
            self.assertIn("no_close", saved)
            set_no_close("LONGXIAUSDT", False, source="test", runtime_dir=root, notify=False)
            self.assertFalse(no_close_enabled("LONGXIAUSDT", root))

    def test_clear_writes_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            set_no_close("LONGXIAUSDT", True, source="test", runtime_dir=root, notify=False)
            text = set_no_close(
                "LONGXIAUSDT",
                False,
                source="стол",
                runtime_dir=root,
                notify=False,
                why="позиция закрыта",
            )
            self.assertFalse(no_close_enabled("LONGXIAUSDT", root))
            self.assertIn("позиция закрыта", text)
            trades = (root / "trades.log").read_text(encoding="utf-8")
            self.assertIn("не закрывать снят, позиция закрыта", trades)
            self.assertIn("источник=стол", trades)

    def test_flag_binds_to_position_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            set_no_close("LONGXIAUSDT", True, source="test", runtime_dir=root, notify=False)
            self.assertIsNone(flag_binding("LONGXIAUSDT", root))
            bind_no_close("LONGXIAUSDT", side="short", position_idx=0, runtime_dir=root)
            self.assertEqual(flag_binding("LONGXIAUSDT", root), {"side": "short", "position_idx": 0})
            text = set_no_close(
                "LONGXIAUSDT",
                False,
                source="стол",
                runtime_dir=root,
                notify=False,
                why="позиция закрыта",
            )
            self.assertIn("позиция закрыта", text)
            self.assertIsNone(flag_binding("LONGXIAUSDT", root))

    def test_voice_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            skill = LinearHoldSkill()
            ctx = RequestContext(raw_text="не закрывать LONGXIA", speak=spoken.append, channel="voice")
            with _flag_runtime(root):
                skill.execute(ctx)
            self.assertEqual(spoken, [VOICE_TRADE_BLOCK])
            self.assertFalse(no_close_enabled("LONGXIAUSDT", root))

    def test_hold_clears_follow_on_same_coin(self):
        try:
            from jarvis_markets.crypto.linear.xrp_follow import follow_enabled, set_follow
        except ImportError:
            self.skipTest("jarvis-markets ещё без модуля сопровождения")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spoken: list[str] = []
            set_follow(
                "SOLUSDT",
                True,
                source="test",
                runtime_dir=root,
                notify=False,
                side="long",
                position_idx=0,
            )
            skill = LinearHoldSkill()
            ctx = RequestContext(
                raw_text="не закрывать SOL",
                speak=spoken.append,
                channel="telegram",
            )
            with _flag_runtime(root):
                skill.execute(ctx)
            self.assertTrue(no_close_enabled("SOLUSDT", root))
            self.assertFalse(follow_enabled("SOLUSDT", root))
            self.assertIn("Сопровождение снято", spoken[0])


def _flag_runtime(root: Path):
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(
        patch(
            "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
            return_value=root,
        )
    )
    try:
        import jarvis_markets.crypto.linear.xrp_follow  # noqa: F401
    except ImportError:
        return stack
    stack.enter_context(
        patch(
            "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
            return_value=root,
        )
    )
    return stack
