# -*- coding: utf-8 -*-
"""Audio output device selection and playback stream."""
import numpy as np
import re
import unicodedata


DEFAULT_OUTPUT_DEVICE = 'SteelSeries Sonar - Media'


def _device_key(value):
    value = unicodedata.normalize('NFKC', str(value or '')).strip().casefold()
    value = re.sub(r'\s+', ' ', value)
    return value.rstrip(')]} ')


def _device_matches(wanted, actual):
    wanted = _device_key(wanted)
    actual = _device_key(actual)
    if not wanted or not actual:
        return False
    if wanted == actual or wanted in actual or actual in wanted:
        return True
    # MME 驱动名称常被 Windows 截断，允许足够长的前缀匹配。
    return (len(actual) >= 20
            and (wanted.startswith(actual) or actual.startswith(wanted)))


def list_output_devices():
    """Return unique playback device names for the launcher selector."""
    import sounddevice as sd
    names = []
    for device in sd.query_devices():
        if device['max_output_channels'] <= 0:
            continue
        name = str(device['name'] or '').strip()
        if name and name not in names:
            names.append(name)
    return names


def resolve_output_device(name):
    """按名称选择输出设备；找不到时返回 (None, None) 交给系统默认设备。"""
    wanted = str(name or '').strip()
    if not wanted:
        return None, None
    import sounddevice as sd
    matches = []
    for index, device in enumerate(sd.query_devices()):
        if device['max_output_channels'] <= 0:
            continue
        if _device_matches(wanted, device['name'] or ''):
            matches.append((index, device))
    if not matches:
        return None, None
    host_priority = {
        'MME': 0,
        'Windows DirectSound': 1,
        'Windows WASAPI': 2,
        'Windows WDM-KS': 3,
    }
    matches.sort(key=lambda row: host_priority.get(
        sd.query_hostapis(row[1]['hostapi'])['name'], 99))
    return matches[0]


def play_test_chime(device_name='', frequency=880.0, count=3,
                    duration=0.28, gap=0.18, volume=0.22):
    """Play short local test tones and return the actual output route."""
    import sounddevice as sd
    device_index, device = resolve_output_device(device_name)
    if device is None:
        default_output = sd.default.device[1]
        if default_output is not None and int(default_output) >= 0:
            device_index = int(default_output)
            device = sd.query_devices(device_index)
    sample_rate = int(round(float(
        (device or {}).get('default_samplerate') or 48000)))
    count = max(1, min(5, int(count)))
    duration = max(0.08, min(0.8, float(duration)))
    gap = max(0.05, min(0.8, float(gap)))
    tone_t = np.arange(
        int(sample_rate * duration), dtype=np.float32) / sample_rate
    tone = np.float32(max(0.02, min(0.5, float(volume)))) * np.sin(
        2 * np.pi * float(frequency) * tone_t).astype(np.float32)
    silence = np.zeros(
        int(sample_rate * gap), dtype=np.float32)
    pieces = []
    for index in range(count):
        if index:
            pieces.append(silence)
        pieces.append(tone)
    samples = np.concatenate(pieces)
    with sd.OutputStream(
            device=device_index, samplerate=sample_rate, channels=1,
            dtype='float32', blocksize=1024) as stream:
        stream.write(samples.reshape(-1, 1))
    host_name = ''
    if device is not None:
        host_name = sd.query_hostapis(device['hostapi'])['name']
    return {
        'device_index': device_index,
        'device_name': str((device or {}).get('name') or ''),
        'host_name': str(host_name or ''),
        'sample_rate': sample_rate,
        'count': count,
    }


class Player:
    """极简播放器：一次写入一段音频，支持中途取消。"""

    def __init__(self, sr, device_name=DEFAULT_OUTPUT_DEVICE):
        import sounddevice as sd
        self.sr = sr
        self.device_index, device = resolve_output_device(device_name)
        if self.device_index is not None:
            host_name = sd.query_hostapis(device['hostapi'])['name']
            print('[播放] 输出设备 %s [%s]' % (device['name'], host_name),
                  flush=True)
        elif device_name:
            print('[播放] 未找到输出设备「%s」，回退系统默认设备'
                  % device_name, flush=True)
        else:
            print('[播放] 输出设备 系统默认', flush=True)
        try:
            self.stream = sd.OutputStream(
                device=self.device_index,
                samplerate=sr, channels=1, dtype='float32',
                blocksize=512, latency='low')
            self.stream.start()
        except Exception:
            self.stream = sd.OutputStream(
                device=self.device_index,
                samplerate=sr, channels=1, dtype='float32', blocksize=1024)
            self.stream.start()
        try:
            latency_ms = float(self.stream.latency) * 1000.0
            self.latency_seconds = float(self.stream.latency)
            print('[播放] 输出缓冲 %.0f ms' % latency_ms, flush=True)
        except Exception:
            self.latency_seconds = 0.08
            pass

    def play(self, wav, cancel=None):
        step = max(256, self.sr // 20)
        for index in range(0, len(wav), step):
            if cancel is not None and cancel.is_set():
                return False
            self.stream.write(
                wav[index:index + step].reshape(-1, 1).astype(np.float32))
        return True

    def close(self):
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
