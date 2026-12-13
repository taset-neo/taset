from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from taset_neo.audio_preview import write_excerpt


class AudioPreview(unittest.TestCase):
    def test_only_selected_interval_and_channel(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            samples = bytes(range(200))
            with wave.open(str(folder / "system.wav"), "wb") as track:
                track.setparams((1, 1, 1000, 0, "NONE", ""))
                track.writeframes(samples)
            from unittest.mock import Mock
            store = Mock()
            store.evidence.return_value = {"channel": "system", "start_ms": 35, "end_ms": 72}
            output = folder / "excerpt.wav"
            with patch("taset_neo.audio_preview.original_folder", return_value=folder):
                self.assertEqual(write_excerpt(store, "fixture.1.1", output), (37, "system"))
            with wave.open(str(output), "rb") as clip:
                self.assertEqual(clip.readframes(1000), samples[35:72])
