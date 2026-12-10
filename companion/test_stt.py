import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

import stt

RATE = 16000


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * RATE), dtype=np.float32)


class CutPointsTest(unittest.TestCase):
    def test_short_audio_is_one_piece(self):
        audio = tone(30)
        self.assertEqual(stt.cut_points(audio, RATE), [0, len(audio)])

    def test_empty_audio_is_one_empty_piece(self):
        self.assertEqual(stt.cut_points(silence(0), RATE), [0, 0])

    def test_no_piece_exceeds_the_limit(self):
        audio = tone(9.5 * 60)
        cuts = stt.cut_points(audio, RATE)
        self.assertEqual(cuts[0], 0)
        self.assertEqual(cuts[-1], len(audio))
        for a, b in zip(cuts, cuts[1:]):
            self.assertGreater(b, a)
            self.assertLessEqual(b - a, stt.MAX_PIECE_S * RATE)

    def test_cut_lands_in_the_pause(self):
        # A pause at 50-51 s, inside the search window (45-60 s).
        audio = np.concatenate([tone(50), silence(1), tone(30)])
        cuts = stt.cut_points(audio, RATE)
        self.assertEqual(len(cuts), 3)
        self.assertTrue(50 * RATE <= cuts[1] <= 51 * RATE, cuts[1] / RATE)


class ReadWavTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, channels=1, width=2, frames=b"\x00\x00" * 160):
        path = self.dir / "note.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(RATE)
            w.writeframes(frames)
        return path

    def test_device_format_reads_as_float(self):
        samples = np.array([0, 16384, -32768], dtype="<i2")
        audio, rate = stt.read_wav(self.write(frames=samples.tobytes()))
        self.assertEqual(rate, RATE)
        np.testing.assert_allclose(audio, [0.0, 0.5, -1.0])

    def test_stereo_is_refused(self):
        with self.assertRaises(ValueError):
            stt.read_wav(self.write(channels=2))

    def test_8_bit_is_refused(self):
        with self.assertRaises(ValueError):
            stt.read_wav(self.write(width=1, frames=b"\x80" * 160))

    def test_missing_declared_samples_are_refused(self):
        path = self.write()
        path.write_bytes(path.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            stt.read_wav(path)

    def test_zero_declared_frames_are_refused(self):
        with self.assertRaises(ValueError):
            stt.read_wav(self.write(frames=b""))

    def test_empty_file_is_refused(self):
        path = self.dir / "empty.wav"
        path.write_bytes(b"")
        with self.assertRaises(Exception):
            stt.read_wav(path)


if __name__ == "__main__":
    unittest.main()
