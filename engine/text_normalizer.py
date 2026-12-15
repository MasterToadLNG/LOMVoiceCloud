# -*- coding: utf-8 -*-
"""Shared Simplified/Traditional Chinese normalization.

Lookup and identity use Simplified Chinese as the canonical form. Speech
text keeps the script used by the running game so pronunciation-sensitive
glyph pairs are not altered before Breeze synthesis.
"""
from functools import lru_cache
import re


ZH_HANS = 'zh-Hans'
ZH_HANT = 'zh-Hant'
SCRIPT_VARIANTS = (ZH_HANS, ZH_HANT)

_converters = {}
_converter_error = None


def _converter(mode):
    global _converter_error
    if mode in _converters:
        return _converters[mode]
    if _converter_error:
        return None
    try:
        from opencc import OpenCC
        converter = OpenCC(mode)
        _converters[mode] = converter
        return converter
    except Exception as first_error:
        try:
            import zhconv
            converter = ('zhconv', zhconv)
            _converters[mode] = converter
            return converter
        except Exception:
            _converter_error = first_error
            return None


def _convert(text, mode, zhconv_language):
    value = str(text or '')
    if not value:
        return ''
    converter = _converter(mode)
    if converter is None:
        return value
    try:
        if isinstance(converter, tuple):
            return converter[1].convert(value, zhconv_language)
        return converter.convert(value)
    except Exception:
        return value


@lru_cache(maxsize=8192)
def simplify(text):
    """Traditional -> Simplified for matching and cache identity."""
    return _convert(text, 't2s', 'zh-cn')


@lru_cache(maxsize=8192)
def traditionalize(text):
    """Simplified -> Traditional without Taiwan-specific vocabulary changes."""
    return _convert(text, 's2t', 'zh-hant')


def script_variant(text):
    """Return zh-Hans or zh-Hant based on whether glyphs change under t2s."""
    value = str(text or '')
    if not value:
        return ZH_HANS
    if simplify(value) != value:
        return ZH_HANT
    return ZH_HANS


def normalize_variant(value, default=ZH_HANS):
    raw = str(value or '').strip().lower().replace('_', '-')
    if raw in ('zh-hant', 'zh-tw', 'zh-hk', 'traditional', 'hant'):
        return ZH_HANT
    if raw in ('zh-hans', 'zh-cn', 'zh-sg', 'simplified', 'hans'):
        return ZH_HANS
    return default


def strip_markup(text):
    value = re.sub(r'\{[^{}]*\}', '', str(text or ''))
    value = re.sub(r'<[^<>]*>', '', value)
    return re.sub(r'\s+', ' ', value).strip()


def lookup_text(text):
    """Canonical text used only for scene/index/identity matching."""
    return simplify(strip_markup(text))


def for_script(text, variant):
    if normalize_variant(variant) == ZH_HANT:
        return traditionalize(text)
    return simplify(text)


def name_key(value):
    """Stable Simplified key for speaker and personal-voice names."""
    return simplify(str(value or '').strip()).casefold()
