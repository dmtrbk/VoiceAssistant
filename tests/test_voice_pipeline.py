import array
import unittest
import unittest.mock

from session_policy import endpoint_silence_ready, speech_barge_in_allowed
from skills.ai_chat import AIChatSkill
from skills.groq_client import chat_kwargs
from stt import trim_pcm_silence, vosk_command_confident
import voice_timing


def _tone(seconds: float, amp: int = 4000, rate: int = 16000) -> bytes:
    n = int(seconds * rate)
    samples = array.array("h", [amp if i % 2 == 0 else -amp for i in range(n)])
    return samples.tobytes()


def _silence(seconds: float, rate: int = 16000) -> bytes:
    return b"\x00\x00" * int(seconds * rate)


class TestVoicePipeline(unittest.TestCase):
    def test_skip_whisper_for_known_command(self):
        self.assertTrue(vosk_command_confident("пауза"))
        self.assertTrue(vosk_command_confident("какая погода"))
        self.assertFalse(vosk_command_confident("расскажи почему небо голубое и что там с облаками"))

    def test_trim_keeps_speech_and_cuts_edges(self):
        pcm = _silence(0.4) + _tone(0.4) + _silence(0.4)
        trimmed = trim_pcm_silence(pcm)
        self.assertLess(len(trimmed), len(pcm))
        self.assertGreater(len(trimmed), len(_tone(0.3)))

    def test_early_endpoint_and_barge_in(self):
        self.assertTrue(
            endpoint_silence_ready(partial="какая погода", silent_for=0.45, speech_for=0.5)
        )
        self.assertFalse(
            endpoint_silence_ready(partial="какая погода", silent_for=0.2, speech_for=0.5)
        )
        self.assertTrue(speech_barge_in_allowed(1200, "джарвис подожди", min_rms=800))
        self.assertFalse(speech_barge_in_allowed(200, "джарвис подожди", min_rms=800))

    def test_reasoning_effort_low_for_voice_model(self):
        kwargs = chat_kwargs([{"role": "user", "content": "привет"}], "openai/gpt-oss-20b", 0.2, 40)
        self.assertEqual(kwargs["reasoning_effort"], "low")

    def test_stream_flushes_before_long_sentence_ends(self):
        skill = AIChatSkill.__new__(AIChatSkill)
        skill._clean_tts_text = lambda text: text
        tokens = iter(["Сейчас на улице около нуля и ветер слабый, ", "дальше фраза ещё без точки"])
        spoken = list(skill._iter_voice_sentences(tokens, max_sentences=3, max_chars=320))
        self.assertGreaterEqual(len(spoken), 1)
        self.assertLess(len(spoken[0]), 80)

    def test_barge_in_does_not_mute_the_new_phrase(self):
        import assistant as asst

        asst.last_speak_end_time = 123.0
        asst.is_speaking = True
        with (
            unittest.mock.patch.object(asst, "stop_playback"),
            unittest.mock.patch.object(asst, "start_piper"),
            unittest.mock.patch.object(asst, "bump_speak_epoch"),
            unittest.mock.patch.object(asst, "put_status"),
        ):
            asst.stop_speaking(to_idle=False, mute_tail=False)
        self.assertEqual(asst.last_speak_end_time, 0.0)
        self.assertFalse(asst.is_speaking)

    def test_timing_line_has_total(self):
        voice_timing.reset()
        voice_timing.mark("endpoint")
        voice_timing.mark("stt")
        voice_timing.mark("llm")
        with self.assertLogs("voice_timing", level="INFO") as caught:
            voice_timing.mark("tts")
        self.assertTrue(any("[Тайминг]" in line and "total=" in line for line in caught.output))


if __name__ == "__main__":
    unittest.main()
