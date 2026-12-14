# -*- coding: utf-8 -*-
"""统一角色身份与缓存归属解析。

运行时、预读和战斗预排都通过本模块决定“这句话属于谁”，避免各条
链路各自维护一套优先级。
"""
from dataclasses import dataclass, field
import re

import cache_resolver


def _base_name(value):
    return (str(value or '').split(',')[0] or '').strip()


def is_placeholder_speaker(value):
    name = _base_name(value).casefold()
    return name in {'unknown', '???', '？？？'}


@dataclass(frozen=True)
class IdentityDecision:
    role_id: str = ''
    slot_id: str = ''
    voice_id: str = ''
    source: str = ''
    confidence: float = 0.0
    reason: str = ''
    cache_owner: str = ''
    alternatives: tuple = field(default_factory=tuple)

    @property
    def ok(self):
        return bool(self.role_id)


class IdentityResolver:
    """统一的身份优先级：

    明确说话人 > 唯一历史说话人 > 场景立绘绑定 > 高置信场景索引
    > 明确立绘 > 唯一历史立绘 > 通用立绘。
    """

    SCENE_CONFIDENCE_MIN = 0.70

    def __init__(self, catalog):
        self.catalog = catalog

    def exact_art_role(self, art_id):
        if not art_id:
            return None
        hit = self.catalog.resolve_art(art_id)
        if hit and hit.source != 'art_generic':
            return hit.role_id
        return None

    def generic_art_role(self, art_id):
        if not art_id:
            return None
        hit = self.catalog.resolve_art(art_id)
        return hit.role_id if hit else None

    def learned_role(self, name, learned_art_to_oid=None):
        text = str(name or '').strip()
        if not text:
            return None
        return (learned_art_to_oid or {}).get(_base_name(text))

    def resolve_name(self, name, learned_art_to_oid=None):
        """先按角色名/别名解析，再回退历史立绘式说话人绑定。"""
        text = str(name or '').strip()
        if not text:
            return None
        for candidate in (text, _base_name(text)):
            if not candidate:
                continue
            hit = self.catalog.resolve_speaker(candidate, allow_fallback=False)
            if hit:
                return hit.role_id
        learned = self.learned_role(text, learned_art_to_oid)
        if learned:
            return learned
        for candidate in (text, _base_name(text)):
            if not candidate:
                continue
            hit = self.catalog.resolve_speaker(candidate)
            if hit:
                return hit.role_id
        return None

    def resolve_exact_name(self, name, learned_art_to_oid=None):
        """只接受明确姓名/别名或已学习绑定，不提前使用性别兜底。"""
        text = str(name or '').strip()
        if not text:
            return None
        for candidate in (text, _base_name(text)):
            if not candidate:
                continue
            hit = self.catalog.resolve_speaker(
                candidate, allow_fallback=False)
            if hit:
                return hit.role_id
        return self.learned_role(text, learned_art_to_oid)

    def role_from_learned_speaker(self, name, learned_art_to_oid=None):
        return self.resolve_name(name, learned_art_to_oid)

    def cache_owner_for(self, role_id, art_id='', performance_tag=''):
        art_role = self.exact_art_role(art_id) if art_id else None
        owner_art = art_id if art_role and art_role == role_id else ''
        owner = cache_resolver.owner_for(owner_art, role_id)
        if performance_tag:
            base = cache_resolver.identity_for(owner_art, role_id)
            owner = base + '|persona:' + performance_tag
        return owner

    def _decision(self, role_id, source, confidence, reason, art_id='',
                  alternatives=()):
        if not role_id or role_id not in self.catalog.roles:
            return IdentityDecision(
                source=source,
                confidence=confidence,
                reason=reason,
                cache_owner=cache_resolver.owner_for(art_id, ''),
                alternatives=tuple(alternatives),
            )
        info = self.catalog.role(role_id)
        slot_id = info.get('cloud_slot') or ''
        voice_id = info.get('cloud_voice_id') or ''
        if not voice_id and slot_id:
            voice_id = self.catalog.slot(slot_id).get('voice_id') or ''
        return IdentityDecision(
            role_id=role_id,
            slot_id=slot_id,
            voice_id=voice_id,
            source=source,
            confidence=confidence,
            reason=reason,
            cache_owner=self.cache_owner_for(role_id, art_id),
            alternatives=tuple(alternatives),
        )

    def resolve(self, speaker='', art_id='', observed_speaker='',
                context_role_id='', context_source='',
                scene_speaker='', scene_role_id='', scene_confidence=0.0,
                learned_art_to_oid=None, allow_generic=True):
        """返回一个可追踪的身份决定。

        scene_role_id 只应在场景定位已达到可信阈值时传入。
        """
        alternatives = []
        placeholder_speaker = is_placeholder_speaker(speaker)
        if placeholder_speaker:
            # “？？？/unknown”只代表身份尚未揭晓，不能继承其他同名短句
            # 的历史说话人，否则“且慢。”之类的台词会串到无关角色。
            observed_speaker = ''

        role_id = self.resolve_exact_name(speaker, learned_art_to_oid)
        if role_id:
            return self._decision(
                role_id, 'speaker', 1.0, '明确说话人', art_id, alternatives)

        role_id = self.resolve_exact_name(
            observed_speaker, learned_art_to_oid)
        if role_id:
            return self._decision(
                role_id, 'observed_speaker', 0.95,
                '唯一历史说话人', art_id, alternatives)

        if context_role_id:
            alternatives.append(('context_role', context_role_id))
            if context_role_id in self.catalog.roles:
                return self._decision(
                    context_role_id, context_source or 'context_role', 0.92,
                    '当前场景立绘绑定', art_id, alternatives)

        if scene_confidence >= self.SCENE_CONFIDENCE_MIN:
            if scene_role_id:
                alternatives.append(('scene_index', scene_role_id))
                if scene_role_id in self.catalog.roles:
                    return self._decision(
                        scene_role_id, 'scene_index',
                        min(0.90, max(0.70, scene_confidence)),
                        '高置信场景索引', art_id, alternatives)
            role_id = self.resolve_name(scene_speaker, learned_art_to_oid)
            if role_id:
                return self._decision(
                    role_id, 'scene_speaker',
                    min(0.88, max(0.70, scene_confidence)),
                    '高置信场景说话人', art_id, alternatives)

        role_id = self.exact_art_role(art_id)
        if role_id:
            alternatives.append(('art_id', role_id))
            return self._decision(
                role_id, 'art_id', 0.86, '明确立绘身份', art_id, alternatives)

        role_id = self.learned_role(art_id, learned_art_to_oid)
        if role_id:
            alternatives.append(('learned_art', role_id))
            return self._decision(
                role_id, 'learned_art', 0.82,
                '唯一历史立绘绑定', art_id, alternatives)

        # 通用姓名兜底只能排在场景和明确立绘之后。否则“少女”
        # 这类泛称会压过 girl8_0 等明确立绘身份。
        role_id = self.resolve_name(speaker, learned_art_to_oid)
        if role_id:
            alternatives.append(('speaker_generic', role_id))
            return self._decision(
                role_id, 'speaker', 0.55,
                '通用说话人回退', art_id, alternatives)
        role_id = self.resolve_name(observed_speaker, learned_art_to_oid)
        if role_id:
            alternatives.append(('observed_generic', role_id))
            return self._decision(
                role_id, 'observed_speaker', 0.50,
                '通用历史说话人回退', art_id, alternatives)

        if allow_generic:
            role_id = self.generic_art_role(art_id)
            if role_id:
                return self._decision(
                    role_id, 'art_generic', 0.45,
                    '通用立绘回退', art_id, alternatives)

        return IdentityDecision(
            source='unresolved',
            reason='没有足够可信的身份线索',
            cache_owner=cache_resolver.owner_for(art_id, ''),
            alternatives=tuple(alternatives),
        )

    def role_for_any(self, name, learned_art_to_oid=None):
        return (self.exact_art_role(name)
                or self.resolve_name(name, learned_art_to_oid))

    @staticmethod
    def is_art_like(name):
        return bool(re.fullmatch(
            r'[a-z_][a-z0-9_]*', str(name or '').strip().lower()))

    @staticmethod
    def is_technical_scene_speaker(scene_speaker):
        """场景索引把立绘 ID 写进 spk 时，不应覆盖实际事件身份。"""
        return IdentityResolver.is_art_like(_base_name(scene_speaker))
