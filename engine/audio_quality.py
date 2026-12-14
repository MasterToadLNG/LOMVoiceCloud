# -*- coding: utf-8 -*-
"""生成音频的音色稳定性检查。

云端 TTS 偶尔会在同一句的句间发生音色漂移。这里用基频中位数做一次
轻量检查，只对包含多个句子的较长音频启用，命中后由调用方重生成。
"""
import re

import numpy as np

_SEMANTIC_STRIP = re.compile(
    r'[\s，。！？!?、；;：:…·\.\-—～~“”"\'‘’（）()\[\]【】《》<>]+')
SHORT_VOCAL_CHARS = (
    '呜', '哇', '啊', '呀', '哦', '嗯', '哈', '嘿', '嘻',
    '咿', '咦', '唔', '诶', '欸', '哎', '唉', '呃', '喔',
    '嗷', '哼', '咕',
)
LONG_SPEECH_MIN_SECONDS = 8.0
LONG_SPEECH_MIN_CHARS = 45
LOCAL_DIP_RATIO = 0.45
LOCAL_DIP_TARGET_RATIO = 0.65
LOCAL_DIP_MAX_BOOST = 2.2


def _load_librosa():
    """加载完整可用的 librosa；部分安装或缺少 API 时视为不可用。"""
    try:
        import librosa
    except Exception:
        return None
    required = ('resample', 'yin', 'feature', 'effects')
    if not all(hasattr(librosa, name) for name in required):
        return None
    return librosa


def semantic_text(text):
    return _SEMANTIC_STRIP.sub('', str(text or ''))


def is_punctuation_only(text):
    return bool(str(text or '').strip()) and not semantic_text(text)


def is_very_short_text(text, max_chars=2):
    value = semantic_text(text)
    return 0 < len(value) <= max(1, int(max_chars))


def is_short_vocal_text(text):
    """只把真正以拟声为主的短句识别为短拟声。"""
    value = semantic_text(text)
    if not value:
        return False
    length = len(value)
    if length > 8:
        return False
    vocal_count = sum(ch in SHORT_VOCAL_CHARS for ch in value)
    if vocal_count == length:
        return True
    if length <= 4 and value[0] in SHORT_VOCAL_CHARS:
        return vocal_count * 2 >= length
    return False


def short_tts_guidance(text, instruction=''):
    """极短台词的统一表演约束，避免拖音、补词和怪异停顿。"""
    if not is_very_short_text(text):
        return instruction or ''
    guard = '正常语速，连贯念完'
    return ((instruction or '') + '；' + guard).strip('；')


def _mono(wav):
    arr = np.asarray(wav, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    return arr


def stabilize_long_speech_levels(wav, sr, text=''):
    """Raise isolated low-level regions inside long speech without flattening it.

    This runs at playback time only. It targets active frames whose local RMS
    falls below a fraction of the sentence reference, then smooths the gain
    envelope to avoid pumping. Silence and normal expressive dynamics remain
    mostly unchanged.
    """
    arr = _mono(wav)
    if arr.size < int(sr * LONG_SPEECH_MIN_SECONDS):
        return arr
    if len(semantic_text(text)) < LONG_SPEECH_MIN_CHARS:
        return arr
    frame = max(256, int(sr * 0.04))
    hop = max(128, int(sr * 0.02))
    if len(arr) < frame * 2:
        return arr
    padded = np.pad(arr, (frame // 2, frame // 2), mode='constant')
    count = 1 + (len(padded) - frame) // hop
    if count < 8:
        return arr
    rms = np.asarray([
        np.sqrt(np.mean(np.square(
            padded[index * hop:index * hop + frame]), dtype=np.float64))
        for index in range(count)
    ], dtype=np.float32)
    positive = rms[rms > 1e-4]
    if len(positive) < 12:
        return arr
    reference = float(np.percentile(positive, 70))
    floor = max(1e-4, reference * 0.03)
    if reference <= 1e-5:
        return arr

    gains = np.ones_like(rms)
    for index, value in enumerate(rms):
        if value <= floor:
            continue
        ratio = float(value) / reference
        if ratio >= LOCAL_DIP_RATIO:
            continue
        target = reference * LOCAL_DIP_TARGET_RATIO
        gains[index] = min(
            LOCAL_DIP_MAX_BOOST, max(1.0, target / max(float(value), 1e-6)))
    if float(np.max(gains)) <= 1.001:
        return arr

    smooth_frames = max(3, int(0.12 * sr / hop))
    kernel = np.ones(smooth_frames, dtype=np.float32) / smooth_frames
    gains = np.convolve(gains, kernel, mode='same').astype(np.float32)
    positions = np.arange(count, dtype=np.float32) * hop + frame // 2
    sample_positions = np.arange(len(arr), dtype=np.float32)
    sample_gains = np.interp(
        sample_positions, positions, gains, left=gains[0], right=gains[-1])
    out = arr * sample_gains
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > 0.98:
        out = out * (0.98 / peak)
    return out.astype(np.float32)


def should_check(text):
    """多句音频才检查，避免低估独句和短拟声的正常音高变化。"""
    t = re.sub(r'\s+', '', text or '')
    marks = len(re.findall(r'[。！？!?]', t))
    return marks >= 2 and len(t) >= 12


def voice_shift_info(wav, sr, text='', expected_gender=''):
    """返回前后半句的基频中位数和漂移判断。"""
    result = {'checked': False, 'shifted': False, 'reason': '',
              'first_hz': None, 'second_hz': None, 'ratio': None}
    if not should_check(text):
        return result
    arr = _mono(wav)
    if arr.size == 0 or len(arr) < int(sr * 2.5):
        return result
    librosa = _load_librosa()
    if librosa is None:
        return result
    target_sr = 16000
    y = librosa.resample(arr, orig_sr=sr, target_sr=target_sr)
    mid = len(y) // 2
    medians = []
    for seg in (y[:mid], y[mid:]):
        if len(seg) < 512:
            medians.append(None)
            continue
        try:
            f0 = librosa.yin(seg, fmin=60, fmax=400, sr=target_sr,
                             frame_length=2048, hop_length=160)
            rms = librosa.feature.rms(
                y=seg, frame_length=2048, hop_length=160)[0]
            n = min(len(f0), len(rms))
            good = (rms[:n] > 0.01) & np.isfinite(f0[:n])
            vals = f0[:n][good]
            medians.append(float(np.median(vals)) if len(vals) >= 12 else None)
        except Exception:
            medians.append(None)
    result['checked'] = True
    result['first_hz'] = medians[0]
    result['second_hz'] = medians[1]
    if medians[0] is None or medians[1] is None:
        return result
    ratio = medians[1] / max(medians[0], 1e-6)
    result['ratio'] = ratio
    male_to_female = (medians[0] <= 180 and medians[1] >= 205
                      and ratio >= 1.55)
    female_to_male = (medians[0] >= 205 and medians[1] <= 180
                      and ratio <= 0.65)
    # 不按绝对音高判断：年轻男声和愤怒高喊都可能天然偏高。只拦截同句内双向大幅跳变。
    result['shifted'] = bool(male_to_female or female_to_male)
    result['reason'] = ('male_to_female' if male_to_female else
                        ('female_to_male' if female_to_male else ''))
    return result


def segment_voice_drift(wav, sr, expected_gender=''):
    """按语音段检查长句内部是否出现音高/音色级别的明显漂移。

    只做一次重采样、一次 YIN 和一次 RMS，避免对每个片段重复做重分析。
    该检查用于长句兜底，不参与普通短句。
    """
    result = {
        'checked': False,
        'shifted': False,
        'reason': '',
        'score': 1.0,
        'baseline_hz': None,
        'min_hz': None,
        'max_hz': None,
        'f0s': [],
    }
    arr = _mono(wav)
    if len(arr) < int(sr * 2.5):
        return result
    librosa = _load_librosa()
    if librosa is None:
        return result

    target_sr = 16000
    y = librosa.resample(arr, orig_sr=sr, target_sr=target_sr)
    hop = 160
    frame = 2048
    if len(y) < target_sr * 2.5:
        return result
    f0 = librosa.yin(
        y, fmin=60, fmax=400, sr=target_sr,
        frame_length=frame, hop_length=hop)
    rms = librosa.feature.rms(
        y=y, frame_length=frame, hop_length=hop)[0]
    n = min(len(f0), len(rms))
    f0 = f0[:n]
    rms = rms[:n]
    result['checked'] = True

    def median_between(start, end):
        first = max(0, int(start) // hop)
        last = min(n, max(first + 1, int(end) // hop))
        if last <= first:
            return None
        good = (rms[first:last] > 0.01) & np.isfinite(f0[first:last])
        values = f0[first:last][good]
        return float(np.median(values)) if len(values) >= 8 else None

    try:
        intervals = librosa.effects.split(
            y, top_db=32, frame_length=frame, hop_length=hop)
    except Exception:
        intervals = []
    values = []
    for start, end in intervals:
        if (end - start) < int(target_sr * 0.3):
            continue
        median = median_between(start, end)
        if median is not None:
            values.append(median)

    values.sort()
    result['f0s'] = [round(value, 1) for value in values]
    if len(values) < 3:
        return result

    baseline = float(np.median(values))
    low = float(values[0])
    high = float(values[-1])
    high_ratio = high / max(baseline, 1e-6)
    low_ratio = baseline / max(low, 1e-6)
    score = max(high_ratio, low_ratio)
    result.update({
        'baseline_hz': round(baseline, 1),
        'min_hz': round(low, 1),
        'max_hz': round(high, 1),
        'score': round(score, 3),
    })

    gender = str(expected_gender or '')
    reason = ''
    shifted = False
    if '男' in gender:
        shifted = (high >= 180.0 and high_ratio >= 1.55
                   and high >= low * 1.5)
        if shifted:
            reason = 'male_to_female'
    elif '女' in gender:
        shifted = (baseline >= 180.0 and low <= 170.0
                   and low_ratio >= 1.55 and high >= low * 1.5)
        if shifted:
            reason = 'female_to_male'
    else:
        shifted = high_ratio >= 1.75 and low_ratio >= 1.25
        if shifted:
            reason = 'segment_voice_drift'

    result['shifted'] = bool(shifted)
    result['reason'] = reason
    return result


def timbre_shift_info(wav, sr):
    """用分段频谱质心检查音色宽度是否发生明显变化。

    音高只能发现换调，无法发现相近音高下的共振峰/音色变化；
    这里检查长句各语音段的频谱质心跨度，作为音高检查的补充。
    """
    result = {
        'checked': False,
        'shifted': False,
        'reason': '',
        'score': 1.0,
        'centroids': [],
        'min_hz': None,
        'max_hz': None,
    }
    arr = _mono(wav)
    if len(arr) < int(sr * 2.5):
        return result
    librosa = _load_librosa()
    if librosa is None:
        return result

    try:
        intervals = librosa.effects.split(
            arr, top_db=32, frame_length=2048, hop_length=256)
    except Exception:
        return result
    centroids = []
    for start, end in intervals:
        if (end - start) < int(sr * 0.3):
            continue
        segment = arr[start:end]
        try:
            values = librosa.feature.spectral_centroid(
                y=segment, sr=sr, n_fft=2048, hop_length=256)[0]
        except Exception:
            continue
        if len(values):
            centroids.append(float(np.median(values)))

    result['checked'] = True
    result['centroids'] = [round(value, 1) for value in centroids]
    if len(centroids) < 4:
        return result
    low = float(min(centroids))
    high = float(max(centroids))
    ratio = high / max(low, 1e-6)
    result.update({
        'min_hz': round(low, 1),
        'max_hz': round(high, 1),
        'score': round(ratio, 3),
    })
    # 保守阈值：既要有较大的相对变化，也要有足够绝对跨度。
    if ratio >= 1.9 and (high - low) >= 900.0:
        result['shifted'] = True
        result['reason'] = 'spectral_timbre_drift'
    return result
