import threading
import time
import unittest
from unittest.mock import patch

import commands
import runtime_state
from commands import _dispatch_single, execute
from skills import wikipedia_skill
from skills.base import RequestContext


class TestRouter(unittest.TestCase):
    def test_disabled_skill_speaks_once(self):
        spoken = []

        def enabled(skill):
            return skill is not wikipedia_skill

        with patch("commands.is_skill_enabled", side_effect=enabled):
            slept = _dispatch_single("что такое атом", spoken.append, channel="cli")
        self.assertFalse(slept)
        self.assertEqual(spoken, ["Этот навык сейчас выключен."])

    def test_failed_skill_reports_instead_of_silence(self):
        alerts = []
        context = RequestContext(
            raw_text="что такое атом",
            speak=lambda _text: None,
            alert_speak=alerts.append,
        )

        class Boom:
            def execute(self, _context):
                raise RuntimeError("навык упал")

        commands._run_skill(Boom(), context)
        self.assertEqual(alerts, ["Не вышло."])


class TestRemoteStop(unittest.TestCase):
    def setUp(self):
        runtime_state.reset_interrupt_hooks()
        self.addCleanup(runtime_state.reset_interrupt_hooks)
        # Иначе тест реально глушит плеер хозяина через pkill.
        silence = patch("player_control.emergency_silence")
        self.silence = silence.start()
        self.addCleanup(silence.stop)

    def test_stop_does_not_wait_for_running_command(self):
        """«Стоп» обязан прерывать ответ, а не стоять за ним в очереди _EXEC_LOCK."""
        fired = []
        runtime_state.register_voice_interrupt(lambda kind: fired.append(kind))

        busy = threading.Event()
        release = threading.Event()

        def hold_lock():
            with commands._EXEC_LOCK:
                busy.set()
                release.wait(timeout=5.0)

        worker = threading.Thread(target=hold_lock, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5.0)
        self.assertTrue(busy.wait(timeout=5.0))

        stopper = threading.Thread(
            target=execute, args=("стоп", lambda _text: None), kwargs={"channel": "telegram"}, daemon=True
        )
        stopper.start()
        deadline = time.time() + 2.0
        while not fired and time.time() < deadline:
            time.sleep(0.01)
        release.set()
        stopper.join(timeout=5.0)

        self.assertEqual(fired, ["stop"])

    def test_chat_window_keeps_voice_session(self):
        """Окно чата — не динамики: «стоп» в переписке не усыпляет голос."""
        fired = []
        runtime_state.register_voice_interrupt(lambda kind: fired.append(kind))

        commands._hush_remote_speech("стоп", "chat")
        self.assertEqual(fired, [])
        self.assertIsNone(commands._channel_session_command("стоп", lambda _text: None, "chat"))

        commands._hush_remote_speech("стоп", "telegram")
        self.assertEqual(fired, ["stop"])


if __name__ == "__main__":
    unittest.main()
