# -*- coding: utf-8 -*-
"""Learn lookahead for Free/Character descriptions from observed events."""


def is_free_character(event):
    scene = str(event.get('scene') or '').strip().lower()
    speaker = str(event.get('speaker') or '').strip()
    art = str(event.get('art') or event.get('art_id') or '').lower()
    return (scene == 'free' and not speaker
            and ('obj=character' in art or art == 'character'))


_is_free_character = is_free_character


def build_next_map(events, normalize):
    """Return ``text -> following Free/Character texts`` for observed runs."""
    mapping = {}
    run = []

    def flush():
        if not run:
            return
        for index, text in enumerate(run):
            following = []
            for candidate in run[index + 1:]:
                if candidate not in following:
                    following.append(candidate)
            if following:
                mapping[text] = following[:6]
        run[:] = []

    for event in events or ():
        if not isinstance(event, dict):
            continue
        text = normalize(event.get('text') or '')
        if _is_free_character(event) and text:
            run.append(text)
        else:
            flush()
    flush()
    return mapping
