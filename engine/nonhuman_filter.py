# -*- coding: utf-8 -*-
"""动物/非人立绘的配音过滤。

这些台词仍正常显示，但不生成、预读或播放人类声线 TTS。
"""
import re


ANIMAL_ART_IDS = frozenset({
    'firebird1',   # 火闪电（鹤）
    'dog1',
    'monkey1',
    'parrot1',
    'pig1',
    'snake1',
    'special911',  # 夏灵犀 MOD：蛟龙
    'horse',
    'horse2',
    'forest_rage',
})

ANIMAL_ART_PREFIXES = (
    'hrscricket',       # 夏灵犀 MOD：蟋蟀角色族
    'hrs_cricket',
    'hrswulinggyoryong',
    'hrs_wl_gyoryong',
)

ANIMAL_SPEAKERS = frozenset({
    '火闪电',
})

_ART_SUFFIX = re.compile(r'_\d+$')


def _normalize(value):
    return str(value or '').strip().lower()


def is_animal_art(art_id=''):
    """按立绘对象 ID 判断动物立绘；牛头/马面等人类角色不在此列。"""
    raw = _normalize(art_id)
    if not raw:
        return False
    match = re.search(r'obj=([a-z_][a-z0-9_]*)', raw)
    if match:
        raw = match.group(1)
    base = _ART_SUFFIX.sub('', raw)
    return (
        raw in ANIMAL_ART_IDS
        or base in ANIMAL_ART_IDS
        or any(raw.startswith(prefix) for prefix in ANIMAL_ART_PREFIXES)
    )


def is_animal_speaker(speaker=''):
    """只匹配明确动物角色名，不使用“马、牛”等单字猜测。"""
    base = _normalize(str(speaker or '').split(',', 1)[0])
    return (base in ANIMAL_SPEAKERS
            or base in ANIMAL_ART_IDS
            or _ART_SUFFIX.sub('', base) in ANIMAL_ART_IDS)


def should_skip(art_id='', speaker=''):
    return is_animal_art(art_id) or is_animal_speaker(speaker)
