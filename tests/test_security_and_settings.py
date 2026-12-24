import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from skill_settings import (
    OPTIONAL_IDS,
    _env_voice_trade_default,
    get_effective_groq_model,
    is_cursor_running,
    ordered_skill_ids,
)
from skills.groq_client import FAST_MODEL, STRONG_MODEL, groq_model_choices, model_chain
from skills.security import SecuritySkill, set_display_power
from skills.assistant_settings import AssistantSettingsSkill
from skills.base import RequestContext


class TestSecretsInLogs(unittest.TestCase):
    def test_telegram_token_is_redacted(self):
        """requests кладёт URL в текст исключения, а токен стоит прямо в пути."""
        from skills.utils import redact_secrets

        token = "123456789:AAFAKE-TokenDoNotUse_abcdef"
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": token}):
            message = redact_secrets(
                f"HTTPSConnectionPool(host='api.telegram.org', port=443): "
                f"Max retries exceeded with url: /bot{token}/sendMessage"
            )
        self.assertNotIn(token, message)
        self.assertIn("/bot***/sendMessage", message)


class TestSecurityAndSettings(unittest.TestCase):
    def test_security_arm_disarm(self):
        sec = SecuritySkill()

        # Arm
        self.assertTrue(sec._is_arm_command("включи охрану"))
        self.assertTrue(sec._is_arm_command("я ухожу"))
        self.assertTrue(sec._is_arm_command("активируй режим охраны"))
        self.assertTrue(sec._is_arm_command("джарвис я ухожу"))
        self.assertTrue(sec._is_arm_command("режим охраны"))

        # Substrings in casual conversation must not trigger arm
        self.assertFalse(sec._is_arm_command("когда я ухожу из дома"))
        self.assertFalse(sec._is_arm_command("что такое режим охраны"))
        self.assertFalse(sec._is_arm_command("я ухожу от этой темы"))

        # Disarm
        self.assertTrue(sec._is_disarm_command("я тут"))
        self.assertTrue(sec._is_disarm_command("я дома"))
        self.assertTrue(sec._is_disarm_command("выключи охрану"))
        self.assertTrue(sec._is_disarm_command("джарвис я тут"))

        # Substrings in casual conversation must not trigger disarm
        self.assertFalse(sec._is_disarm_command("я тут подумал о планах"))
        self.assertFalse(sec._is_disarm_command("я тут сижу работаю"))
        self.assertFalse(sec._is_disarm_command("я дома сделаю потом"))

    def test_display_power_sets_mutter_mode(self):
        with patch("skills.security.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="()\n", stderr="")
            self.assertTrue(set_display_power(False))
            off_dpms = run.call_args_list[0].args[0]
            self.assertIn("org.gnome.Mutter.DisplayConfig", off_dpms)
            self.assertIn("PowerSaveMode", off_dpms)
            self.assertIn("<int32 3>", off_dpms)
            off_saver = run.call_args_list[1].args[0]
            self.assertIn("org.gnome.ScreenSaver.SetActive", off_saver)
            self.assertIn("true", off_saver)

            self.assertTrue(set_display_power(True))
            on_dpms = run.call_args_list[2].args[0]
            self.assertIn("<int32 0>", on_dpms)
            on_saver = run.call_args_list[3].args[0]
            self.assertIn("org.gnome.ScreenSaver.SetActive", on_saver)
            self.assertIn("false", on_saver)

    def test_control_screens_powers_display(self):
        sec = SecuritySkill()
        with patch("skills.security.set_display_power", return_value=True) as power:
            sec.control_screens(False)
            power.assert_called_with(False)
            sec.control_screens(True)
            power.assert_called_with(True)
            self.assertIsNone(sec._blank_thread)

    def test_assistant_settings_skill(self):
        asst = AssistantSettingsSkill()

        self.assertTrue(asst.can_handle(RequestContext(raw_text="открой настройки")))
        self.assertTrue(asst.can_handle(RequestContext(raw_text="настройки джарвиса")))
        self.assertTrue(asst.can_handle(RequestContext(raw_text="параметры ассистента")))

        # System settings should not be hijacked
        self.assertFalse(asst.can_handle(RequestContext(raw_text="открой системные настройки")))
        self.assertFalse(asst.can_handle(RequestContext(raw_text="открой настройки сети")))
        self.assertFalse(asst.can_handle(RequestContext(raw_text="настройки экрана")))

    def test_voice_trade_env_default_off(self):
        with patch.dict(os.environ, {"TINKOFF_VOICE_TRADE": ""}, clear=False):
            self.assertFalse(_env_voice_trade_default())
        with patch.dict(os.environ, {"TINKOFF_VOICE_TRADE": "true"}, clear=False):
            self.assertTrue(_env_voice_trade_default())
        from skill_settings import _env_crypto_voice_trade_default
        with patch.dict(os.environ, {"CRYPTO_VOICE_TRADE": "", "BYBIT_VOICE_TRADE": ""}, clear=False):
            self.assertFalse(_env_crypto_voice_trade_default())

    def test_groq_model_chain_puts_strong_first(self):
        chain = model_chain(STRONG_MODEL)
        self.assertEqual(chain[0], STRONG_MODEL)
        self.assertIn(FAST_MODEL, chain)
        labels = [title for _mid, title in groq_model_choices()]
        self.assertTrue(any("Быстрая" in title for title in labels))
        self.assertTrue(any("Сильная" in title for title in labels))

    def test_effective_model_stays_fast_while_cursor_open(self):
        with (
            patch("skill_settings.get_groq_model", return_value=STRONG_MODEL),
            patch("skill_settings.is_cursor_running", return_value=True),
        ):
            self.assertEqual(get_effective_groq_model(), FAST_MODEL)
        with (
            patch("skill_settings.get_groq_model", return_value=STRONG_MODEL),
            patch("skill_settings.is_cursor_running", return_value=False),
        ):
            self.assertEqual(get_effective_groq_model(), STRONG_MODEL)
        self.assertIsInstance(is_cursor_running(), bool)

    def test_settings_groups_cover_all_optional_skills(self):
        ordered = ordered_skill_ids()
        self.assertEqual(set(ordered), OPTIONAL_IDS)
        self.assertEqual(len(ordered), len(set(ordered)))

    def test_persona_choices_present(self):
        from skill_settings import get_persona_preset, persona_preset_choices
        choices = persona_preset_choices()
        self.assertTrue(any("Классический" in title for _pid, title in choices))
        self.assertTrue(any("Саркастичный" in title for _pid, title in choices))
        self.assertTrue(any("Брутальный" in title for _pid, title in choices))
        self.assertTrue(any("кореш" in title.lower() for _pid, title in choices))
        self.assertIn(get_persona_preset(), {"jarvis", "sarcastic", "brutal", "buddy", "custom"})

    def test_widget_form_persists(self):
        import skill_settings as settings

        self.assertEqual(settings.normalize_widget_form("плашка"), "plate")
        self.assertEqual(settings.normalize_widget_form("orb"), "orb")
        self.assertEqual(settings.normalize_widget_form("что-то"), "orb")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "skills_enabled.json")
            with patch.object(settings, "CONFIG_PATH", path), patch.object(settings, "_loaded", False):
                settings.set_widget_form("plate")
                settings._loaded = False
                self.assertEqual(settings.get_widget_form(), "plate")
                settings.set_widget_form("сфера")
                settings._loaded = False
                self.assertEqual(settings.get_widget_form(), "orb")
                events = []
                while True:
                    try:
                        events.append(settings.settings_events.get_nowait())
                    except Exception:
                        break
                self.assertIn("widget", events)


if __name__ == "__main__":
    unittest.main()
