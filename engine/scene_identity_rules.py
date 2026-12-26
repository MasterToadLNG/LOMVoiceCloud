# -*- coding: utf-8 -*-
"""Resolve scene identity overrides, including script-scoped placeholders."""


PLACEHOLDER_SPEAKERS = frozenset(('unknown', '???', '？？？'))


def normalize_speaker(value):
    text = str(value or '').split(',', 1)[0].strip().casefold()
    return text.replace('？', '?')


def is_placeholder_speaker(value):
    return normalize_speaker(value) in PLACEHOLDER_SPEAKERS


def parse_override_data(data):
    """Return a dict keyed by exact scene and by script placeholder."""
    out = {}
    payload = data if isinstance(data, dict) else {}
    for row in payload.get('overrides') or ():
        if not isinstance(row, dict):
            continue
        script = str(row.get('script') or '').strip()
        try:
            index = int(row.get('index'))
        except (TypeError, ValueError):
            continue
        role_id = str(row.get('role_id') or '').strip()
        if script and index >= 0 and role_id:
            out[(script, index)] = dict(
                row, role_id=role_id, index=index)
    for row in payload.get('script_overrides') or ():
        if not isinstance(row, dict):
            continue
        script = str(row.get('script') or '').strip()
        role_id = str(row.get('role_id') or '').strip()
        if not script or not role_id:
            continue
        tokens = row.get('speakers') or ('unknown',)
        if isinstance(tokens, str):
            tokens = (tokens,)
        normalized = {
            normalize_speaker(token) for token in tokens if token
        }
        normalized.update(PLACEHOLDER_SPEAKERS)
        for token in normalized:
            out[('script', script, token)] = dict(
                row, role_id=role_id)
    return out


def find_override(overrides, script, index, speaker=''):
    """Return an exact override or a script override for a placeholder."""
    script = str(script or '').strip()
    if not script or not isinstance(overrides, dict):
        return None
    try:
        exact = overrides.get((script, int(index)))
    except (TypeError, ValueError):
        exact = None
    if exact:
        return dict(exact)
    if not is_placeholder_speaker(speaker):
        return None
    token = normalize_speaker(speaker)
    row = overrides.get(('script', script, token))
    if row:
        return dict(row)
    return None
