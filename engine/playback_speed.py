# -*- coding: utf-8 -*-
"""Pitch-preserving local playback speed powered by audiotsm WSOLA."""
import math

import numpy as np
from audiotsm import wsola
from audiotsm.io.array import ArrayReader, ArrayWriter


MIN_SPEED = 0.5
MAX_SPEED = 3.0
DEFAULT_SPEED = 1.0


def normalize_speed(value):
    """Clamp a user speed multiplier to the supported 0.5-3.0 range."""
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return DEFAULT_SPEED
    if not math.isfinite(speed):
        return DEFAULT_SPEED
    return round(max(MIN_SPEED, min(MAX_SPEED, speed)), 2)


def _algorithm_params(length):
    if length < 2048:
        return 256, 64, 32, 1024
    if length < 8192:
        return 512, 128, 64, 2048
    return 1024, 256, 128, 4096


def change_speed(samples, speed, sample_rate=24000):
    """Return a mono float32 signal at ``speed`` without changing pitch.

    The caller should apply loudness normalization and playback effects after
    this transformation. Speed 1.0 returns the original samples unchanged.
    """
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    arr = np.ascontiguousarray(arr.reshape(-1), dtype=np.float32)
    factor = normalize_speed(speed)
    if not len(arr) or abs(factor - 1.0) < 0.005:
        return arr.copy()
    frame_length, synthesis_hop, tolerance, padding = _algorithm_params(
        len(arr))
    padded = np.concatenate([
        np.zeros(padding, dtype=np.float32),
        arr,
        np.zeros(padding, dtype=np.float32),
    ])
    writer = ArrayWriter(1)
    tsm = wsola(
        1, speed=factor, frame_length=frame_length,
        synthesis_hop=synthesis_hop, tolerance=tolerance)
    tsm.run(ArrayReader(padded.reshape(1, -1)), writer)
    out = np.asarray(writer.data[0], dtype=np.float32)
    target_length = max(1, int(round(len(arr) / factor)))
    start = int(round(padding / factor))
    result = out[start:start + target_length]
    if len(result) < target_length:
        result = np.pad(
            result, (0, target_length - len(result)),
            mode='constant').astype(np.float32)
    else:
        result = result[:target_length].astype(np.float32, copy=False)
    return np.ascontiguousarray(result, dtype=np.float32)
