# -*- coding: utf-8 -*-
"""角色级播放音效：不改云端音色，只在播放前叠加 DSP 效果。"""
import io
import json
import os
import re

import numpy as np

import audio_quality
import runtime_data
import runtime_paths

ROOT = str(runtime_paths.static_root())
CONFIG = str(runtime_paths.voice_dir() / 'voice_effects.json')
LINE_CONFIG = str(runtime_paths.voice_dir() / 'line_effects.json')
PORTRAIT_CONFIG = str(runtime_paths.voice_dir() / 'portrait_effects.json')
SCENE_CONFIG = str(runtime_paths.voice_dir() / 'scene_effects.json')
TARGET_RMS_DBFS = -16.0
PEAK_CEILING = 0.97
MAX_GAIN = 16.0
OUTPUT_PEAK_CEILING = 0.98
COMPRESS_THRESHOLD_DBFS = -24.0
COMPRESS_RATIO = 2.2
COMPRESS_MAX_REDUCTION_DB = 12.0
ACTIVE_FLOOR_DBFS = -50.0
MIN_TAIL_SILENCE_SECONDS = 0.08
TAIL_SILENCE_FLOOR = 0.001
SHORT_TEXT_MAX_INTERNAL_PAUSE_SECONDS = 0.22
SHORT_TEXT_KEEP_INTERNAL_PAUSE_SECONDS = 0.10
SIZE_TAG_RE = re.compile(r'\{\s*size\s*=\s*(\d+)\s*\}', re.IGNORECASE)


def load_profiles(path=None):
    if path is None:
        data = runtime_data.get('voice_effects')
        if isinstance(data, dict):
            return data
    path = path or CONFIG
    if not os.path.exists(path):
        return {}
    try:
        with io.open(path, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def load_line_profiles(path=None):
    if path is None:
        data = runtime_data.get('line_effects')
        if isinstance(data, dict):
            return data
    path = path or LINE_CONFIG
    if not os.path.exists(path):
        return {}
    try:
        with io.open(path, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def load_portrait_profiles(path=None):
    """加载按立绘 ID 配置的播放后期音效。"""
    if path is None:
        data = runtime_data.get('portrait_effects')
        if isinstance(data, dict):
            return _expand_portrait_profiles(data)
    path = path or PORTRAIT_CONFIG
    if not os.path.exists(path):
        return {}
    try:
        with io.open(path, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}

    return _expand_portrait_profiles(data)


def load_scene_profiles(path=None):
    """加载按剧本台词位置启用的播放后期音效区域。"""
    if path is None:
        data = runtime_data.get('scene_effects')
        if isinstance(data, dict):
            return data
    path = path or SCENE_CONFIG
    if not os.path.exists(path):
        return {}
    try:
        with io.open(path, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _expand_portrait_profiles(data):
    # 新格式允许一个音效档案被多个立绘复用：
    # profiles: {档案名: 配置}, portraits: {立绘ID: 档案名}
    named = data.get('profiles')
    portraits = data.get('portraits')
    if isinstance(named, dict) and isinstance(portraits, dict):
        result = {}
        for art_id, profile_name_value in portraits.items():
            if isinstance(profile_name_value, str):
                profile = named.get(profile_name_value)
            elif isinstance(profile_name_value, dict):
                profile = profile_name_value
            else:
                profile = None
            if isinstance(profile, dict):
                result[str(art_id)] = profile
        return result

    # 兼容旧格式：顶层直接以立绘 ID 为键。
    return {
        str(key): value for key, value in data.items()
        if not str(key).startswith('_') and isinstance(value, dict)
    }


def profile_for(profiles, oid):
    if not oid or not isinstance(profiles, dict):
        return None
    profile = profiles.get(oid)
    if isinstance(profile, dict):
        return profile
    # 支持 mask* 之类的立绘前缀规则，避免新增蒙面立绘时漏配。
    oid_text = str(oid)
    for key, value in profiles.items():
        key_text = str(key)
        if (key_text.endswith('*') and oid_text.startswith(key_text[:-1])
                and isinstance(value, dict)):
            return value
    return None


def profile_name(profile):
    if not profile:
        return ''
    return str(profile.get('name') or '自定义音效')


def scene_profile_name(scene_profiles, script, line_index):
    """Return the configured profile for a resolved script dialogue index."""
    if (not isinstance(scene_profiles, dict) or not script
            or line_index is None):
        return ''
    regions = scene_profiles.get('regions')
    if not isinstance(regions, dict):
        return ''
    rows = regions.get(str(script))
    if not isinstance(rows, list):
        return ''
    try:
        index = int(line_index)
    except (TypeError, ValueError):
        return ''
    if index < 0:
        return ''
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            start = int(row.get('start'))
            end = int(row.get('end'))
        except (TypeError, ValueError):
            continue
        if start <= index <= end:
            return str(row.get('profile') or '')
    return ''


def has_large_text_tag(text, min_size=48):
    """检测字幕字号标记；字号越大，播放时越需要强化。"""
    sizes = [int(value) for value in SIZE_TAG_RE.findall(str(text or ''))]
    return bool(sizes and max(sizes) >= int(min_size))


def has_small_text_tag(text, max_size=26):
    """检测刻意缩小字号的对白，通常表示压低声音或私下议论。"""
    sizes = [int(value) for value in SIZE_TAG_RE.findall(str(text or ''))]
    return bool(sizes and min(sizes) <= int(max_size))


def _merge_profiles(*profiles):
    selected = [p for p in profiles if isinstance(p, dict)]
    if not selected:
        return None
    if len(selected) == 1:
        return selected[0]
    effects = []
    names = []
    loudness_targets = []
    for profile in selected:
        names.append(profile_name(profile))
        effects.extend(profile.get('effects') or [])
        try:
            target = profile.get('loudness_target_dbfs')
            if target is not None:
                loudness_targets.append(float(target))
        except (TypeError, ValueError):
            pass
    merged = {
        'name': ' + '.join(name for name in names if name) or '自定义音效',
        'effects': effects,
    }
    # dBFS 越接近 0 越响；多个档案叠加时采用最响的目标值。
    if loudness_targets:
        merged['loudness_target_dbfs'] = max(loudness_targets)
    if any(bool(profile.get('normalize_after_effects'))
           for profile in selected):
        merged['normalize_after_effects'] = True
    return merged


def _non_echo_profile(profile):
    """Keep non-echo effects when another profile owns the echo layer."""
    if not isinstance(profile, dict):
        return None
    effects = [
        effect for effect in (profile.get('effects') or [])
        if str((effect or {}).get('type') or '').lower() != 'echo'
    ]
    if not effects:
        return None
    result = dict(profile)
    result['effects'] = effects
    return result


def resolve_playback_profile(role_profiles, line_profiles, oid,
                             inner_thought=False, art_id='',
                             portrait_profiles=None, large_text=False,
                             scene_profiles=None, script='', line_index=-1):
    """组合角色、立绘、场景和单句音效，并保持 echo 层优先级。"""
    role_profile = profile_for(role_profiles, oid)
    portrait_profile = profile_for(portrait_profiles or {}, art_id)
    inner_profile = None
    if inner_thought and isinstance(line_profiles, dict):
        value = line_profiles.get('inner_monologue')
        if isinstance(value, dict):
            inner_profile = value
    scene_name = scene_profile_name(scene_profiles, script, line_index)
    scene_profile = (
        (line_profiles or {}).get(scene_name)
        if scene_name and isinstance(line_profiles, dict) else None)
    if not isinstance(scene_profile, dict):
        scene_profile = None
    large_profile = None
    if large_text and isinstance(line_profiles, dict):
        value = line_profiles.get('large_text')
        if isinstance(value, dict):
            large_profile = value
    if large_profile is not None:
        # 大字号喊话的听感优先级最高：只保留大字号 echo，角色、立绘
        # 和内心独白中的非 echo 效果仍合并，避免丢失闷声等处理。
        extras = []
        role_extra = _non_echo_profile(role_profile)
        if role_extra:
            extras.append(role_extra)
        portrait_extra = _non_echo_profile(portrait_profile)
        if portrait_extra:
            extras.append(portrait_extra)
        inner_extra = _non_echo_profile(inner_profile)
        if inner_extra:
            extras.append(inner_extra)
        scene_extra = _non_echo_profile(scene_profile)
        if scene_extra:
            extras.append(scene_extra)
        return _merge_profiles(large_profile, *extras)
    echo_owner = inner_profile or scene_profile
    if echo_owner is None:
        return _merge_profiles(role_profile, portrait_profile)
    extras = []
    role_extra = _non_echo_profile(role_profile)
    if role_extra:
        extras.append(role_extra)
    portrait_extra = _non_echo_profile(portrait_profile)
    if portrait_extra:
        extras.append(portrait_extra)
    if echo_owner is not scene_profile:
        scene_extra = _non_echo_profile(scene_profile)
        if scene_extra:
            extras.append(scene_extra)
    return _merge_profiles(echo_owner, *extras) if extras else echo_owner


def _frame_rms(out, sr, frame_ms=20, hop_ms=10):
    frame = max(1, int(sr * frame_ms / 1000.0))
    hop = max(1, int(sr * hop_ms / 1000.0))
    if len(out) < frame:
        frame = len(out)
        hop = max(1, frame)
    vals = []
    for start in range(0, max(1, len(out) - frame + 1), hop):
        chunk = out[start:start + frame]
        if len(chunk):
            vals.append(float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64)))))
    return np.asarray(vals, dtype=np.float64)


def _active_rms(out, sr):
    """只统计有效说话帧，避免长停顿把整句响度压低。"""
    frames = _frame_rms(out, sr)
    if frames.size == 0:
        return float(np.sqrt(np.mean(np.square(out, dtype=np.float64))))
    floor = 10.0 ** (ACTIVE_FLOOR_DBFS / 20.0)
    active = frames[frames >= floor]
    if active.size == 0:
        active = frames
    return float(np.sqrt(np.mean(np.square(active))))


def compress_dynamics(wav, sr):
    """轻度压缩句内动态，让平淡语气和大喊之间差距不要过大。"""
    out = np.asarray(wav, dtype=np.float32)
    if out.size == 0:
        return out
    frames = _frame_rms(out, sr)
    if frames.size == 0:
        return out
    rms_db = 20.0 * np.log10(np.maximum(frames, 1e-8))
    over = np.maximum(0.0, rms_db - COMPRESS_THRESHOLD_DBFS)
    reduction_db = -over * (1.0 - 1.0 / COMPRESS_RATIO)
    reduction_db = np.maximum(reduction_db, -COMPRESS_MAX_REDUCTION_DB)
    gains = np.power(10.0, reduction_db / 20.0).astype(np.float32)
    if len(gains) == 1:
        gain_curve = np.full(out.shape, gains[0], dtype=np.float32)
    else:
        xp = np.linspace(0, len(out) - 1, len(gains))
        gain_curve = np.interp(np.arange(len(out)), xp, gains).astype(np.float32)
    smooth = max(1, int(sr * 0.012))
    if smooth > 1:
        kernel = np.ones(smooth, dtype=np.float32) / smooth
        gain_curve = np.convolve(gain_curve, kernel, mode='same').astype(np.float32)
    return (out * gain_curve).astype(np.float32)


def normalize_loudness(wav, sr, target_dbfs=TARGET_RMS_DBFS,
                       peak_ceiling=PEAK_CEILING, max_gain=MAX_GAIN):
    """压缩动态后按有效语音 RMS 统一响度，并限制峰值。"""
    out = compress_dynamics(wav, sr)
    if out.size == 0:
        return out
    rms = _active_rms(out, sr)
    peak = float(np.max(np.abs(out)))
    if rms < 1e-6 or peak < 1e-6:
        return out
    target = float(10.0 ** (target_dbfs / 20.0))
    # 迭代“提升 RMS -> 软限峰”，避免单个尖峰把整句音量拉低。
    for _ in range(3):
        rms = _active_rms(out, sr)
        peak = float(np.max(np.abs(out)))
        if rms < 1e-6 or peak < 1e-6:
            break
        gain = min(float(max_gain), target / rms)
        if gain <= 1.001:
            break
        out = (out * gain).astype(np.float32)
        peak = float(np.max(np.abs(out)))
        if peak > peak_ceiling:
            out = (np.tanh(out / peak_ceiling) * peak_ceiling).astype(np.float32)
    peak = float(np.max(np.abs(out)))
    if peak > peak_ceiling:
        out = (np.tanh(out / peak_ceiling) * peak_ceiling).astype(np.float32)
    return out


def ensure_tail_silence(wav, sr, min_seconds=MIN_TAIL_SILENCE_SECONDS):
    """保证结尾至少有一段静音，避免播放淡出吞掉最后音节。"""
    out = np.asarray(wav, dtype=np.float32)
    if out.size == 0:
        return out
    target = max(1, int(float(sr) * float(min_seconds)))
    amp = np.max(np.abs(out), axis=1) if out.ndim > 1 else np.abs(out)
    silent = amp < TAIL_SILENCE_FLOOR
    trailing = 0
    for value in silent[::-1]:
        if not value:
            break
        trailing += 1
    missing = target - trailing
    if missing <= 0:
        return out
    shape = (missing,) + out.shape[1:]
    return np.concatenate((out, np.zeros(shape, dtype=np.float32)), axis=0)


def limit_short_text_internal_pauses(wav, sr, text):
    """压缩两字以内台词中的异常字间静音，保留自然短停顿。"""
    out = np.asarray(wav, dtype=np.float32)
    if out.size == 0 or not audio_quality.is_very_short_text(text):
        return out
    frames = _frame_rms(out, sr)
    if frames.size < 3:
        return out
    peak = float(np.max(np.abs(out)))
    if peak < 1e-6:
        return out
    quiet = frames < max(TAIL_SILENCE_FLOOR, peak * 0.02)
    active = np.flatnonzero(~quiet)
    if active.size < 2:
        return out

    frame = max(1, int(sr * 0.020))
    hop = max(1, int(sr * 0.010))
    max_pause = max(0.0, float(SHORT_TEXT_MAX_INTERNAL_PAUSE_SECONDS))
    keep_pause = min(max_pause, max(0.0, float(SHORT_TEXT_KEEP_INTERNAL_PAUSE_SECONDS)))
    max_samples = int(sr * max_pause)
    keep_samples = max(0, int(sr * keep_pause))

    runs = []
    start = None
    for index in range(int(active[0]) + 1, int(active[-1])):
        if quiet[index] and start is None:
            start = index
        elif not quiet[index] and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, int(active[-1])))

    cuts = []
    for first, last in runs:
        begin = first * hop
        end = min(len(out), (last - 1) * hop + frame)
        if end - begin <= max_samples:
            continue
        left_keep = keep_samples // 2
        right_keep = keep_samples - left_keep
        cut_begin = min(end, begin + left_keep)
        cut_end = max(cut_begin, end - right_keep)
        if cut_end > cut_begin:
            cuts.append((cut_begin, cut_end))

    if not cuts:
        return out
    pieces = []
    cursor = 0
    for begin, end in cuts:
        if begin > cursor:
            pieces.append(out[cursor:begin])
        cursor = max(cursor, end)
    if cursor < len(out):
        pieces.append(out[cursor:])
    return np.concatenate(pieces, axis=0).astype(np.float32) if pieces else out


def process_for_playback(wav, sr, profile=None, text=''):
    """压缩极短句异常停顿，再统一响度、应用效果并补尾部静音。"""
    out = limit_short_text_internal_pauses(wav, sr, text)
    out = audio_quality.stabilize_long_speech_levels(out, sr, text)
    target_dbfs = TARGET_RMS_DBFS
    if isinstance(profile, dict):
        try:
            target_dbfs = float(
                profile.get('loudness_target_dbfs', target_dbfs))
        except (TypeError, ValueError):
            target_dbfs = TARGET_RMS_DBFS
    out = normalize_loudness(out, sr, target_dbfs=target_dbfs)
    out = apply_effects(out, sr, profile)
    if (isinstance(profile, dict)
            and bool(profile.get('normalize_after_effects'))):
        out = normalize_loudness(out, sr, target_dbfs=target_dbfs)
    return ensure_tail_silence(out, sr)


def apply_output_gain(wav, volume_percent=100.0):
    """Apply the user-facing global playback volume after all audio effects."""
    out = np.asarray(wav, dtype=np.float32)
    if out.size == 0:
        return out
    try:
        percent = float(volume_percent)
    except (TypeError, ValueError):
        percent = 100.0
    percent = max(0.0, min(125.0, percent))
    gain = percent / 100.0
    if abs(gain - 1.0) < 1e-6:
        return out
    out = (out * gain).astype(np.float32)
    peak = float(np.max(np.abs(out)))
    if peak > OUTPUT_PEAK_CEILING:
        out = (
            np.tanh(out / OUTPUT_PEAK_CEILING)
            * OUTPUT_PEAK_CEILING).astype(np.float32)
    return out


def apply_effects(wav, sr, profile):
    if profile is None or wav is None:
        return wav
    out = np.asarray(wav, dtype=np.float32)
    if out.size == 0:
        return out
    for effect in profile.get('effects') or []:
        if not isinstance(effect, dict):
            continue
        kind = str(effect.get('type') or '').lower()
        if kind == 'echo':
            out = _echo(out, sr, effect)
        elif kind == 'muffle':
            out = _muffle(out, sr, effect)
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > 0.98:
        out = out * (0.98 / peak)
    return out.astype(np.float32)


def _muffle(wav, sr, effect):
    """用频谱低通和低中频保留模拟隔着布料/手掌说话。"""
    out = np.asarray(wav, dtype=np.float32)
    if out.size < 3:
        return out
    if out.ndim > 1:
        out = out.mean(axis=1)
    cutoff = max(300.0, min(
        float(effect.get('lowpass_hz', 2300.0)),
        float(sr) * 0.45))
    highpass = max(20.0, min(
        float(effect.get('highpass_hz', 120.0)),
        cutoff * 0.8))
    order = max(1, min(4, int(effect.get('lowpass_order', 2))))
    mix = max(0.0, min(1.0, float(effect.get('mix', 0.8))))
    frequencies = np.fft.rfftfreq(len(out), d=1.0 / float(sr))

    low = 1.0 / np.sqrt(
        1.0 + np.power(frequencies / cutoff, 2.0 * order))
    high = frequencies / np.sqrt(
        np.square(frequencies) + np.square(highpass))
    response = low * high

    center = max(1.0, float(effect.get('body_center_hz', 650.0)))
    width = max(0.2, float(effect.get('body_width_octaves', 1.1)))
    body_gain = max(0.0, float(effect.get('body_gain', 0.10)))
    if body_gain:
        safe_freq = np.maximum(frequencies, 1.0)
        body = 1.0 + body_gain * np.exp(
            -0.5 * np.square(np.log2(safe_freq / center) / width))
        response = response * body

    wet = np.fft.irfft(
        np.fft.rfft(out) * response, n=len(out)).astype(np.float32)
    processed = (out * (1.0 - mix) + wet * mix).astype(np.float32)

    before = _active_rms(out, sr)
    after = _active_rms(processed, sr)
    if after > 1e-8:
        target = before * max(0.5, float(effect.get('gain', 1.0)))
        processed = (processed * min(
            1.6, max(0.5, target / after))).astype(np.float32)
    return processed


def _echo(wav, sr, effect):
    taps = effect.get('taps') or []
    mix = max(0.0, min(1.0, float(effect.get('mix', 0.7))))
    delays = []
    for tap in taps:
        if not isinstance(tap, dict):
            continue
        delay = max(0, int(sr * float(tap.get('delay_ms', 0)) / 1000.0))
        gain = max(0.0, float(tap.get('gain', 0.0)))
        if delay and gain:
            delays.append((delay, gain))
    if not delays:
        return wav
    tail = max(d for d, _ in delays)
    wet = np.zeros(len(wav) + tail, dtype=np.float32)
    for delay, gain in delays:
        wet[delay:delay + len(wav)] += wav * gain
    wet = _filter_echo_wet(wet, sr, effect)
    out = np.zeros(len(wav) + tail, dtype=np.float32)
    out[:len(wav)] += wav
    out += wet * mix
    return out


def _filter_echo_wet(wav, sr, effect):
    """Filter delayed copies so long echoes sound distant rather than doubled."""
    out = np.asarray(wav, dtype=np.float32)
    if out.size < 3:
        return out
    lowpass = effect.get('lowpass_hz')
    highpass = effect.get('highpass_hz')
    if lowpass is None and highpass is None:
        return out
    frequencies = np.fft.rfftfreq(len(out), d=1.0 / float(sr))
    response = np.ones_like(frequencies, dtype=np.float64)
    order = max(1, min(4, int(effect.get('filter_order', 2))))
    if lowpass is not None:
        cutoff = max(
            300.0, min(float(lowpass), float(sr) * 0.45))
        response /= np.sqrt(
            1.0 + np.power(frequencies / cutoff, 2.0 * order))
    if highpass is not None:
        cutoff = max(20.0, min(float(highpass), float(sr) * 0.40))
        response *= frequencies / np.sqrt(
            np.square(frequencies) + np.square(cutoff))
    return np.fft.irfft(
        np.fft.rfft(out) * response, n=len(out)).astype(np.float32)
