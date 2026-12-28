# -*- coding: utf-8 -*-
"""Breeze 云端引擎：接口与本地 BreezeEngine 兼容，但走 API。

优势
  - 首声延迟低（不用本地跑 7 GB 模型）
  - 音色由 voice_id 固定，不会每句漂移
  - 不占显存，可以边玩边生成

用法
    from breeze_cloud import CloudEngine
    eng = CloudEngine()                      # 读环境变量 BREEZE_API_KEY
    wav = eng.synth("台词", instruction="低沉", voice_id="voc_xxx")
"""
import io
import os
import random
import re
import sys
import time

import numpy as np
import soundfile as sf
import runtime_paths

DEFAULT_MODEL = 'breeze-tts-2'
DEFAULT_LANG = 'zh'
CHUNK_PAUSE_SECONDS = 0.45
CHUNK_PAUSE_VERSION = 4
# Breeze 四档：稳定=2、富有表现力=4、创意=6、强烈=8。
# 当前全局恢复“稳定/2.0”，优先抑制音色漂移。
STABLE_GUIDANCE_SCALE = 2.0
DEFAULT_GUIDANCE_SCALE = STABLE_GUIDANCE_SCALE
PLAYER_GUIDANCE_SCALE = STABLE_GUIDANCE_SCALE


RETRYABLE_CODES = {
    'GENERATION_NOT_READY', 'GENERATION_CONCURRENCY_EXCEEDED', 'RATE_LIMITED',
    'GENERATION_CAPACITY_EXCEEDED', 'INTERNAL_ERROR', 'GENERATION_FAILED',
    'GENERATION_INVALID_RESPONSE', 'UPSTREAM_GENERATION_ERROR',
    'UPSTREAM_TIMEOUT', 'GENERATION_TIMEOUT', 'DISPATCH_TIMEOUT',
    'GENERATION_INTERRUPTED', 'VOICE_DESIGN_FAILED', 'VOICE_CLONE_FAILED',
    'VOICE_LOCALIZE_FAILED',
}
NON_RETRYABLE_CODES = {
    'BAD_REQUEST', 'VALIDATION_ERROR', 'AUTH_REQUIRED', 'AUTH_INVALID_SESSION',
    'AUTH_SESSION_EXPIRED', 'AUTH_USER_UNAVAILABLE', 'AUTH_CONFIG_MISSING',
    'FORBIDDEN', 'AUTH_ADMIN_ACCESS_DENIED', 'AUTH_ADMIN_ROLE_REQUIRED',
    'BILLING_INSUFFICIENT_CREDITS', 'API_KEY_CREDIT_LIMIT_EXCEEDED',
    'RESOURCE_NOT_FOUND', 'CONFLICT', 'UPSTREAM_GENERATION_SERVICE_ERROR',
    'LLM_CONFIG_NOT_FOUND',
}


def voice_settings_for(role_id):
    scale = PLAYER_GUIDANCE_SCALE if str(role_id or '') == 'player' else DEFAULT_GUIDANCE_SCALE
    # instructions 非空时 speaker boost 默认关闭；显式开启可提高整句音色稳定性。
    return {'guidance_scale': scale, 'use_speaker_boost': True}


def is_transient_cloud_error(error):
    """按稳定错误码和状态码判断是否适合重试。"""
    status = getattr(error, 'status_code', None)
    response = getattr(error, 'response', None)
    if status is None and response is not None:
        status = getattr(response, 'status_code', None)
    try:
        status = int(status) if status is not None else None
    except Exception:
        status = None

    code = str(getattr(error, 'code', '') or '').upper()
    if code in NON_RETRYABLE_CODES:
        return False
    if code in RETRYABLE_CODES:
        return True

    if status is not None and 400 <= status < 500 and status not in (408, 425, 429):
        return False
    if status is not None and (status in (408, 425, 429, 500, 502, 503, 504)):
        return True

    text = str(error or '').lower()
    markers = (
        'upstream service', 'temporarily unavailable', 'service unavailable',
        'try again later', 'upstream timeout', 'generation timeout',
        'timed out', 'timeout', 'rate limit', 'concurrent generation',
        'capacity exceeded', 'connection reset', 'connection aborted',
        'remote end closed', 'network error', 'bad gateway',
        'gateway timeout', 'internal server error',
    )
    return any(marker in text for marker in markers)


def cloud_error_summary(error):
    status = getattr(error, 'status_code', None)
    response = getattr(error, 'response', None)
    if status is None and response is not None:
        status = getattr(response, 'status_code', None)
    code = str(getattr(error, 'code', '') or '')
    headers = getattr(response, 'headers', None) or {}
    request_id = ''
    history_id = ''
    try:
        for name in ('x-request-id', 'request-id', 'x-breeze-request-id'):
            if headers.get(name):
                request_id = str(headers.get(name))
                break
        history_id = str(headers.get('history-item-id') or '')
    except Exception:
        pass
    parts = []
    if status is not None:
        parts.append('status=%s' % status)
    if code:
        parts.append('code=%s' % code)
    if request_id:
        parts.append('request_id=%s' % request_id)
    if history_id:
        parts.append('history_item_id=%s' % history_id)
    detail = ' '.join(str(getattr(error, 'detail', '') or '').split())[:100]
    if detail:
        parts.append('detail=%s' % detail)
    return ' '.join(parts) or str(error or '')[:100]


def _explicit_retry_after(error):
    values = []
    try:
        value = getattr(error, 'retry_after', None)
        if value is not None:
            values.append(float(value))
    except Exception:
        pass
    meta = getattr(error, 'meta', None)
    if isinstance(meta, dict):
        try:
            if meta.get('retry_after_seconds') is not None:
                values.append(float(meta['retry_after_seconds']))
            if meta.get('retry_after_ms') is not None:
                values.append(float(meta['retry_after_ms']) / 1000.0)
        except Exception:
            pass
    if not values:
        return None
    return min(3600.0, max(0.0, max(values)))


def cloud_retry_delay(error, attempt, base=1.0, cap=8.0):
    """尊重服务端 Retry-After；退避时加入少量抖动。"""
    explicit = _explicit_retry_after(error)
    if explicit is not None:
        return min(3600.0, explicit + random.uniform(0.0, 0.25))
    delay = min(float(cap), max(0.2, float(base) * (2 ** max(0, int(attempt)))))
    return min(3600.0, delay + random.uniform(0.0, 0.25))


def split_tts_chunks(text, max_chars=1000):
    """一条游戏台词优先一次请求；只有超过接口上限才拆分。"""
    text = re.sub(r'\s+', ' ', text or '').strip()
    if not text:
        return []
    max_chars = max(1, int(max_chars))
    if len(text) <= max_chars:
        return [text]

    parts = [p.strip() for p in re.split(r'(?<=[。！？!?；;])', text) if p.strip()]
    chunks = []
    cur = ''
    for part in parts:
        while len(part) > max_chars:
            if cur:
                chunks.append(cur)
                cur = ''
            chunks.append(part[:max_chars])
            part = part[max_chars:]
        if cur and len(cur) + len(part) > max_chars:
            chunks.append(cur)
            cur = part
        else:
            cur += part
    if cur:
        chunks.append(cur)
    return chunks or [text]


def _to_bytes(resp):
    """把 SDK 返回的音频对象统一成 bytes。"""
    if resp is None:
        return b''
    if isinstance(resp, (bytes, bytearray)):
        return bytes(resp)
    for attr in ('read', 'content'):
        v = getattr(resp, attr, None)
        if v is None:
            continue
        try:
            data = v() if callable(v) else v
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)
        except Exception:
            pass
    try:
        return b''.join(bytes(c) for c in resp)
    except Exception:
        return b''


class CloudEngine:
    sr = 24000

    def __init__(self, api_key=None, model=DEFAULT_MODEL, language=DEFAULT_LANG,
                 verbose=True, timeout=30.0):
        from breeze_blue import BreezeBlue
        key = api_key or runtime_paths.breeze_api_key()
        if not key:
            raise RuntimeError('缺少 API key：设置环境变量 BREEZE_API_KEY，'
                               '或运行 product_setup.py 写入用户配置')
        if len(key) < 10 and os.path.exists(key):
            key = io.open(key, encoding='utf-8').read().strip()
        self.client = BreezeBlue(api_key=key, timeout=timeout)
        self.model = model
        self.language = language
        if verbose:
            print('云端就绪（model=%s, lang=%s）' % (model, language), flush=True)

    def _decode_audio(self, resp):
        data = getattr(resp, 'content', None) or _to_bytes(resp)
        if not data:
            return np.zeros(0, dtype=np.float32)
        content_type = str(getattr(resp, 'content_type', '') or '').lower()
        if 'audio/pcm' in content_type:
            if len(data) % 2:
                data = data[:-1]
            arr = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768.0
            return arr
        arr, sr = sf.read(io.BytesIO(data), dtype='float32')
        if arr.ndim > 1:
            arr = arr.mean(axis=1)
        # CloudEngine 在实时和预读线程间共享，不能把响应采样率写到
        # self.sr；否则另一个线程可能按错误采样率写入/播放。统一转换到
        # CloudEngine 固定的 24kHz 输出约定。
        if sr != self.sr and len(arr):
            try:
                import librosa
                arr = librosa.resample(
                    arr.astype(np.float32), orig_sr=sr, target_sr=self.sr)
            except Exception:
                # 保留原始数据，调用方至少不会因解码失败丢失音频。
                pass
        return arr.astype(np.float32)

    def max_concurrent_generations(self, timeout=10.0):
        data = self.client.account.entitlements(timeout=timeout)
        value = int((data or {}).get('max_concurrent_generations') or 0)
        if value < 1:
            raise RuntimeError('账号未返回有效的 max_concurrent_generations')
        return value

    @staticmethod
    def history_item_id_from_error(error):
        value = getattr(error, 'history_item_id', None)
        if value:
            return str(value)
        response = getattr(error, 'response', None)
        headers = getattr(response, 'headers', None) or {}
        try:
            return headers.get('history-item-id') or ''
        except Exception:
            return ''

    def recover_history_audio(self, history_item_id, max_wait=8.0, timeout=15.0):
        """503/504 后优先读取已保存的历史音频，避免重复提交计费。"""
        if not history_item_id:
            return None
        deadline = time.time() + max(0.0, float(max_wait))
        for attempt in range(4):
            try:
                resp = self.client.history.download_audio(
                    history_item_id, timeout=timeout)
                arr = self._decode_audio(resp)
                if arr is not None and len(arr):
                    return arr
                return None
            except Exception as e:
                if not is_transient_cloud_error(e):
                    return None
                delay = cloud_retry_delay(e, attempt, base=0.5, cap=3.0)
                if time.time() + delay > deadline:
                    return None
                time.sleep(delay)
        return None

    # ---- 单次合成 ----
    def synth(self, text, instruction=None, voice_id=None, output_format='wav',
              voice_settings=None, identity='', style='',
              prompt_policy_version='p2', generation_ticket=''):
        if not voice_id:
            raise ValueError('云端合成需要 voice_id')
        if voice_settings is None:
            voice_settings = voice_settings_for('')
        resp = self.client.text_to_speech.convert(
            voice_id=voice_id, text=text, output_format=output_format,
            model_id=self.model, language_code=self.language,
            instructions=instruction or None,
            voice_settings=voice_settings,
        )
        return self._decode_audio(resp)

    # ---- 多句合成：逐句请求，保持同一音色 ----
    def synth_chunked(self, text, instruction=None, voice_id=None,
                      voice_settings=None, max_chars=1000, identity='', style='',
                      prompt_policy_version='p2', generation_ticket=''):
        chunks = split_tts_chunks(text, max_chars=max_chars)
        if len(chunks) <= 1:
            return self.synth(
                text, instruction=instruction, voice_id=voice_id,
                voice_settings=voice_settings, identity=identity, style=style,
                prompt_policy_version=prompt_policy_version,
                generation_ticket=generation_ticket)
        parts = []
        pause = np.zeros(int(self.sr * CHUNK_PAUSE_SECONDS), dtype=np.float32)
        context = text if len(text) <= 180 else (text[:90] + '……' + text[-90:])
        for i, chunk in enumerate(chunks):
            chunk_instr = instruction or ''
            consistency = ('这是同一句完整台词的第%d/%d段，完整内容为「%s」；'
                           '必须保持整段相同的音色、情绪强度、语速和音量，'
                           '分段衔接自然，不要重新起势'
                           % (i + 1, len(chunks), context))
            chunk_instr = (chunk_instr + '；' + consistency).strip('；')
            arr = self.synth(
                chunk, instruction=chunk_instr, voice_id=voice_id,
                voice_settings=voice_settings, identity=identity, style=style,
                prompt_policy_version=prompt_policy_version,
                generation_ticket=generation_ticket)
            if arr is None or len(arr) == 0:
                raise RuntimeError('分段合成第 %d/%d 段返回空音频'
                                   % (i + 1, len(chunks)))
            if parts:
                parts.append(pause)
            parts.append(arr)
        if not parts:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(parts).astype(np.float32)

    # ---- 流式合成（yield PCM 片段） ----
    def synth_stream(self, text, instruction=None, voice_id=None,
                     voice_settings=None, identity='', style='',
                     prompt_policy_version='p2', generation_ticket=''):
        if not voice_id:
            raise ValueError('云端合成需要 voice_id')
        if voice_settings is None:
            voice_settings = voice_settings_for('')
        # output_format 是 query 参数，不能放进 body（否则 Extra inputs are not permitted）
        body = {
            'text': text,
            'model_id': self.model,
            'language_code': self.language,
        }
        if instruction:
            body['instructions'] = instruction
        if voice_settings:
            body['voice_settings'] = voice_settings
        resp = self.client.audio_stream_request(
            'POST', '/v1/text-to-speech/%s/stream' % voice_id,
            params={'output_format': 'pcm'}, json=body)
        history_item_id = getattr(resp, 'history_item_id', '') or ''
        try:
            carry = b''          # 奇数字节残留，必须带到下一块，否则整条流错位
            for data in resp.iter_bytes():
                if not data:
                    continue
                buf = carry + data
                if len(buf) % 2:
                    buf, carry = buf[:-1], buf[-1:]
                else:
                    carry = b''
                if not buf:
                    continue
                arr = np.frombuffer(buf, dtype='<i2').astype(np.float32) / 32768.0
                if arr.size:
                    yield arr
        except Exception as e:
            if history_item_id:
                try:
                    setattr(e, 'history_item_id', history_item_id)
                except Exception:
                    pass
            raise
        finally:
            try:
                resp.close()
            except Exception:
                pass

    # ---- 语音设计：用描述生成音色并保存，返回 voice_id ----
    def design_voice(self, name, description, preview_text, preview_count=1):
        prev = self.client.voices.create_design_preview(
            voice_description=description,
            text=preview_text,
            model_id=self.model,
            language_code=self.language,
            preview_count=preview_count,
        )
        # 返回结构：{"previews": [{"generated_voice_id": ...}], "text": ...}
        gen_id = None
        if isinstance(prev, dict):
            previews = prev.get('previews') or []
            if previews:
                gen_id = previews[0].get('generated_voice_id')
            gen_id = gen_id or prev.get('generated_voice_id')
        else:
            previews = getattr(prev, 'previews', None) or []
            if previews:
                gen_id = getattr(previews[0], 'generated_voice_id', None)
        if not gen_id:
            raise RuntimeError('设计预览没有返回 generated_voice_id')
        saved = self.client.voices.save_preview(
            generated_voice_id=gen_id,
            voice_name=name,
            language_code=self.language,
            voice_description=description[:400],
        )
        if isinstance(saved, dict):
            return saved.get('voice_id') or saved.get('voiceId')
        return getattr(saved, 'voice_id', None) or getattr(saved, 'voiceId', None)


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--text', default='今日天气正好，正好与你说些旧事。')
    ap.add_argument('--voice-id', default='')
    ap.add_argument(
        '--out',
        default=str(runtime_paths.user_data_dir() / 'test' / 'cloud.wav'))
    args = ap.parse_args()
    eng = CloudEngine()
    if not args.voice_id:
        print('需要 --voice-id')
        sys.exit(1)
    arr = eng.synth(args.text, voice_id=args.voice_id)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    sf.write(args.out, arr, eng.sr, subtype='PCM_16')
    print('已生成 %.2fs -> %s' % (len(arr) / eng.sr, args.out))
