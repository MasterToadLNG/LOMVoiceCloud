# -*- coding: utf-8 -*-
"""Validate prefetch candidates against actual incoming dialogue."""
import re

import text_normalizer

def event_art(event):
    art = str((event or {}).get('art') or '')
    match = re.search(r'obj=([A-Za-z0-9_]+)', art)
    return match.group(1).lower() if match else ''


def dialogue_key(value):
    """Normalize dialogue for exact route confirmation.

    Whitespace and punctuation can differ between the scene index and the
    plugin event stream; the spoken text itself must still match exactly.
    """
    text = text_normalizer.simplify(str(value or '')).replace('\\n', ' ')
    text = re.sub(r'[\s，。！？!?；;：:、,.…—─]+', '', text)
    return text


def route_trusted(script, confidence, ambiguous=False):
    """Allow index-based prefetch for stable story routes only."""
    if ambiguous or float(confidence or 0.0) < 0.8:
        return False
    name = str(script or '').lower()
    return 'menu' not in name


def confirmed(candidate, actual_texts=None, candidate_art='',
              actual_events=None):
    key = dialogue_key(candidate)
    if not key:
        return False
    candidate_art = str(candidate_art or '').strip().lower()
    if actual_events is not None:
        for event in actual_events:
            if key != dialogue_key((event or {}).get('text')):
                continue
            actual_art = event_art(event)
            if (candidate_art and actual_art
                    and candidate_art != actual_art):
                continue
            return True
        return False
    return any(
        key == dialogue_key(actual)
        for actual in actual_texts or ())
