# -*- coding: utf-8 -*-
"""角色与音色槽位关系层。

约定：
- 角色表的 cloud_slot 是角色归属槽位的唯一来源
- voice_slots.members 和 assign 只是兼容视图，由角色表派生
- 本模块不负责 TTS、缓存或情绪
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class RelationshipIssue:
    code: str
    oid: str = ''
    slot_id: str = ''
    detail: str = ''


def slot_index(plan):
    return {s['id']: s for s in (plan or {}).get('slots', [])}


def members_for_slot(roles, slot_id):
    return [oid for oid, info in roles.items()
            if (info.get('cloud_slot') or '') == slot_id]


def apply_slot_voices(roles, plan):
    """按角色 cloud_slot 回写槽位当前 voice_id，不改变角色归属。"""
    slots = slot_index(plan)
    changed = []
    for oid, info in roles.items():
        sid = info.get('cloud_slot') or ''
        slot = slots.get(sid)
        if not slot:
            continue
        vid = slot.get('voice_id') or ''
        if not vid:
            continue
        if info.get('cloud_voice_id') != vid:
            info['cloud_voice_id'] = vid
            changed.append(oid)
    return changed


def apply_role_slots(roles, plan, assign):
    """把显式规划结果写入角色表，再派生 voice_id 和兼容视图。"""
    slots = slot_index(plan)
    for oid, sid in (assign or {}).items():
        if oid in roles and sid in slots:
            roles[oid]['cloud_slot'] = sid
    apply_slot_voices(roles, plan)
    rebuild_compat_views(roles, plan)


def rebuild_compat_views(roles, plan):
    """从角色表重建 members / assign；它们不是事实来源。"""
    slots = slot_index(plan)
    assign = {}
    for s in (plan or {}).get('slots', []):
        s['members'] = members_for_slot(roles, s['id'])
    for oid, info in roles.items():
        sid = info.get('cloud_slot') or ''
        if sid in slots:
            assign[oid] = sid
    if 'assign' in (plan or {}):
        plan['assign'] = assign
    plan.setdefault('stat', {})['characters'] = len(assign)
    plan['stat']['slots'] = len(slots)
    return plan


def validate(roles, plan):
    issues = []
    slots = slot_index(plan)
    seen_members = {}
    for oid, info in roles.items():
        sid = info.get('cloud_slot') or ''
        slot = slots.get(sid)
        if not slot:
            issues.append(RelationshipIssue('missing_slot', oid, sid))
            continue
        vid = info.get('cloud_voice_id') or ''
        if vid != (slot.get('voice_id') or ''):
            issues.append(RelationshipIssue(
                'voice_mismatch', oid, sid,
                '%s != %s' % (vid, slot.get('voice_id') or '')))
        if oid in seen_members:
            issues.append(RelationshipIssue(
                'multiple_membership', oid, sid,
                '%s / %s' % (seen_members[oid], sid)))
        seen_members[oid] = sid
    for s in (plan or {}).get('slots', []):
        expected = members_for_slot(roles, s['id'])
        actual = list(s.get('members') or [])
        if sorted(actual) != sorted(expected):
            issues.append(RelationshipIssue(
                'members_stale', slot_id=s['id'],
                detail='%d != %d' % (len(actual), len(expected))))
    assign = (plan or {}).get('assign') or {}
    for oid, info in roles.items():
        sid = info.get('cloud_slot') or ''
        if assign.get(oid) != sid:
            issues.append(RelationshipIssue(
                'assign_stale', oid, sid, str(assign.get(oid) or '')))
    return issues


def sync_cloud_voice_ids(plan, roles, name_to_voice):
    """只同步槽位 voice_id 和角色副本，不执行任何人物关系重绑定。"""
    changed, missing = [], []
    for s in (plan or {}).get('slots', []):
        real = name_to_voice.get(s.get('name') or '')
        if not real:
            missing.append(s.get('name') or s['id'])
            continue
        old = s.get('voice_id') or ''
        if old != real:
            changed.append((s['id'], s.get('name') or '', old, real))
            s['voice_id'] = real
    role_changed = apply_slot_voices(roles, plan)
    rebuild_compat_views(roles, plan)
    return changed, missing, role_changed
