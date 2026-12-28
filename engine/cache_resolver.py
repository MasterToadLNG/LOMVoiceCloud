# -*- coding: utf-8 -*-
"""音频缓存身份与兼容查找。

新缓存使用稳定身份：
    art:<立绘ID> 或 oid:<角色ID>
    + voice_id + 文本 + 立绘风格 + 生成参数指纹

旧缓存缺少生成参数指纹时不会被新流程复用，避免提示词或
voice_settings 变化后继续播放旧音频。
"""
import hashlib
import json
import re

from audio_bank import norm_text
from breeze_cloud import split_tts_chunks
import audio_quality

try:
    import performance_profiles as _performance_profiles
except ImportError:
    _performance_profiles = None

KEY_VERSION = 'v3'
_voice_notes = set()
_chunk_notes = set()
_generation_notes = set()


def performance_mode(oid):
    base = 'normal'
    tag = (_performance_profiles.tag_for(oid)
           if _performance_profiles else '')
    return base + (':' + tag if tag else '')


def identity_for(art_id='', oid=''):
    art_id = str(art_id or '').strip().lower()
    if art_id:
        return 'art:' + art_id
    if oid:
        return 'oid:' + str(oid)
    return ''


def owner_for(art_id='', oid=''):
    base = identity_for(art_id, oid)
    tag = (_performance_profiles.tag_for(oid)
           if _performance_profiles else '')
    return base + ('|persona:' + tag if tag else '')


def compatible_identities(identity):
    """Return safe art/oid aliases for context-free official lines."""
    value = str(identity or '').strip()
    if (not value
            or '|provider:user' in value
            or '|scope:mod' in value
            or '|portrait_override:' in value):
        return ()
    prefix = ''
    if value.startswith('oid:'):
        prefix = 'oid:'
    elif value.startswith('art:'):
        prefix = 'art:'
    if not prefix:
        return ()
    token, separator, suffix = value[len(prefix):].partition('|')
    token = token.strip()
    if not token:
        return ()
    alternate = ('art:' if prefix == 'oid:' else 'oid:') + token
    if separator:
        alternate += separator + suffix
    return (alternate,)


SHORT_STYLE_TAG = 'S1:short'


def cache_origin_label(origin):
    """Return the only two source labels users need to see."""
    origin = str(origin or '').strip().lower()
    if origin in ('local', 'local-only', 'unknown', 'legacy'):
        return '本地'
    return '云端'


def generation_tag(model_id='', language_code='', voice_settings=None,
                   instructions=''):
    """生成参数指纹：任一演出参数变化都不能复用旧音频。"""
    payload = {
        'model_id': str(model_id or ''),
        'language_code': str(language_code or ''),
        'voice_settings': voice_settings or {},
        'instructions': str(instructions or '').strip(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(',', ':'))
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]


def make_key(identity, voice_id, text, style='', generation_tag='',
             script_variant=''):
    style = style or ''
    if audio_quality.is_very_short_text(text) and SHORT_STYLE_TAG not in style:
        style = (style + '|' if style else '') + SHORT_STYLE_TAG
    parts = [
        KEY_VERSION, identity or '', voice_id or '',
        norm_text(text or ''), style, generation_tag or '',
    ]
    raw = '|'.join(parts)
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


def record_ok(hit, voice_id='', text='', chunk_version=0, label='',
              expected_performance='', expected_generation_tag='',
              expected_role_id=''):
    """校验音色、生成参数与分段策略。"""
    if not hit:
        return False
    rec = hit[1]
    actual_role = rec.get('oid') or ''
    if expected_role_id and actual_role and actual_role != expected_role_id:
        return False
    expected_text = re.sub(r'\s+', '', norm_text(str(text or '')))
    actual_text = re.sub(
        r'\s+', '', norm_text(str(rec.get('t') or '')))
    if expected_text and actual_text and expected_text != actual_text:
        return False
    if expected_generation_tag:
        actual_tag = rec.get('generation_tag') or ''
        if actual_tag != expected_generation_tag:
            note_key = (label or '角色', expected_generation_tag)
            if note_key not in _generation_notes:
                _generation_notes.add(note_key)
                print('  [缓存失效] %s 演出提示已更新，重新生成'
                      % (label or '角色'), flush=True)
            return False
    actual_perf = rec.get('performance_mode') or ''
    if expected_performance and actual_perf and actual_perf != expected_performance:
        return False
    ref = rec.get('ref') or ''
    if voice_id and ref and ref != voice_id:
        key = ('voice', voice_id, ref)
        if key not in _voice_notes:
            _voice_notes.add(key)
            print('  [缓存忽略] %s 音色已变更：缓存=%s，当前=%s'
                  % (label or '角色', ref, voice_id), flush=True)
        return False
    expected = len(split_tts_chunks(text))
    actual = int(rec.get('chunks') or 1)
    version = int(rec.get('chunk_pause_version') or 0)
    if actual != expected or (expected > 1 and version != chunk_version):
        key = ('chunk', expected, actual, version)
        if key not in _chunk_notes:
            _chunk_notes.add(key)
            print('  [缓存忽略] 分段策略已更新：当前=%d段/v%d，缓存=%d段/v%d'
                  % (expected, chunk_version, actual, version), flush=True)
        return False
    return True


def lookup(bank, identity, voice_id, speaker, aliases, text, style,
           chunk_version, allow_aliases=True, expected_performance='',
           allow_legacy=True, generation_tag='', role_id=''):
    """新键优先，旧 speaker 键兼容回退。返回 (path, record) 或 None。"""
    canonical = make_key(identity, voice_id, text, style,
                         generation_tag=generation_tag)
    hit = bank.get_key(canonical)
    if record_ok(hit, voice_id, text, chunk_version, speaker,
                 expected_performance, generation_tag, role_id):
        return hit
    if not allow_legacy:
        return None

    names = [speaker] if speaker else ['']
    if allow_aliases:
        for alias in aliases or []:
            if alias and alias not in names:
                names.append(alias)

    for name in names:
        hit = bank.get(name, text, style)
        if record_ok(hit, voice_id, text, chunk_version, speaker,
                                          expected_performance, generation_tag,
                                          role_id):
            return hit
    if speaker:
        hit = bank.find_by_text(text, speaker, style)
        if record_ok(hit, voice_id, text, chunk_version, speaker,
                                          expected_performance, generation_tag,
                                          role_id):
            return hit

    if style:
        for name in names:
            hit = bank.get(name, text, '')
            if record_ok(hit, voice_id, text, chunk_version, speaker,
                                          expected_performance, generation_tag,
                                          role_id):
                return hit
        if speaker:
            hit = bank.find_by_text(text, speaker, '')
            if record_ok(hit, voice_id, text, chunk_version, speaker,
                                          expected_performance, generation_tag,
                                          role_id):
                return hit
            hit = bank.find_loose(text, speaker, '')
            if record_ok(hit, voice_id, text, chunk_version, speaker,
                                          expected_performance, generation_tag,
                                          role_id):
                return hit
    elif speaker:
        hit = bank.find_loose(text, speaker, style)
        if record_ok(hit, voice_id, text, chunk_version, speaker,
                                          expected_performance, generation_tag,
                                          role_id):
            return hit
    return None
