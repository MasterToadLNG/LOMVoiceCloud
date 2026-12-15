# -*- coding: utf-8 -*-
"""角色身份与音色的只读统一解析层。

职责：
- 建立 speaker / alias / art_id -> role 的索引
- 把角色解析为 voice slot 和 cloud voice id
- 暴露冲突信息，供自检使用

本模块不写任何数据文件。
"""
from dataclasses import dataclass
import io
import json
import os
import re
import unicodedata

import runtime_paths
try:
    import text_normalizer
except Exception:
    text_normalizer = None

ROOT = str(runtime_paths.static_root())
VOICE = str(runtime_paths.voice_dir())
OBJ_MAP = os.path.join(VOICE, 'obj_map.json')
SLOT_PLAN = os.path.join(VOICE, 'voice_slots.json')


def _norm(value):
    value = unicodedata.normalize('NFKC', str(value or '')).strip().lower()
    if text_normalizer is not None:
        value = text_normalizer.simplify(value)
    value = re.sub(r'[\s,，。.!！?？:：;；、]+$', '', value)
    return value


def _base(value):
    return re.split(r'[,，]', str(value or ''), 1)[0].strip()


def _looks_art_id(value):
    n = _norm(value)
    return bool(re.fullmatch(r'[a-z_][a-z0-9_]*', n))


@dataclass(frozen=True)
class VoiceResolution:
    role_id: str
    slot_id: str = ''
    voice_id: str = ''
    source: str = ''
    confidence: float = 1.0

    @property
    def oid(self):
        return self.role_id


class VoiceCatalog:
    def __init__(self, roles=None, slot_plan=None):
        self.slot_plan = slot_plan or {}
        self.slots = {s['id']: s for s in self.slot_plan.get('slots', [])}
        self.roles = {}
        for oid, info in (roles or {}).items():
            normalized = dict(info)
            slot = self.slots.get(normalized.get('cloud_slot') or '')
            if slot and slot.get('voice_id'):
                # 槽位 voice_id 是事实来源；角色上的副本只用于兼容旧工具。
                normalized['cloud_voice_id'] = slot['voice_id']
            self.roles[oid] = normalized
        self.by_id = {}
        self.speaker_index = {}
        self.alias_index = {}
        self.art_index = {}
        self.art_family_index = []
        self.alias_conflicts = {}
        self.art_conflicts = {}
        self._build()

    @classmethod
    def from_files(cls, obj_path=OBJ_MAP, slot_path=SLOT_PLAN):
        roles = json.load(io.open(obj_path, encoding='utf-8'))
        plan = json.load(io.open(slot_path, encoding='utf-8'))
        return cls(roles, plan)

    def _add(self, index, key, oid, conflicts):
        if not key:
            return
        old = index.get(key)
        if old and old != oid:
            conflicts.setdefault(key, {old}).add(oid)
            return
        index[key] = oid

    def _build(self):
        for oid, info in self.roles.items():
            self.by_id[oid] = oid
            self._add(self.art_index, _norm(oid), oid, self.art_conflicts)
            speaker = info.get('speaker') or ''
            if speaker:
                self._add(self.speaker_index, _norm(speaker), oid, self.alias_conflicts)
                self._add(self.speaker_index, _norm(_base(speaker)), oid,
                          self.alias_conflicts)
            for alias in info.get('aliases') or []:
                n = _norm(alias)
                if _looks_art_id(alias):
                    self._add(self.art_index, n, oid, self.art_conflicts)
                else:
                    self._add(self.alias_index, n, oid, self.alias_conflicts)
                    self._add(self.alias_index, _norm(_base(alias)), oid,
                              self.alias_conflicts)
            families = info.get('art_family') or []
            if isinstance(families, str):
                families = [families]
            for family in families:
                prefix = _norm(family)
                if prefix:
                    self.art_family_index.append((prefix, oid))

    def role(self, role_id):
        return self.roles.get(role_id) or {}

    def slot(self, slot_id):
        return self.slots.get(slot_id) or {}

    def slot_name(self, slot_id):
        return self.slot(slot_id).get('name') or slot_id or ''

    def aliases_for(self, role_id):
        info = self.role(role_id)
        out = []
        for value in [info.get('speaker')] + list(info.get('aliases') or []):
            if value and value not in out:
                out.append(value)
        return out

    def _resolution(self, role_id, source, confidence=1.0):
        if not role_id or role_id not in self.roles:
            return None
        info = self.role(role_id)
        return VoiceResolution(
            role_id=role_id,
            slot_id=info.get('cloud_slot') or '',
            voice_id=info.get('cloud_voice_id') or '',
            source=source,
            confidence=confidence,
        )

    def _art_variants(self, art_id):
        name = str(art_id or '').strip()
        n = _norm(name)
        out = [n]
        base = re.sub(r'_\d+$', '', n)
        if base != n:
            out.append(base)
        for value in (n, base):
            m = re.fullmatch(r'girl(\d+)', value or '')
            if m:
                out.append('girl_' + m.group(1))
        return [x for i, x in enumerate(out) if x and x not in out[:i]]


    FEMALE_KEYS = ('female', 'girl', 'woman', 'women', 'sister', 'mom', 'aunt',
                   'lady', 'maid', 'showgirl', 'wife', 'mother')
    MALE_KEYS = ('male', 'man', 'uncle', 'bandit', 'brute', 'guard', 'soldier',
                 'beggar', 'stranger', 'merchant', 'official')
    YOUNG_KEYS = ('girl', 'sister', 'young', 'showgirl', 'maid', 'boy', 'lad')
    # 场景索引使用立绘对象 ID，部分女弟子立绘没有 trainee_girl 前缀。
    # 其中 trainee421 在剧情事件中明确对应“峨嵋女弟子”。
    FEMALE_ART_IDS = ('trainee421',)

    GENERIC_SPEAKERS = ('妇人', '女子', '路人', '路人乙', '女路人', '男路人',
                        'women1', '路人甲')
    FEMALE_SECT_MARKERS = ('锦香', '峨眉', '峨嵋', '玄功', '女弟子', '师太')

    def _role_in_slot(self, slot_id):
        candidates = [oid for oid in sorted(self.roles)
                      if (self.roles[oid].get('cloud_slot') or '') == slot_id
                      and (self.slot(slot_id).get('voice_id') or '')]
        for oid in candidates:
            if (self.roles[oid].get('speaker') or '') in self.GENERIC_SPEAKERS:
                return oid
        return candidates[0] if candidates else None

    def _generic_for_art(self, art_id):
        """立绘 ID 认不出时，按名称前缀归到通用声线。"""
        n = _norm(art_id)
        if not n:
            return None
        if n.startswith('trainee'):
            female = (n.startswith('trainee_girl')
                      or n.startswith('traineegirl')
                      or n.startswith('trainee49')
                      or n.startswith('trainee23')
                      or n in self.FEMALE_ART_IDS)
            return self._role_in_slot(
                'disciple_f' if female else 'disciple_m')
        if n.startswith('player'):
            return self.alias_index.get(_norm('赵活')) or self.art_index.get('player')
        young = any(k in n for k in self.YOUNG_KEYS)
        if any(k in n for k in self.FEMALE_KEYS):
            return self._role_in_slot('crowd_f_young' if young else 'crowd_f_mid')
        if any(k in n for k in self.MALE_KEYS):
            return self._role_in_slot('crowd_m_young' if young else 'crowd_m_mid')
        return None

    def _generic_for_name(self, name):
        """认不出时按字面性别归到通用声线（中文或英文 ID 都支持）。"""
        text = _norm(name)
        low = text.lower()
        if '弟子' in text:
            female = any(marker in text for marker in self.FEMALE_SECT_MARKERS)
            return self._role_in_slot(
                'disciple_f' if female else 'disciple_m')
        if any(k in text for k in ('女', '娘', '妹', '婆', '姐', '妇')) \
                or any(k in low for k in self.FEMALE_KEYS):
            return self._role_in_slot('crowd_f_mid')
        if any(k in text for k in ('男', '汉', '爷', '翁', '叔', '僧', '道')) \
                or any(k in low for k in self.MALE_KEYS):
            return self._role_in_slot('crowd_m_mid')
        return None

    def resolve_art(self, art_id):
        if not art_id:
            return None
        art_norm = _norm(art_id)
        for prefix, oid in self.art_family_index:
            if (art_norm == prefix
                    or art_norm.startswith(prefix + '_')
                    or art_norm.startswith(prefix + '-')):
                return self._resolution(oid, 'art_family', 0.95)
        for candidate in self._art_variants(art_id):
            oid = self.art_index.get(candidate) or self.by_id.get(candidate)
            if oid:
                return self._resolution(oid, 'art_id')
        generic = self._generic_for_art(art_id)
        if generic:
            return self._resolution(generic, 'art_generic', 0.5)
        return None

    def resolve_speaker(self, name, allow_fallback=True):
        if not name:
            return None
        full = _norm(name)
        base = _norm(_base(name))
        for key in (full, base):
            oid = (self.speaker_index.get(key) or self.alias_index.get(key)
                   or self.art_index.get(key))
            if oid:
                return self._resolution(oid, 'speaker')
        if not allow_fallback:
            return None
        title_oid = None
        if '女侠' in str(name):
            title_oid = self.alias_index.get(_norm('女侠'))
        elif '少侠' in str(name):
            title_oid = self.alias_index.get(_norm('少侠'))
        if title_oid:
            return self._resolution(title_oid, 'title', 0.8)
        # 说话人字段有时直接写立绘 ID，先尝试 girl5 -> girl_5 这类
        # 立绘变体，避免把已能精确定位的角色误归为通用声线。
        for candidate in self._art_variants(name):
            oid = self.art_index.get(candidate) or self.by_id.get(candidate)
            if oid:
                return self._resolution(oid, 'art_id', 0.86)
        # 未注册的临时角色仍可能带有明确的性别/门派信息，例如
        # “峨嵋女弟子,”。按名称归入女/男通用声线，避免随后按
        # trainee421 这类不含性别信息的立绘 ID 错落到男弟子槽位。
        if _looks_art_id(name):
            generic = self._generic_for_art(name)
            source = 'art_generic'
            confidence = 0.5
        else:
            generic = self._generic_for_name(name)
            source = 'name_generic'
            confidence = 0.55
        if generic:
            return self._resolution(generic, source, confidence)
        return None

    def resolve_voice(self, speaker='', art_id='', scene_speaker=''):
        """稳定优先级：明确说话人 > 立绘对象 > 场景索引说话人。"""
        hit = self.resolve_speaker(speaker)
        if hit:
            return hit
        hit = self.resolve_art(art_id)
        if hit:
            return hit
        return self.resolve_speaker(scene_speaker)

    def conflicts(self):
        return {
            'alias': {k: sorted(v) for k, v in self.alias_conflicts.items()},
            'art': {k: sorted(v) for k, v in self.art_conflicts.items()},
        }

    def all_art_ids(self, role_id):
        info = self.role(role_id)
        values = [role_id] + list(info.get('aliases') or [])
        return [v for v in values if v and _looks_art_id(v)]


def load_catalog(obj_path=OBJ_MAP, slot_path=SLOT_PLAN):
    return VoiceCatalog.from_files(obj_path, slot_path)
