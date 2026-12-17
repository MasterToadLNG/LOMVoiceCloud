# -*- coding: utf-8 -*-
"""Shared synthesis-plan data shape for local and gateway planning."""
from dataclasses import dataclass


@dataclass(frozen=True)
class SynthesisPlan:
    oid: str
    info: dict
    voice_id: str
    style: str
    spec: dict
    instruction: str
    speech_text: str
    lookup_text: str
    settings: dict
    generation_tag: str
    prompt_policy_version: str
    cache_identity: str
    cache_key: str
    provider: str = 'gateway'
    performance_mode: str = ''
    remote: bool = False
    features: tuple = ()
    components: tuple = ()
    truncated: bool = False
    raw_length: int = 0
    portrait_override_id: str = ''
    playback_effect: dict | None = None
    platform_cache_status: str = ''
    platform_cache_key: str = ''
    platform_cache_bytes: int = 0
    platform_cache_duration: float = 0.0
    script_variant: str = 'zh-Hans'
    generation_ticket: str = ''
    content_scope: str = 'official'
    charge_policy: str = 'platform'
    cache_scope: str = 'official_shared'
    credit_cost: float = 0.0
    prefetch_allowed: bool = True
    generation_allowed: bool = True
    official_match_reason: str = ''
    classification_policy: str = ''
