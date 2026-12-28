# -*- coding: utf-8 -*-
import sys
from pathlib import Path
import unittest

import numpy as np


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))

import playback_speed


def sine(seconds=1.0, frequency=220.0, sample_rate=24000):
    t = np.arange(
        max(1, int(sample_rate * seconds)), dtype=np.float32) / sample_rate
    return (0.22 * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


def dominant_frequency(samples, sample_rate=24000):
    samples = np.asarray(samples, dtype=np.float32)
    if len(samples) < 64:
        return 0.0
    window = np.hanning(len(samples))
    spectrum = np.abs(np.fft.rfft(samples * window))
    index = int(np.argmax(spectrum[1:])) + 1
    return float(np.fft.rfftfreq(len(samples), 1.0 / sample_rate)[index])


class PlaybackSpeedTests(unittest.TestCase):
    def test_normalize_range_and_invalid_values(self):
        self.assertEqual(playback_speed.normalize_speed(0.2), 0.5)
        self.assertEqual(playback_speed.normalize_speed(3.8), 3.0)
        self.assertEqual(playback_speed.normalize_speed('1.256'), 1.26)
        self.assertEqual(playback_speed.normalize_speed('bad'), 1.0)
        self.assertEqual(playback_speed.normalize_speed(float('nan')), 1.0)

    def test_speed_one_returns_original_signal(self):
        signal = sine(0.2)
        result = playback_speed.change_speed(signal, 1.0)
        np.testing.assert_array_equal(result, signal)
        self.assertEqual(result.dtype, np.float32)

    def test_supported_speeds_preserve_duration_and_pitch(self):
        signal = sine(1.0)
        sample_rate = 24000
        for speed in (0.5, 1.25, 2.0, 3.0):
            result = playback_speed.change_speed(signal, speed)
            expected = int(round(len(signal) / speed))
            self.assertEqual(len(result), expected, msg=str(speed))
            self.assertEqual(result.dtype, np.float32)
            self.assertTrue(np.all(np.isfinite(result)))
            self.assertGreater(float(np.sqrt(np.mean(result ** 2))), 0.08)
            frequency = dominant_frequency(result, sample_rate)
            self.assertAlmostEqual(
                frequency, 220.0, delta=4.0, msg=str(speed))

    def test_short_line_is_handled_at_extreme_speeds(self):
        signal = sine(0.12)
        for speed in (0.5, 3.0):
            result = playback_speed.change_speed(signal, speed)
            self.assertEqual(len(result), int(round(len(signal) / speed)))
            self.assertGreater(float(np.sqrt(np.mean(result ** 2))), 0.03)


if __name__ == '__main__':
    unittest.main()
