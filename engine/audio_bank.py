# -*- coding: utf-8 -*-
"""音频库：预生成语音的索引与查询。

data/audio/
  cache.sqlite3    SQLite WAL 缓存索引
  manifest.jsonl   旧版清单，仅在首次迁移时导入
  xxxxxxxx.wav     按内容哈希命名，同一句永远同一个文件
"""
import hashlib
import os
import re
import threading

import cache_store
import runtime_paths

ROOT = str(runtime_paths.static_root())
AUDIO_DIR = str(runtime_paths.audio_dir())
MANIFEST = os.path.join(AUDIO_DIR, 'manifest.jsonl')


STRONG_EMOTIONS = ('愤怒', '悲伤', '恐惧', '激动')


def emotion_tag(emotion=None, intensity=0):
    """强情绪才返回标签，其余返回空串（保持旧缓存可命中）。"""
    if not emotion:
        return ''
    if emotion in STRONG_EMOTIONS and (intensity or 0) >= 3:
        return 'E:' + emotion
    return ''


def make_key(speaker, text, style=''):
    text = norm_text(text or '')
    raw = ('%s|%s' % (speaker or '', text))
    if style:
        raw += '|' + style
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


class AudioBank:
    def __init__(self):
        os.makedirs(AUDIO_DIR, exist_ok=True)
        self.store = cache_store.CacheStore()
        self._lock = threading.Lock()
        self._revision = -1
        self._record_map = {}

    def _all_records(self):
        revision = self.store.revision()
        with self._lock:
            if revision != self._revision:
                self._record_map = {
                    str(r.get('k')): r for r in self.store.all_records()
                    if r.get('k')
                }
                self._revision = revision
            return list(self._record_map.values())

    def reload(self):
        """兼容旧调用；SQLite 每次查询读取最新数据。"""
        return None

    def get_key(self, key):
        item = self.store.get(key)
        if not item:
            return None
        path = os.path.join(AUDIO_DIR, item['f'])
        if not os.path.exists(path):
            return None
        return path, item

    def get(self, speaker, text, style=''):
        return self.get_key(make_key(speaker, text, style))

    def remove(self, speaker, text, style=''):
        """删除某句的音频与索引（用于模型无法稳定生成的句子）。"""
        key = make_key(speaker, text, style)
        item = self.store.get(key, touch=False)
        if item:
            path = os.path.join(AUDIO_DIR, item['f'])
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
            self.store.delete(key)
            self._revision = -1
        return True

    def _rewrite_without(self, key):
        """兼容旧调用；插入时已由主键覆盖。"""
        self.store.delete(key)
        self._revision = -1

    def add_key(self, key, speaker, text, filename, dur, extra=None, style=''):
        rec = {'k': key, 'f': filename, 'spk': speaker or '',
               'dur': round(float(dur), 2), 't': (text or '')[:200],
               's': style}
        if extra:
            rec.update(extra)
        self.store.put(key, rec)
        self._revision = -1
        return key

    def add(self, speaker, text, filename, dur, extra=None, style=''):
        return self.add_key(make_key(speaker, text, style), speaker, text,
                            filename, dur, extra=extra, style=style)

    def find_by_text(self, text, speaker=None, style=''):
        """按台词找已生成的音频；给了 speaker 时优先同一角色。"""
        cands = []
        for rec in self._all_records():
            if rec.get('t') != text:
                continue
            if (rec.get('s') or '') != (style or ''):
                continue
            path = os.path.join(AUDIO_DIR, rec['f'])
            if not os.path.exists(path):
                continue
            cands.append((rec, path))
        if not cands:
            return None
        if speaker:
            for rec, path in cands:
                if (rec.get('spk') or '') == speaker:
                    return path, rec
            # 指定说话人时绝不回退到其他角色，避免串音。
            return None
        return cands[0][1], cands[0][0]

    def find_loose(self, text, speaker=None, style=None):
        """按宽松文本找缓存；指定 speaker/style 时只允许同角色、同情绪。"""
        key = loose_text(text)
        if not key:
            return None
        for rec in self._all_records():
            t = rec.get('t')
            if not t:
                continue
            if style is not None and (rec.get('s') or '') != style:
                continue
            if loose_text(t) != key:
                continue
            if speaker and (rec.get('spk') or '') != speaker:
                continue
            path = os.path.join(AUDIO_DIR, rec['f'])
            if not os.path.exists(path):
                continue
            return path, rec
        return None

    def all_records(self):
        return self._all_records()

    def delete_keys(self, keys):
        changed = self.store.delete_keys(keys)
        self._revision = -1
        return changed

    def export_manifest(self, path=None):
        return self.store.export_manifest(path)

def face_style(face=None):
    """立绘 -> 缓存标签。普通立绘返回空串（沿用旧缓存），其余一律带标签。"""
    f = (face or '').strip().lower()
    if not f or f == 'normal':
        return ''
    version = 'F5'
    return version + ':' + f

_conv = None


def norm_text(text):
    """繁体转简体：战斗数据用繁体、剧本用简体，统一后才能共用缓存。"""
    global _conv
    if not text:
        return text
    if _conv is None:
        try:
            from opencc import OpenCC
            _conv = OpenCC('t2s')
        except Exception:
            try:
                import zhconv
                _conv = zhconv
            except Exception:
                _conv = False
    try:
        if _conv is False:
            return text
        if hasattr(_conv, 'convert'):
            return _conv.convert(text, 'zh-cn') if _conv.__class__.__name__ == 'module' else _conv.convert(text)
    except Exception:
        return text
    return text


def readable_filename(speaker, text, key):
    """生成带说话人和台词的人工可读文件名，哈希仍保留用于去重。"""
    def clean(value, limit):
        value = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', str(value or ''))
        value = re.sub(r'\s+', ' ', value).strip(' ._')
        return (value[:limit].strip(' ._') or '未命名')

    who = clean(speaker, 20)
    line = clean(text, 48)
    suffix = re.sub(r'[^0-9a-zA-Z]', '', str(key or ''))[:8] or 'audio'
    readable = str(
        os.environ.get('HUOXIA_READABLE_AUDIO', '')).strip().lower()
    if runtime_paths.product_mode() and readable not in (
            '1', 'true', 'yes', 'on'):
        return 'voice_%s.wav' % suffix
    return '%s_%s_%s.wav' % (who, line, suffix)

def loose_text(text):
    """宽松归一：去标点/空白，只留字。用于跨标点差异的缓存匹配。"""
    t = norm_text(text or '')
    return ''.join(ch for ch in t if ch.isalnum())
