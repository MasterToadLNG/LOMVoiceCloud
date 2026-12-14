# -*- coding: utf-8 -*-
"""音色注册表：按名字解析音色，缺就现场生成（Voice Design）。"""
import io
import json
import os
import re
import time

import runtime_paths

ROOT = str(runtime_paths.static_root())
VOICE = str(runtime_paths.voice_dir())
OBJ_MAP = os.path.join(VOICE, 'obj_map.json')
NEUTRAL = '今日天气正好，且与你说说话。'

FEMALE = ('女', '姑娘', '少女', '小姐', '夫人', '娘', '婆', '姐', '妹', '姑', '嫂')
OLD = ('老', '翁', '婆婆', '年迈', '六旬', '七旬', '五旬')


_CACHE = {'data': None, 'ts': 0.0, 'mtime': 0.0}
_CATALOG_CACHE = {'sig': None, 'catalog': None}


def _load():
    """读取 obj_map.json；文件正被别的进程改写时重试，实在不行用上次的好数据。"""
    if not os.path.exists(OBJ_MAP):
        return {}
    mtime = os.path.getmtime(OBJ_MAP)
    if _CACHE['data'] is not None and mtime == _CACHE['mtime']:
        return _CACHE['data']
    last = None
    for attempt in range(6):
        try:
            with io.open(OBJ_MAP, encoding='utf-8') as f:
                data = json.load(f)
            _CACHE['data'] = data
            _CACHE['mtime'] = mtime
            return data
        except Exception as e:
            last = e
            time.sleep(0.05 * (attempt + 1))
    if _CACHE['data'] is not None:
        return _CACHE['data']
    raise last if last else RuntimeError('obj_map.json 读取失败')


def _save(data):
    tmp = OBJ_MAP + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OBJ_MAP)
    _CACHE['data'] = data
    try:
        _CACHE['mtime'] = os.path.getmtime(OBJ_MAP)
    except Exception:
        _CACHE['mtime'] = 0.0


def build_design(name, gender='', age='', desc=''):
    g = '女' if ('女' in gender or any(k in (desc or '') for k in FEMALE)) else '男'
    a = age or ('老年' if any(k in (desc or '') for k in OLD) else '中年')
    tone = {
        ('男', '老年'): '老年男声，声音苍老而缓',
        ('男', '中年'): '中年男声，声音厚实沉稳',
        ('男', '青年'): '青年男声，声音清朗',
        ('女', '老年'): '老年女声，声音温和',
        ('女', '中年'): '中年女声，声音温润',
        ('女', '青年'): '年轻女声，声音清亮',
    }.get((g, a), '中年男声，声音沉稳' if g == '男' else '中年女声，声音温润')
    parts = [tone]
    if desc:
        parts.append('性格气质：' + re.sub(r'\s+', ' ', desc)[:50])
    parts.append('说话自然，有起伏，不念稿')
    return '，'.join(parts)


def resolve(data, name):
    """兼容包装：统一委托给 voice_catalog。"""
    if not name:
        return None
    from voice_catalog import VoiceCatalog
    sig = (id(data), len(data))
    if _CATALOG_CACHE['sig'] != sig:
        _CATALOG_CACHE['catalog'] = VoiceCatalog(data, {})
        _CATALOG_CACHE['sig'] = sig
    catalog = _CATALOG_CACHE['catalog']
    hit = catalog.resolve_speaker(name) or catalog.resolve_art(name)
    return hit.role_id if hit else None


def ensure(name, engine=None, save=True):
    """保证某名字有可用参考音频，返回 (path, ref_text, entry)。

    缺失时现场生成（需要 engine）。
    """
    data = _load()
    oid = resolve(data, name)
    if oid is None:
        oid = 'auto_' + re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]', '_', name)[:24]
        data[oid] = {
            'speaker': name,
            'aliases': [name],
            'design': build_design(name),
            'prompt': NEUTRAL,
            'ref': 'vd_%s.wav' % oid,
            'ref_ready': False,
        }
        if save:
            _save(data)

    info = data[oid]
    path = os.path.join(VOICE, info.get('ref') or '')
    if not os.path.exists(path):
        if engine is None:
            return None, None, info
        t0 = time.time()
        arr = engine.synth(info.get('prompt') or NEUTRAL, instruction=info.get('design') or '')
        import soundfile as sf
        sf.write(path, arr, engine.sr, subtype='PCM_16')
        info['ref_ready'] = True
        if save:
            _save(data)
        print('  [新建音色] %s %s (%.1fs) %.2fs'
              % (name, info.get('age', ''), time.time() - t0, len(arr) / engine.sr), flush=True)
    return path, info.get('prompt') or NEUTRAL, info


def speaker_display(name, observed):
    """把名字换成插件实际写法（若已知）。"""
    oid = resolve(_load(), name)
    if oid and oid in observed:
        return observed[oid][0]
    if oid:
        disp = (_load().get(oid) or {}).get('speaker')
        for oid2, (spk2, n2) in observed.items():
            if (_load().get(oid2) or {}).get('speaker') == disp and spk2:
                return spk2
        if disp:
            return disp
    return name or ''


LONG_PROMPT = ('今日天气正好，正好与你说些旧事。这世上的事，说来话长，'
               '也不是三言两语能讲完的，你且坐下，慢慢听我讲。')

DEFAULT_PROMPT = '今日天气正好，且与你说说话。'


def ref_text_of(info, ref_path=None):
    """参考音频对应的文本。

    生成时若记录了 ref_text 就用它；否则按时长猜（长参考=长文本）。
    """
    t = (info or {}).get('ref_text')
    if t:
        return t
    if ref_path and os.path.exists(ref_path):
        try:
            import soundfile as sf
            data, sr = sf.read(ref_path)
            dur = len(data) / float(sr or 1)
            if dur >= 6.0:
                return LONG_PROMPT
        except Exception:
            pass
    return (info or {}).get('prompt') or DEFAULT_PROMPT
