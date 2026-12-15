# -*- coding: utf-8 -*-
"""从已观测台词学习缺失场景的只读预读索引。

scene_index 偶尔缺少完整的 D_/N_ 外部场景。这里只使用 lines.jsonl
已经真实观测到的顺序、说话人和立绘，不修改 scene_index 或剧情文本。
"""
import re


EXTERNAL_KEY_RE = re.compile(r'^([DN])_(.+)_(\d{3})$')


def _script_from_key(key, script_names):
    match = EXTERNAL_KEY_RE.match(str(key or ''))
    if not match:
        return None
    script = 'ch' + match.group(2).lower()
    return script if script in script_names else None


def _meta(event):
    art = str(event.get('art') or '')
    speaker = str(event.get('speaker') or '').strip()
    art_match = re.search(r'obj=([A-Za-z0-9_]+)', art)
    face_match = re.search(r'face=([^;\]]+)', art)
    return {
        'spk': speaker,
        'art': art_match.group(1) if art_match else '',
        'face': face_match.group(1).strip() if face_match else '',
    }


def build(events, texts, indexed_scripts, script_names, normalize=None):
    """返回 (by_script, faces, arts)；只补 scene_index 完全缺席的脚本。"""
    indexed_scripts = set(indexed_scripts or ())
    script_names = set(script_names or ())
    normalize = normalize or (lambda value: value)
    text_to_candidates = {}
    for key, value in (texts or {}).items():
        script = _script_from_key(key, script_names)
        if not script or script in indexed_scripts:
            continue
        text = normalize(re.sub(r'\s+', ' ', value or '').strip())
        if text:
            text_to_candidates.setdefault(text, []).append(
                (script, str(key)))

    runs = {}
    current_script = ''
    current_rows = []
    next_index = 0

    def flush():
        nonlocal current_script, current_rows
        if current_script and current_rows:
            runs.setdefault(current_script, []).append(current_rows)
        current_script = ''
        current_rows = []

    for event in events or ():
        text = normalize(
            re.sub(r'\s+', ' ', event.get('text') or '').strip())
        candidates = text_to_candidates.get(text) or []
        scripts = {script for script, _key in candidates}
        if current_script and current_script in scripts:
            script = current_script
        elif len(scripts) == 1:
            script = next(iter(scripts))
        else:
            flush()
            continue
        if script != current_script:
            flush()
            current_script = script
            next_index = 0
        key = next((key for candidate_script, key in candidates
                    if candidate_script == script), '')
        row = dict(_meta(event))
        row.update({'i': next_index, 't': text, 'k': key})
        current_rows.append(row)
        next_index += 1
    flush()

    by_script, faces, arts = {}, {}, {}
    for script, candidates in runs.items():
        best = max(candidates, key=len)
        rows = []
        for row in best:
            rows.append((int(row['i']), row['spk'], row['t']))
        rows.sort()
        last_index = rows[-1][0] if rows else -1
        faces[script] = [''] * (last_index + 1)
        arts[script] = [''] * (last_index + 1)
        for row in best:
            index = int(row['i'])
            faces[script][index] = row['face']
            arts[script][index] = row['art']
        by_script[script] = sorted(rows)
    return by_script, faces, arts
