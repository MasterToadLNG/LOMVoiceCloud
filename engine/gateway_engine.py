# -*- coding: utf-8 -*-
"""Cloud gateway client with a CloudEngine-compatible interface."""
import base64
import io
import json
import os
import threading
import time
from pathlib import Path

import numpy as np
import requests
import soundfile as sf

import runtime_paths
import privacy


TRANSPORT_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.ConnectTimeout,
    requests.exceptions.ChunkedEncodingError,
)
CLIENT_CAPABILITIES = ['official_context_v2']


class GatewayError(RuntimeError):
    """HTTP gateway failure with retry metadata."""

    def __init__(self, message, status_code=None, code='', detail=''):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.detail = str(detail or '')
        self.history_item_id = ''


def manifest_voice_ids(manifest):
    """Return slot_id -> voice_id from a gateway manifest."""
    slots = ((manifest or {}).get('voice_slots') or {}).get('slots') or []
    return {
        str(slot.get('id')): str(slot.get('voice_id') or '')
        for slot in slots
        if slot.get('id')
    }


def load_voice_state(path=None):
    path = Path(path or runtime_paths.runtime_file(
        'gateway_voice_state.json'))
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_voice_state(voice_ids, version='', path=None):
    path = Path(path or runtime_paths.runtime_file(
        'gateway_voice_state.json'))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps({
        'version': version or '',
        'voice_ids': dict(voice_ids or {}),
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(str(tmp), str(path))


def changed_voice_slots(previous, current):
    """Return slot changes that require removal of old cached audio."""
    previous = previous or {}
    current = current or {}
    changes = {}
    for slot_id in set(previous) | set(current):
        old = str(previous.get(slot_id) or '')
        new = str(current.get(slot_id) or '')
        if old and old != new:
            changes[slot_id] = {'old': old, 'new': new}
    return changes


class GatewayEngine:
    sr = 24000

    def __init__(self, base_url, invite_code, user_name='game-client',
                 model='breeze-tts-2', language='zh', timeout=180.0,
                 session=None, client_id='', verify=None,
                 transport_retry_attempts=2,
                 transport_retry_delay=0.45,
                 backoff_base=1.0, backoff_cap=60.0):
        self.base_url = str(base_url or '').rstrip('/')
        self.invite_code = str(invite_code or '').strip()
        self.client_id = str(client_id or user_name or 'game-client').strip()
        self.user_name = self.client_id
        self.model = str(model or 'breeze-tts-2')
        self.language = str(language or 'zh')
        self.timeout = float(timeout)
        self.session = session or requests.Session()
        self.transport_retry_attempts = max(
            1, int(transport_retry_attempts or 1))
        self.transport_retry_delay = max(0.0, float(transport_retry_delay))
        self.backoff_base = max(0.2, float(backoff_base or 1.0))
        self.backoff_cap = max(
            self.backoff_base, float(backoff_cap or 60.0))
        self._backoff_lock = threading.Lock()
        self._backoff_until = {
            'realtime': 0.0,
            'prefetch': 0.0,
        }
        self._backoff_streak = {
            'realtime': 0,
            'prefetch': 0,
        }
        if verify is not None:
            self.session.verify = verify
        self._token = ''
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()
        self.manifest = {}
        self._slots = {}
        # 每个工作线程只读取自己刚发出的请求状态。预读和实时共用同一个
        # GatewayEngine，若把状态放在实例字段上，并发请求会互相覆盖。
        self._cache_state = threading.local()
        self.last_cache_status = ''
        self.last_cache_key = ''
        if not self.base_url:
            raise ValueError('网关地址不能为空')
        if not self.client_id:
            raise ValueError('客户端标识不能为空')
        self._refresh_token(force=True)
        self._fetch_manifest()
        self._slots = self._load_slot_map(
            (self.manifest or {}).get('voice_slots'))

    @property
    def last_cache_status(self):
        return str(getattr(self._cache_state, 'cache_status', '') or '')

    @last_cache_status.setter
    def last_cache_status(self, value):
        self._cache_state.cache_status = str(value or '')

    @property
    def last_cache_key(self):
        return str(getattr(self._cache_state, 'cache_key', '') or '')

    @last_cache_key.setter
    def last_cache_key(self, value):
        self._cache_state.cache_key = str(value or '')

    @classmethod
    def from_runtime(cls):
        config = runtime_paths.load_config()
        if runtime_paths.product_mode():
            url = (os.environ.get('HUOXIA_GATEWAY_URL')
                   or runtime_paths.configured_gateway_url() or '').strip()
        else:
            url = (os.environ.get('HUOXIA_GATEWAY_URL')
                   or config.get('gateway_url') or '').strip()
        invite = (os.environ.get('HUOXIA_GATEWAY_INVITE_CODE')
                  or config.get('gateway_invite_code') or '').strip()
        if not url:
            return None
        client_id = (
            os.environ.get('HUOXIA_CLIENT_ID')
            or runtime_paths.ensure_client_id())
        return cls(
            base_url=url,
            invite_code=invite,
            user_name=client_id,
            client_id=client_id,
            verify=runtime_paths.gateway_verify(),
        )

    @staticmethod
    def _load_slot_map(data=None):
        if isinstance(data, dict) and data.get('slots'):
            data = data
        else:
            path = Path(runtime_paths.voice_dir()) / 'voice_slots.json'
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                return {}
        if not isinstance(data, dict):
            return {}
        result = {}
        for slot in data.get('slots') or []:
            voice_id = str(slot.get('voice_id') or '').strip()
            slot_id = str(slot.get('id') or '').strip()
            if voice_id and slot_id:
                result.setdefault(voice_id, slot_id)
        return result

    def _safe_error(self, error, limit=120):
        return privacy.redact_gateway_text(
            str(error)[:limit],
            self.base_url,
            product_mode=runtime_paths.product_mode())

    @staticmethod
    def _normalize_request_scope(value):
        return (
            'prefetch'
            if str(value or '').strip().lower() == 'prefetch'
            else 'realtime')

    @staticmethod
    def _payload_request_scope(payload):
        value = (payload or {}).get('purpose') if isinstance(
            payload, dict) else ''
        return GatewayEngine._normalize_request_scope(value)

    @staticmethod
    def _ticket_request_scope(ticket):
        """Read the scheduling hint only; the server still verifies the ticket."""
        text = str(ticket or '').strip()
        if not text or '.' not in text:
            return 'realtime'
        try:
            body = text.split('.', 1)[0]
            raw = base64.urlsafe_b64decode(
                (body + '=' * (-len(body) % 4)).encode('ascii'))
            claims = json.loads(raw.decode('utf-8'))
            return GatewayEngine._normalize_request_scope(
                (claims or {}).get('purpose'))
        except Exception:
            return 'realtime'

    def _backoff_delay(self, request_scope='realtime'):
        scope = self._normalize_request_scope(request_scope)
        now = time.time()
        with self._backoff_lock:
            delay = float(
                self._backoff_until.get(scope, 0.0) or 0.0) - now
            if scope == 'prefetch':
                # Background work always yields while realtime is backing off.
                realtime_delay = float(
                    self._backoff_until.get('realtime', 0.0) or 0.0) - now
                delay = max(delay, realtime_delay)
        return max(0.0, delay)

    def _wait_for_backoff(self, request_scope='realtime'):
        while True:
            delay = self._backoff_delay(request_scope)
            if delay <= 0:
                return
            time.sleep(delay)

    @staticmethod
    def _retry_after_seconds(response):
        raw = str((response.headers or {}).get('Retry-After') or '').strip()
        if not raw:
            return None
        try:
            return max(0.0, float(raw))
        except ValueError:
            return None

    def _note_response(self, response, request_scope='realtime'):
        status = int(getattr(response, 'status_code', 0) or 0)
        now = time.time()
        scope = self._normalize_request_scope(request_scope)
        with self._backoff_lock:
            if status in (429, 502, 503):
                explicit = self._retry_after_seconds(response)
                delay = explicit
                streak = int(self._backoff_streak.get(scope, 0) or 0)
                if delay is None:
                    delay = min(
                        self.backoff_cap,
                        self.backoff_base * (2 ** min(
                            streak, 6)))
                delay = min(
                    self.backoff_cap, max(0.2, float(delay)))
                self._backoff_streak[scope] = min(streak + 1, 8)
                self._backoff_until[scope] = max(
                    float(self._backoff_until.get(scope, 0.0) or 0.0),
                    now + delay)
                return
            if 200 <= status < 400:
                self._backoff_streak[scope] = 0
                if now >= float(
                        self._backoff_until.get(scope, 0.0) or 0.0):
                    self._backoff_until[scope] = 0.0

    def _send(self, method, path, request_scope='realtime', **kwargs):
        """Retry fresh-connect failures once; upper layers own longer backoff."""
        last_error = None
        scope = self._normalize_request_scope(request_scope)
        for attempt in range(self.transport_retry_attempts):
            self._wait_for_backoff(scope)
            try:
                response = getattr(self.session, method)(
                    self.base_url + path, **kwargs)
                self._note_response(response, scope)
                return response
            except TRANSPORT_ERRORS as exc:
                last_error = exc
                if attempt + 1 >= self.transport_retry_attempts:
                    raise
                delay = self.transport_retry_delay * (2 ** attempt)
                if delay > 0:
                    time.sleep(delay)
        raise last_error

    def _fetch_manifest(self):
        """Pull the server-authoritative voice mapping; stale local files are fallback."""
        try:
            token = self._refresh_token()
            response = self._send(
                'get', '/test/manifest',
                headers={'Authorization': 'Bearer ' + token},
                timeout=15.0,
            )
            if response.status_code == 401:
                token = self._refresh_token(force=True)
                response = self._send(
                    'get', '/test/manifest',
                    headers={'Authorization': 'Bearer ' + token},
                    timeout=15.0,
                )
            if response.status_code == 200:
                payload = response.json()
                if (isinstance(payload, dict)
                        and (payload.get('voice_slots') or {}).get('slots')
                        and payload.get('obj_map')):
                    self.manifest = payload
                    return
                raise GatewayError('云端声线清单缺少 voice_slots 或 obj_map')
            raise GatewayError(
                '获取云端声线清单失败：HTTP %s' % response.status_code,
                response.status_code)
        except GatewayError:
            raise
        except Exception as exc:
            raise GatewayError(
                '获取云端声线清单失败：%s' % self._safe_error(exc, 100))

    def _refresh_token(self, force=False):
        with self._token_lock:
            now = time.time()
            if (not force and self._token
                    and now < self._token_expires_at):
                return self._token
            try:
                response = self._send(
                    'post', '/test/auth/exchange',
                    json={
                        'invite_code': self.invite_code,
                        'user_name': self.user_name,
                        'client_id': self.client_id,
                    },
                    timeout=15.0,
                )
            except Exception as exc:
                raise GatewayError(
                    '无法连接配音网关：%s' % self._safe_error(exc, 100))
            if response.status_code != 200:
                raise GatewayError(
                    '网关鉴权失败：HTTP %s' % response.status_code,
                    response.status_code)
            try:
                payload = response.json()
                token = str(payload.get('access_token') or '')
                expires = int(payload.get('expires_in') or 3600)
            except Exception as exc:
                raise GatewayError('网关鉴权响应无效：%s' % str(exc)[:80])
            if not token:
                raise GatewayError('网关没有返回 access_token')
            self._token = token
            self._token_expires_at = now + max(30, expires - 30)
            return token

    def _voice_slot(self, voice_id):
        slot = self._slots.get(str(voice_id or ''))
        if not slot:
            raise GatewayError(
                '网关无法映射 voice_id：%s' % (voice_id or '空'),
                code='VOICE_SLOT_NOT_FOUND')
        return slot

    def _post_plan_payload(self, path, payload, label):
        last_error = None
        request_scope = self._payload_request_scope(payload)
        for attempt in range(2):
            token = self._refresh_token(force=(attempt > 0))
            try:
                response = self._send(
                    'post', path,
                    headers={'Authorization': 'Bearer ' + token},
                    json=payload,
                    timeout=self.timeout,
                    request_scope=request_scope,
                )
            except Exception as exc:
                raise GatewayError(
                    '%s失败：%s' % (label, self._safe_error(exc, 100)))
            if response.status_code == 401 and attempt == 0:
                last_error = GatewayError('网关 token 已过期', 401)
                continue
            if response.status_code != 200:
                detail = ''
                try:
                    detail = response.json().get('detail') or ''
                except Exception:
                    detail = response.text[:120]
                raise GatewayError(
                    '%s失败：HTTP %s %s'
                    % (label, response.status_code, detail),
                    response.status_code, detail=detail)
            data = response.json()
            if not isinstance(data, dict):
                raise GatewayError('%s响应无效' % label)
            return data
        raise last_error or GatewayError('%s失败' % label)

    def plan_event(self, payload):
        """Request the legacy authoritative synthesis plan."""
        return self._post_plan_payload(
            '/test/plan_event', payload, '获取云端合成计划')

    def resolve_event(self, payload):
        """Return plan, shared-cache state and playback effect in one call."""
        return self._post_plan_payload(
            '/test/resolve_event', payload, '解析云端演出')

    def prefetch_plan(self, payload):
        """Request server-side stateless prefetch candidates."""
        return self._post_plan_payload(
            '/test/prefetch_plan', payload, '获取云端预读计划')

    def session_plan(self, payload):
        """Resolve scene context and prefetch candidates in one request."""
        return self._post_plan_payload(
            '/test/session_plan', payload, '获取云端会话计划')

    def report_problem(self, payload):
        """Submit a structured line problem marker without generating audio."""
        return self._post_plan_payload(
            '/test/feedback/problem', payload, '提交问题标记')

    def credit_summary(self):
        token = self._refresh_token()
        response = self._send(
            'get', '/test/credits',
            headers={'Authorization': 'Bearer ' + token}, timeout=15.0)
        if response.status_code != 200:
            raise GatewayError(
                '读取 MOD 积分失败：HTTP %s' % response.status_code,
                response.status_code)
        return response.json()

    def _tts(self, text, instruction=None, voice_id=None, voice_settings=None,
             identity='', style='', prompt_policy_version='p2',
             generation_ticket=''):
        if not voice_id:
            raise GatewayError('网关合成需要 voice_id')
        body = {
            'text': text,
            'voice_slot': self._voice_slot(voice_id),
            'identity': identity or '',
            'instruction': instruction or '',
            'style': style or '',
            'settings': voice_settings or {},
            'prompt_policy_version': prompt_policy_version or 'p2',
            'generation_ticket': generation_ticket or '',
            'client_capabilities': list(CLIENT_CAPABILITIES),
        }
        # 清除本线程上一次请求的状态，避免响应缺少缓存头时误报为命中。
        self.last_cache_status = ''
        self.last_cache_key = ''
        last_error = None
        request_scope = self._ticket_request_scope(generation_ticket)
        for attempt in range(2):
            token = self._refresh_token(force=(attempt > 0))
            try:
                response = self._send(
                    'post', '/test/tts',
                    headers={'Authorization': 'Bearer ' + token},
                    json=body,
                    timeout=self.timeout,
                    request_scope=request_scope,
                )
            except Exception as exc:
                raise GatewayError(
                    '网关请求失败：%s' % self._safe_error(exc, 100))
            if response.status_code == 401 and attempt == 0:
                last_error = GatewayError('网关 token 已过期', 401)
                continue
            if response.status_code != 200:
                detail = ''
                try:
                    detail = response.json().get('detail') or ''
                except Exception:
                    detail = response.text[:100]
                raise GatewayError(
                    '网关合成失败：HTTP %s %s'
                    % (response.status_code, str(detail)[:100]),
                    response.status_code, detail=str(detail)[:100])
            try:
                arr, sr = sf.read(
                    io.BytesIO(response.content), dtype='float32')
            except Exception as exc:
                raise GatewayError(
                    '网关返回音频无法解码：%s' % str(exc)[:80])
            if arr.ndim > 1:
                arr = arr.mean(axis=1)
            self.last_cache_status = response.headers.get(
                'X-Cache-Status', '')
            self.last_cache_key = response.headers.get('X-Cache-Key', '')
            arr = np.asarray(arr, dtype=np.float32)
            if sr != self.sr and len(arr):
                try:
                    import librosa
                    arr = librosa.resample(
                        arr, orig_sr=sr, target_sr=self.sr)
                except Exception:
                    pass
            return arr.astype(np.float32)
        raise last_error or GatewayError('网关请求失败')

    def synth(self, text, instruction=None, voice_id=None, output_format='wav',
              voice_settings=None, identity='', style='',
              prompt_policy_version='p2', generation_ticket=''):
        return self._tts(
            text, instruction=instruction, voice_id=voice_id,
            voice_settings=voice_settings, identity=identity, style=style,
            prompt_policy_version=prompt_policy_version,
            generation_ticket=generation_ticket)

    def synth_chunked(self, text, instruction=None, voice_id=None,
                      voice_settings=None, max_chars=1000, identity='',
                      style='', prompt_policy_version='p2',
                      generation_ticket=''):
        return self.synth(
            text, instruction=instruction, voice_id=voice_id,
            voice_settings=voice_settings, identity=identity, style=style,
            prompt_policy_version=prompt_policy_version,
            generation_ticket=generation_ticket)

    def synth_stream(self, text, instruction=None, voice_id=None,
                     voice_settings=None, identity='', style='',
                     prompt_policy_version='p2',
                     generation_ticket=''):
        arr = self.synth(
            text, instruction=instruction, voice_id=voice_id,
            voice_settings=voice_settings, identity=identity, style=style,
            prompt_policy_version=prompt_policy_version,
            generation_ticket=generation_ticket)
        if arr is not None and len(arr):
            yield arr

    def max_concurrent_generations(self, timeout=10.0):
        return int(os.environ.get('HUOXIA_GATEWAY_CONCURRENCY', '3'))

    @staticmethod
    def history_item_id_from_error(error):
        return str(getattr(error, 'history_item_id', '') or '')

    def recover_history_audio(self, history_item_id, max_wait=8.0,
                              timeout=15.0):
        return None
