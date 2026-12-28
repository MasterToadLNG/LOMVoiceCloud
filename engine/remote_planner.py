# -*- coding: utf-8 -*-
"""Use the gateway as the authoritative synthesis-plan provider."""
from collections import OrderedDict
import hashlib
import json
import os
import threading
import time
from types import SimpleNamespace

from synthesis_plan import SynthesisPlan
import text_normalizer


CLIENT_CAPABILITIES = ['official_context_v2']


class RemotePlanner:
    def __init__(self, gateway_engine, local_planner, user_voice_matches=None,
                 user_account_fingerprint='', strict=False,
                 allow_mod_prefetch=False):
        self.gateway = gateway_engine
        self.local = local_planner
        self.user_voice_matches = user_voice_matches or {}
        self.user_account_fingerprint = str(
            user_account_fingerprint or '')
        self.strict = bool(strict)
        self.allow_mod_prefetch = bool(allow_mod_prefetch)
        self._cache = OrderedDict()
        self._cache_lock = threading.Lock()
        # Keep repeated identical events cheap while allowing an official
        # maintenance take to reach running clients quickly.
        self._cache_ttl = max(1.0, float(
            os.environ.get('HUOXIA_PLAN_CACHE_TTL', '15')))
        self._cache_limit = 5000
        self._session_plan_supported = None

    def _cache_key(self, payload):
        manifest_version = str(
            getattr(self.gateway, 'manifest', {}).get('version') or '')
        raw = json.dumps(
            [manifest_version, payload],
            ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        return hashlib.sha1(raw.encode('utf-8')).hexdigest()

    def _cached(self, key):
        now = time.time()
        with self._cache_lock:
            item = self._cache.get(key)
            if not item:
                return None
            created_at, data = item
            if now - created_at > self._cache_ttl:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return data

    def _store(self, key, data):
        with self._cache_lock:
            self._cache[key] = (time.time(), data)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_limit:
                self._cache.popitem(last=False)

    def build(self, text, speaker, info, oid, art_id='', face=None,
              prev_spk='', prev_text='', free_player_desc=False,
              speech_text_source=None, lookup_text=None,
              inner_thought=False, large_text=False, small_text=False,
              resolved_script='', resolved_index=-1, purpose='realtime'):
        speech_source = (
            text if speech_text_source is None else speech_text_source)
        source_script_variant = text_normalizer.script_variant(speech_source)
        script_variant = text_normalizer.ZH_HANS
        payload = {
            'text': text,
            'speaker': speaker or '',
            'oid': oid or '',
            'art_id': art_id or '',
            'face': face or '',
            'prev_spk': prev_spk or '',
            'prev_text': prev_text or '',
            'free_player_desc': bool(free_player_desc),
            'inner_thought': bool(inner_thought),
            'large_text': bool(large_text),
            'small_text': bool(small_text),
            'resolved_script': str(resolved_script or ''),
            'resolved_index': (
                -1 if resolved_index is None else int(resolved_index)),
            'purpose': str(purpose or 'realtime'),
            'mod_prefetch_opt_in': bool(
                self.allow_mod_prefetch and purpose == 'prefetch'),
            'speech_text_source': speech_text_source,
            'lookup_text': lookup_text,
            'script_variant': source_script_variant,
            'user_voice_matches': self.user_voice_matches,
            'user_account_fingerprint': self.user_account_fingerprint,
            'client_capabilities': list(CLIENT_CAPABILITIES),
        }
        cache_key = self._cache_key(payload)
        data = self._cached(cache_key)
        try:
            if data is None:
                resolve = getattr(self.gateway, 'resolve_event', None)
                if resolve:
                    try:
                        data = resolve(payload)
                    except Exception as exc:
                        if getattr(exc, 'status_code', None) not in (404, 405):
                            raise
                        data = self.gateway.plan_event(payload)
                else:
                    data = self.gateway.plan_event(payload)
                self._store(cache_key, data)
        except Exception:
            if self.strict:
                raise
            return self.local.build(
                text, speaker, info, oid, art_id=art_id, face=face,
                prev_spk=prev_spk, prev_text=prev_text,
                free_player_desc=free_player_desc,
                speech_text_source=speech_text_source,
                lookup_text=lookup_text,
                inner_thought=inner_thought,
                large_text=large_text,
                small_text=small_text)

        line_override_id = str(data.get('line_override_id') or '')
        components = (
            (SimpleNamespace(
                kind='line_override:' + line_override_id, text=''),)
            if line_override_id else ()
        )
        merged_info = dict(info or {})
        merged_info.update(data.get('info') or {})
        platform_cache = dict(data.get('platform_cache') or {})
        return SynthesisPlan(
            oid=str(data.get('oid') or oid or ''),
            info=merged_info,
            voice_id=str(data.get('voice_id') or ''),
            style=str(data.get('style') or ''),
            spec=dict(data.get('spec') or {}),
            instruction=str(data.get('instruction') or ''),
            speech_text=str(data.get('speech_text') or text),
            lookup_text=str(data.get('lookup_text') or lookup_text or text),
            settings=dict(data.get('settings') or {}),
            generation_tag=str(data.get('generation_tag') or ''),
            prompt_policy_version=str(
                data.get('prompt_policy_version') or 'p2'),
            cache_identity=str(data.get('cache_identity') or ''),
            cache_key=str(data.get('cache_key') or ''),
            provider=str(data.get('provider') or 'gateway'),
            performance_mode=str(data.get('performance_mode') or ''),
            remote=True,
            features=(),
            components=components,
            truncated=False,
            raw_length=0,
            portrait_override_id=str(
                data.get('portrait_override_id') or ''),
            playback_effect=(
                dict(data.get('playback_effect'))
                if isinstance(data.get('playback_effect'), dict) else None),
            platform_cache_status=str(
                platform_cache.get('status') or ''),
            platform_cache_key=str(platform_cache.get('key') or ''),
            platform_cache_bytes=int(platform_cache.get('bytes') or 0),
            platform_cache_duration=float(
                platform_cache.get('duration') or 0.0),
            script_variant=text_normalizer.ZH_HANS,
            generation_ticket=str(data.get('generation_ticket') or ''),
            content_scope=str(data.get('content_scope') or 'official'),
            charge_policy=str(data.get('charge_policy') or 'platform'),
            cache_scope=str(
                data.get('cache_scope') or 'official_shared'),
            credit_cost=float(data.get('credit_cost') or 0.0),
            prefetch_allowed=bool(
                data.get('prefetch_allowed', True)),
            generation_allowed=bool(
                data.get('generation_allowed', True)),
            official_match_reason=str(
                data.get('official_match_reason') or ''),
            classification_policy=str(
                data.get('classification_policy') or ''),
        )

    def prefetch_plan(self, payload):
        """Request server-side candidate planning; None enables local fallback."""
        method = getattr(self.gateway, 'prefetch_plan', None)
        if method is None:
            return None
        try:
            request = dict(payload or {})
            request['mod_prefetch_opt_in'] = bool(
                self.allow_mod_prefetch)
            return method(request)
        except Exception:
            if self.strict:
                return None
            return None

    def session_plan(self, payload):
        """Use the combined 0.16 endpoint, or return None for legacy servers."""
        if self._session_plan_supported is False:
            return None
        method = getattr(self.gateway, 'session_plan', None)
        if method is None:
            self._session_plan_supported = False
            return None
        try:
            request = dict(payload or {})
            request['mod_prefetch_opt_in'] = bool(
                self.allow_mod_prefetch)
            result = method(request)
        except Exception as exc:
            if getattr(exc, 'status_code', None) in (404, 405):
                self._session_plan_supported = False
            return None
        if not isinstance(result, dict):
            return None
        self._session_plan_supported = True
        return result
