# -*- coding: utf-8 -*-
"""战斗嘲讽/斗嘴台词过滤。

battle_plan.jsonl 中带 pool 字段的记录来自战斗嘴攻对话池：
NormalTalk、GoodTalk、BadTalk、StopTalk、TalkAttacked 等。
这些台词只跳过配音，不影响战斗本身和其他战斗对白。
"""
import io
import json
import os
import re

from audio_bank import norm_text


def normalize_text(text):
    t = re.sub(r'\{[^{}]*\}', '', text or '')
    t = re.sub(r'<[^<>]*>', '', t)
    t = re.sub(r'\s+', ' ', t).strip()
    try:
        return norm_text(t)
    except Exception:
        return t


def is_combat_scene(scene_name, art=''):
    return ('combat[' in str(art or '').lower()
            or str(scene_name or '').strip().lower() == 'combat')


def is_talk_record(record):
    return bool(str((record or {}).get('pool') or '').strip())


def load_combat_talk_texts(path):
    """读取所有带 pool 的战斗对话文本，建立稳定跳过索引。"""
    texts = set()
    if not path or not os.path.exists(path):
        return texts
    with io.open(path, encoding='utf-8', errors='ignore') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not is_talk_record(row):
                continue
            text = normalize_text(row.get('text'))
            if text:
                texts.add(text)
    return texts


def should_skip_combat_talk(scene_name, text, talk_texts, art=''):
    """仅战斗场景跳过嘴攻/斗嘴池台词，非战斗同名台词不受影响。"""
    if not is_combat_scene(scene_name, art):
        return False
    return normalize_text(text) in (talk_texts or set())
