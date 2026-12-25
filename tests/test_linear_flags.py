"""Команды «флаги» и «снять все флаги»."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.base import RequestContext, VOICE_TRADE_BLOCK
from skills.linear_flags import LinearFlagsSkill, parse_flags_command


class TestLinearFlagsCommand(unittest.TestCase):
    def test_parse_list_and_clear(self):
        self.assertEqual(parse_flags_command("флаги"), "list")
        self.assertEqual(parse_flags_command("какие флаги"), "list")
        self.assertEqual(parse_flags_command("покажи флаги"), "list")
        self.assertEqual(parse_flags_command("снять все флаги"), "clear")
        self.assertEqual(parse_flags_command("сними все флаги"), "clear")
        self.assertIsNone(parse_flags_command("не закрывать SOL"))
        self.assertIsNone(parse_flags_command("сопровождать SOL"))
        self.assertIsNone(parse_flags_command("сними флаг не закрывать SOL"))

    def test_list_reports_active_flags_and_empty(self):
        from jarvis_markets.crypto.linear.hold_flags import set_no_close
        from jarvis_markets.crypto.linear.xrp_follow import set_follow

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = LinearFlagsSkill()
            spoken: list[str] = []
            empty = RequestContext(raw_text="флаги", speak=spoken.append, channel="telegram")
            self.assertTrue(skill.can_handle(empty))
            with _flag_runtime(root):
                skill.execute(empty)
            self.assertEqual(spoken, ["Флагов нет."])

            set_no_close("HOMEUSDT", True, source="test", runtime_dir=root, notify=False)
            set_follow(
                "BANKUSDT",
                True,
                source="test",
                runtime_dir=root,
                notify=False,
                side="long",
                position_idx=0,
            )
            spoken.clear()
            listed = RequestContext(raw_text="какие флаги", speak=spoken.append, channel="voice")
            with _flag_runtime(root), patch("skills.linear_flags._telegram"):
                skill.execute(listed)
            self.assertEqual(spoken, ["BANKUSDT: сопровождать. HOMEUSDT: не закрывать."])

    def test_clear_all_writes_flags_off_and_does_not_need_exchange(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close
        from jarvis_markets.crypto.linear.xrp_follow import follow_enabled, set_follow

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            set_no_close("HOMEUSDT", True, source="test", runtime_dir=root, notify=False)
            set_follow(
                "BANKUSDT",
                True,
                source="test",
                runtime_dir=root,
                notify=False,
                side="long",
                position_idx=0,
            )
            spoken: list[str] = []
            skill = LinearFlagsSkill()
            ctx = RequestContext(
                raw_text="снять все флаги",
                speak=spoken.append,
                channel="telegram",
            )
            self.assertTrue(skill.can_handle(ctx))
            with _flag_runtime(root), patch(
                "jarvis_markets.crypto.linear.bybit_rest.BybitRest.signed",
                side_effect=AssertionError("биржа не нужна"),
            ):
                skill.execute(ctx)
            self.assertEqual(spoken, ["Все флаги сняты."])
            self.assertFalse(no_close_enabled("HOMEUSDT", root))
            self.assertFalse(follow_enabled("BANKUSDT", root))
            trades = (root / "trades.log").read_text(encoding="utf-8")
            self.assertIn("не закрывать снят, сняты все флаги", trades)
            self.assertIn("сопровождение снят, сняты все флаги", trades)
            self.assertIn("источник=telegram", trades)

            spoken.clear()
            with _flag_runtime(root):
                skill.execute(ctx)
            self.assertEqual(spoken, ["Флагов нет."])

    def test_registered_before_single_flag_skills(self):
        from skills import ALL_SKILLS, linear_flags_skill, linear_follow_skill, linear_hold_skill

        skills = list(ALL_SKILLS)
        self.assertLess(skills.index(linear_flags_skill), skills.index(linear_hold_skill))
        self.assertLess(skills.index(linear_flags_skill), skills.index(linear_follow_skill))

    def test_voice_clear_blocked(self):
        from jarvis_markets.crypto.linear.hold_flags import no_close_enabled, set_no_close

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            set_no_close("HOMEUSDT", True, source="test", runtime_dir=root, notify=False)
            spoken: list[str] = []
            skill = LinearFlagsSkill()
            clear = RequestContext(raw_text="снять все флаги", speak=spoken.append, channel="voice")
            with _flag_runtime(root), patch("skills.linear_flags._telegram"):
                skill.execute(clear)
            self.assertEqual(spoken, [VOICE_TRADE_BLOCK])
            self.assertTrue(no_close_enabled("HOMEUSDT", root))


def _flag_runtime(root: Path):
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(
        patch(
            "jarvis_markets.crypto.linear.hold_flags.ensure_runtime_dir",
            return_value=root,
        )
    )
    stack.enter_context(
        patch(
            "jarvis_markets.crypto.linear.xrp_follow.ensure_runtime_dir",
            return_value=root,
        )
    )
    return stack
