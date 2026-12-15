# -*- coding: utf-8 -*-
"""Small UI localization layer for Simplified and Traditional Chinese."""
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / 'engine'
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import text_normalizer


DEFAULT_LANGUAGE = text_normalizer.ZH_HANS
LANGUAGE_LABELS = (
    ('简体中文', text_normalizer.ZH_HANS),
    ('繁體中文', text_normalizer.ZH_HANT),
)


def normalize_language(value, default=DEFAULT_LANGUAGE):
    return text_normalizer.normalize_variant(value, default=default)


def detect_language(config=None, environ=None):
    values = environ if environ is not None else {}
    configured = str(
        values.get('HUOXIA_UI_LANGUAGE')
        or (config or {}).get('ui_language')
        or '').strip()
    return normalize_language(configured, default=DEFAULT_LANGUAGE)


def language_label(language):
    normalized = normalize_language(language)
    for label, value in LANGUAGE_LABELS:
        if value == normalized:
            return label
    return LANGUAGE_LABELS[0][0]


def language_from_label(label):
    for value, language in LANGUAGE_LABELS:
        if str(label or '').strip() == value:
            return language
    return DEFAULT_LANGUAGE


def localize(text, language):
    if text is None:
        return text
    value = str(text)
    if normalize_language(language) == text_normalizer.ZH_HANT:
        return text_normalizer.traditionalize(value)
    return text_normalizer.simplify(value)


class LocalizedMessageBox:
    """Translate Tk message-box title/message at call boundaries."""

    def __init__(self, backend, language_provider):
        self._backend = backend
        self._language_provider = language_provider

    def __getattr__(self, name):
        function = getattr(self._backend, name)
        if not callable(function):
            return function

        def localized_call(title, message, *args, **kwargs):
            language = self._language_provider()
            return function(
                localize(title, language),
                localize(message, language),
                *args,
                **kwargs)

        return localized_call
