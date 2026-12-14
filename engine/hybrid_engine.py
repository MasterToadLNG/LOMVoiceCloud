# -*- coding: utf-8 -*-
"""Route TTS calls to the user's Breeze account or the shared gateway."""
import threading


class HybridEngine:
    def __init__(self, gateway_engine, user_engine=None, user_voice_ids=None):
        self.gateway_engine = gateway_engine
        self.user_engine = user_engine
        self.user_voice_ids = {
            str(voice_id) for voice_id in (user_voice_ids or set())
            if voice_id
        }
        # First version serializes user-account TTS. Breeze accounts can have
        # a lower concurrency entitlement than the shared gateway.
        self._user_slots = threading.Semaphore(1)
        self.sr = gateway_engine.sr
        self.model = gateway_engine.model
        self.language = gateway_engine.language
        self._state = threading.local()

    @property
    def last_cache_status(self):
        return str(getattr(self._state, 'cache_status', '') or '')

    @last_cache_status.setter
    def last_cache_status(self, value):
        self._state.cache_status = str(value or '')

    @property
    def last_cache_key(self):
        return str(getattr(self._state, 'cache_key', '') or '')

    @last_cache_key.setter
    def last_cache_key(self, value):
        self._state.cache_key = str(value or '')

    def _uses_user(self, voice_id):
        return bool(self.user_engine and str(voice_id) in self.user_voice_ids)

    def _sync_gateway_status(self):
        self.last_cache_status = getattr(
            self.gateway_engine, 'last_cache_status', '')
        self.last_cache_key = getattr(
            self.gateway_engine, 'last_cache_key', '')

    def synth(self, text, **kwargs):
        voice_id = kwargs.get('voice_id')
        if self._uses_user(voice_id):
            with self._user_slots:
                result = self.user_engine.synth(text, **kwargs)
            self.last_cache_status = 'user'
            self.last_cache_key = ''
            return result
        result = self.gateway_engine.synth(text, **kwargs)
        self._sync_gateway_status()
        return result

    def synth_chunked(self, text, **kwargs):
        voice_id = kwargs.get('voice_id')
        if self._uses_user(voice_id):
            with self._user_slots:
                result = self.user_engine.synth_chunked(text, **kwargs)
            self.last_cache_status = 'user'
            self.last_cache_key = ''
            return result
        result = self.gateway_engine.synth_chunked(text, **kwargs)
        self._sync_gateway_status()
        return result

    def synth_stream(self, text, **kwargs):
        voice_id = kwargs.get('voice_id')
        if self._uses_user(voice_id):
            with self._user_slots:
                for chunk in self.user_engine.synth_stream(text, **kwargs):
                    self.last_cache_status = 'user'
                    self.last_cache_key = ''
                    yield chunk
            return
        for chunk in self.gateway_engine.synth_stream(text, **kwargs):
            self._sync_gateway_status()
            yield chunk

    def max_concurrent_generations(self, timeout=10.0):
        return self.gateway_engine.max_concurrent_generations(timeout)

    @staticmethod
    def history_item_id_from_error(error):
        return str(getattr(error, 'history_item_id', '') or '')

    def recover_history_audio(self, history_item_id, max_wait=8.0,
                              timeout=15.0):
        if hasattr(self.gateway_engine, 'recover_history_audio'):
            return self.gateway_engine.recover_history_audio(
                history_item_id, max_wait=max_wait, timeout=timeout)
        return None
