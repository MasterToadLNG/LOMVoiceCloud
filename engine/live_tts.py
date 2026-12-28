# -*- coding: utf-8 -*-
"""云端实时配音：边玩边生成，整句生成完即播放。

设计（刻意保持简单）：
  - 只走云端，不加载本地模型、不占显存
  - 先查本地缓存，命中直接播（不花钱）
  - 未命中：调云端合成，攒完整句后一次播放
  - 新台词出现就打断当前播放
  - 生成结果写入 data/audio，下次命中缓存

用法：
    python live_tts.py
    python live_tts.py --no-play     只生成不播（测速）
"""
import argparse
import glob
import io
import json
import os
import queue
import re
import sys
import threading
import time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import numpy as np
import soundfile as sf
import runtime_paths
import runtime_data
import privacy
import app_log
from audio_player import DEFAULT_OUTPUT_DEVICE, Player
import portrait_voice
import voice_catalog
import identity_resolver
import scene_locator
import scene_fallback
import scene_identity_rules
import free_prefetch
import free_interaction
import concurrency_policy
import prefetch_metrics
import prefetch_validation
import prefetch_policy
import branch_events
import thought_index
import cache_resolver
import runtime_cache
import planner_guard
try:
    import performance_profiles as _performance_profiles
except ImportError:
    _performance_profiles = None
import combat_filter
import nonhuman_filter
import audio_quality
import audio_effects
import text_normalizer
import credit_meter
import user_credit_meter
import console_style
import local_regenerate
import playback_speed
import playback_control
import single_instance
from gateway_engine import (
    GatewayEngine,
    changed_voice_slots,
    load_voice_state,
    manifest_voice_ids,
    save_voice_state,
)
from hybrid_engine import HybridEngine
import user_voice
from remote_planner import RemotePlanner

ROOT = str(runtime_paths.static_root())
DATA = str(runtime_paths.static_data_dir())
AUDIO = str(runtime_paths.audio_dir())
AUDIO_REGENERATED = str(runtime_paths.user_data_dir() / 'audio_regenerated')
LINES = str(runtime_paths.runtime_file('lines.jsonl'))
BATTLE_PLAN = str(runtime_paths.runtime_file('battle_plan.jsonl'))
BRANCH_EVENTS = (
    os.environ.get('HUOXIA_BRANCH_EVENTS')
    or str(runtime_paths.user_data_dir() / 'branch_events.jsonl'))
VOICE = str(runtime_paths.voice_dir())
FADE_MS = 12
MIN_AUDIO_SECONDS = 0.10
STALE_EVENT_SECONDS = 12.0
MAX_PREFETCH_WORKERS = 3
MAX_PREFETCH_LINES = prefetch_policy.PREFETCH_MAX_LINES
PREFETCH_TARGET_SECONDS = prefetch_policy.PREFETCH_TARGET_SECONDS
MAX_REALTIME_RETRY_WAIT = 8.0
MAX_PREFETCH_RETRY_WAIT = 35.0
PREFETCH_CONFIRM_LOOKAHEAD = 8
RECENT_EVENT_CONTEXT_MS = 10 * 60 * 1000
SCENE_IDENTITY_OVERRIDES = os.path.join(VOICE, 'scene_identity_overrides.json')

# 音色检查/漂移重试目前默认关闭，避免额外分析、重试和等待。
VOICE_CHECK_ENABLED = False
_REMOTE_PLAN_UNSET = object()


def prompt_override_id(plan):
    for component in plan.components:
        if component.kind.startswith('line_override:'):
            return component.kind.split(':', 1)[1]
    return ''


def profile_source(oid):
    if not _performance_profiles:
        return ''
    return (_performance_profiles.load().get(oid) or {}).get('source') or ''


def script_family(name):
    """去掉最后一段编号：S8300_01_01 -> S8300_01。"""
    return scene_locator.script_family(name)


def load_scene_identity_overrides(path=None):
    if path is None:
        data = runtime_data.get('scene_identity_overrides')
        if isinstance(data, dict):
            return _parse_scene_identity_overrides(data)
    path = path or SCENE_IDENTITY_OVERRIDES
    try:
        with io.open(path, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    return _parse_scene_identity_overrides(data)


def _parse_scene_identity_overrides(data):
    return scene_identity_rules.parse_override_data(data)


def scene_identity_override(overrides, script, index, speaker=''):
    return scene_identity_rules.find_override(
        overrides, script, index, speaker=speaker)


def clean_text(text):
    t = re.sub(r'\{[^{}]*\}', '', text or '')
    t = re.sub(r'<[^<>]*>', '', t)
    t = re.sub(r'\s+', ' ', t).strip()
    try:
        from audio_bank import norm_text
        t = norm_text(t)
    except Exception:
        pass
    return t


def clean_speech_text(text):
    """Remove game markup but keep the script variant for Breeze synthesis."""
    t = re.sub(r'\{[^{}]*\}', '', text or '')
    t = re.sub(r'<[^<>]*>', '', t)
    return re.sub(r'\s+', ' ', t).strip()


def role_from_learned_speaker(catalog, learned_art_to_oid, name):
    """先把说话人当普通角色名解析，再把立绘式 ID 回退到历史绑定。

    战斗事件里偶尔会直接把立绘 ID 写进 speaker，例如 girl4；该 ID
    和某张通用立绘同名时不能直接按立绘静态映射，否则会把龙湘配成
    上官萤。优先使用 lines.jsonl 中唯一观察到的“立绘 ID -> 角色”关系。
    """
    return identity_resolver.IdentityResolver(catalog).role_from_learned_speaker(
        name, learned_art_to_oid)


def exact_art_role(catalog, art_id):
    """只返回明确注册的立绘身份，不使用按前缀猜测的通用声线。"""
    return identity_resolver.IdentityResolver(catalog).exact_art_role(art_id)


def role_hint_for_event(catalog, learned_art_to_oid, speaker='', art_id=''):
    """用实际说话人或明确立绘给重复短句提供身份线索。"""
    return identity_resolver.IdentityResolver(catalog).resolve(
        speaker=speaker,
        art_id=art_id,
        learned_art_to_oid=learned_art_to_oid,
        allow_generic=False,
    ).role_id or None


def prefetch_bound_art_role(local_art_oid='', observed_art_oid='', text=''):
    """预读优先使用当前场景或全局唯一的实际立绘归属。"""
    if local_art_oid:
        return local_art_oid
    return observed_art_oid or ''


def remember_recent_event(events, event_time, text, max_age_ms=RECENT_EVENT_CONTEXT_MS,
                          limit=12):
    """Maintain the bounded actual-event context used for scene recovery."""
    text = clean_text(text)
    if not text:
        return list(events or [])[-limit:]
    try:
        event_time = int(event_time or 0)
    except (TypeError, ValueError):
        event_time = 0
    current = (event_time, text)
    result = list(events or [])
    if result and result[-1][0] == event_time:
        result[-1] = current
    elif (not result or not result[-1][0] or not event_time
          or event_time - result[-1][0] > max_age_ms):
        result = [current]
    else:
        result.append(current)
    return result[-max(1, int(limit)):]


def remember_recent_event_context(
        events, event_time, text, speaker='', art_id='', scene='',
        max_age_ms=RECENT_EVENT_CONTEXT_MS, limit=12):
    """Keep compact context for server-side session and Free learning."""
    text = clean_text(text)
    if not text:
        return list(events or [])[-limit:]
    try:
        event_time = int(event_time or 0)
    except (TypeError, ValueError):
        event_time = 0
    current = {
        't': event_time,
        'text': text,
        'speaker': str(speaker or '').strip(),
        'art_id': str(art_id or '').strip(),
        'scene': str(scene or '').strip(),
    }
    result = list(events or [])
    if result and result[-1].get('t') == event_time:
        result[-1] = current
    elif (not result or not result[-1].get('t') or not event_time
          or event_time - result[-1].get('t', 0) > max_age_ms):
        result = [current]
    else:
        result.append(current)
    return result[-max(1, int(limit)):]


def scene_location_from_session(payload):
    """Convert a server session location into the local value object."""
    if not isinstance(payload, dict) or not payload.get('script'):
        return None
    try:
        return scene_locator.SceneLocation(
            script=str(payload.get('script') or ''),
            index=int(payload.get('index') or 0),
            key=str(payload.get('key') or ''),
            speaker=str(payload.get('speaker') or ''),
            text=str(payload.get('text') or ''),
            confidence=float(payload.get('confidence') or 0.0),
            source=str(payload.get('source') or ''),
            ambiguous=bool(payload.get('ambiguous')),
            safe_lookahead=max(
                0, int(payload.get('safe_lookahead') or 0)),
        )
    except (TypeError, ValueError):
        return None


def resolved_scene_context(script, line_index):
    """Return only a context confirmed for the current line."""
    value = str(script or '').strip()
    try:
        index = int(line_index)
    except (TypeError, ValueError):
        index = -1
    if not value or index < 0:
        return '', -1
    return value, index


def scene_text_canonical(text):
    """Normalize a line for safe scene-lookup text comparison."""
    return scene_locator.SceneLocator._canonical_text(text)


def scene_text_matches_event(cleaned, scene_text):
    """Only reuse scene-index text when it is the same normalized line."""
    left = scene_text_canonical(cleaned)
    right = scene_text_canonical(scene_text)
    return bool(left and right and left == right)


def scene_lookup_text(cleaned, scene_text):
    """Never let a mismatched scene candidate replace the actual event text."""
    return (
        str(scene_text or '')
        if scene_text_matches_event(cleaned, scene_text)
        else str(cleaned or '')
    )


def plan_credit_source(plan, user_voice=False):
    """Describe whether a render event was platform, MOD credits or user."""
    if user_voice:
        return 'user'
    return (
        'mod'
        if str(getattr(plan, 'content_scope', '') or '') == 'mod'
        else 'platform')


def apply_remote_plan_identity(plan, oid, info, cache_spk, obj):
    """Adopt a server-authoritative role when HRS offscreen text says narration."""
    remote_oid = str(getattr(plan, 'oid', '') or '').strip()
    if (not getattr(plan, 'remote', False)
            or not remote_oid
            or remote_oid == str(oid or '').strip()):
        return oid, info, cache_spk
    updated = dict((obj or {}).get(remote_oid) or {})
    updated.update(getattr(plan, 'info', {}) or {})
    return (
        remote_oid,
        updated or info,
        str(updated.get('speaker') or cache_spk or ''),
    )


def current_line_content_tag(plan):
    """Return the visible content marker used by console and UI logs."""
    return (
        '[mod] '
        if str(getattr(plan, 'content_scope', '') or '') == 'mod'
        else ''
    )


def branch_prefetch_job(row, seq, obj, generation):
    """Normalize one server branch head into a prefetch job or ``None``."""
    if not isinstance(row, dict):
        return None
    target_script = str(
        row.get('branch_target_script') or row.get('script') or '')
    if not target_script:
        return None
    try:
        target_index = int(row.get('index'))
    except (TypeError, ValueError):
        return None
    text = str(row.get('text') or '')
    art_id = str(row.get('art_id') or '')
    speaker = (
        str(row.get('speaker') or '')
        or str(row.get('scene_speaker') or ''))
    if (not text or audio_quality.is_punctuation_only(text)
            or nonhuman_filter.should_skip(art_id, speaker)):
        return None
    oid = str(row.get('oid') or '')
    info = obj.get(oid) or {}
    voice_id = (
        str(row.get('voice_id') or '')
        or info.get('cloud_voice_id') or '')
    if not oid or not voice_id:
        return None
    return (
        seq,
        target_script,
        target_index,
        speaker,
        text,
        oid,
        voice_id,
        str(row.get('face') or ''),
        str(row.get('prev_spk') or ''),
        str(row.get('prev_text') or ''),
        art_id,
        generation,
        0,
    )


def battle_prefetch_job(row, seq, speaker, text, oid, voice_id,
                        prev_speaker='', prev_text='', generation=0, attempt=0):
    """Build a battle prefetch job using the worker's 13-field contract."""
    try:
        line_index = int(row.get('seq'))
    except (AttributeError, TypeError, ValueError):
        line_index = -1
    return (
        seq,
        '__battle__',
        line_index,
        str(speaker or ''),
        str(text or ''),
        str(oid or ''),
        str(voice_id or ''),
        '',
        str(prev_speaker or ''),
        str(prev_text or ''),
        '',
        generation,
        attempt,
    )


def branch_budget_allows(used, estimate, budget):
    """Return whether another estimated branch-head generation fits."""
    budget = max(0.0, float(budget or 0.0))
    if budget <= 0:
        return True
    return float(used or 0.0) + max(0.0, float(estimate or 0.0)) <= (
        budget + 1e-9)


def server_prefetch_candidates(remote_plan):
    """Return authoritative server candidates, or ``None`` when unavailable."""
    if not isinstance(remote_plan, dict) or not remote_plan.get('available'):
        return None
    candidates = remote_plan.get('candidates')
    if not isinstance(candidates, list):
        return None
    result = {}
    for row in candidates:
        if not isinstance(row, dict) or row.get('index') is None:
            continue
        try:
            index = int(row.get('index'))
        except (TypeError, ValueError):
            continue
        result[index] = row
    return result


def merge_prefetch_sequence_rows(seqs, remote_by_index):
    """Merge authoritative server candidates into the local sparse row view."""
    rows = list(seqs or ())
    known_indices = {int(row[0]) for row in rows}
    for candidate_index, candidate in (remote_by_index or {}).items():
        index = int(candidate_index)
        if index in known_indices:
            continue
        rows.append((
            index,
            str(candidate.get('speaker') or ''),
            str(candidate.get('text') or ''),
        ))
        known_indices.add(index)
    rows.sort(key=lambda row: int(row[0]))
    return rows


def localize_prefetch_plan(remote_plan, script_variant):
    """Fill variant text when talking to a server predating prefetch v7."""
    if (not isinstance(remote_plan, dict)
            or text_normalizer.normalize_variant(script_variant)
            != text_normalizer.ZH_HANT
            or text_normalizer.normalize_variant(
                remote_plan.get('script_variant'), '')
            == text_normalizer.ZH_HANT):
        return remote_plan
    for key in ('candidates', 'branch_heads', 'selection_heads'):
        for row in remote_plan.get(key) or ():
            if not isinstance(row, dict):
                continue
            for field in ('text', 'prev_text'):
                if row.get(field):
                    row[field] = text_normalizer.traditionalize(
                        row.get(field) or '')
    remote_plan['script_variant'] = text_normalizer.ZH_HANT
    return remote_plan


def playback_effect_for_plan(plan, role_profiles, line_profiles, oid,
                             inner_thought=False, art_id='',
                             portrait_profiles=None, large_text=False,
                             scene_profiles=None, script='', line_index=-1):
    """Prefer the server-resolved effect profile; fall back for local plans."""
    remote = getattr(plan, 'playback_effect', None)
    if remote is not None:
        return remote or None
    return audio_effects.resolve_playback_profile(
        role_profiles, line_profiles, oid,
        inner_thought=inner_thought,
        art_id=art_id,
        portrait_profiles=portrait_profiles,
        large_text=large_text,
        scene_profiles=scene_profiles,
        script=script,
        line_index=line_index)


def should_skip_stale_event(lag, has_usable_audio, grace_active=False):
    """过期事件只有在没有可播放缓存且已过宽限期时才跳过。"""
    return (float(lag) > STALE_EVENT_SECONDS
            and not bool(has_usable_audio)
            and not bool(grace_active))


def prefetch_status_label(is_user_voice, gateway_cache_hit):
    """Clearly distinguish background prefetch output from realtime TTS."""
    if is_user_voice:
        return '用户预读'
    return '预读缓存' if gateway_cache_hit else '预读生成'


def prefetch_transition_action(changed_scene, rewound, branch_jump):
    """Keep compatible tasks for same-script branch jumps."""
    if changed_scene or rewound:
        return 'clear'
    return 'prune'


def compatible_planned_cached(bank, plan, validate):
    """Find an official remote-plan cache entry, including context aliases."""
    hit = bank.get_key(plan.cache_key)
    if validate(hit):
        return hit
    if str(getattr(plan, 'content_scope', '') or '') != 'official':
        return None
    primary_key = cache_resolver.make_key(
        plan.cache_identity,
        plan.voice_id,
        plan.lookup_text,
        plan.style,
        generation_tag=plan.generation_tag,
    )
    if plan.cache_key != primary_key:
        return None
    for identity in cache_resolver.compatible_identities(
            plan.cache_identity):
        compatible_key = cache_resolver.make_key(
            identity,
            plan.voice_id,
            plan.lookup_text,
            plan.style,
            generation_tag=plan.generation_tag,
        )
        compatible = bank.get_key(compatible_key)
        if validate(compatible):
            return compatible
    return None


def unique_scene_spots_for_role(spots, role_id, catalog, learned_art_to_oid):
    """筛出与事件身份一致、且只指向一个剧本的候选位置。"""
    resolver = identity_resolver.IdentityResolver(catalog)
    if not role_id:
        return []
    matches = []
    scripts = set()
    for spot in spots or []:
        scene_oid = resolver.role_from_learned_speaker(
            spot.get('spk') or '', learned_art_to_oid)
        if scene_oid == role_id:
            matches.append(spot)
            scripts.add(spot.get('s') or '')
    return matches if len(scripts) == 1 else []


def emotion_label(emotion='', intensity=None):
    if not emotion:
        return '[情绪=-]'
    return '[情绪=%s/%s]' % (emotion, intensity if intensity else '-')


def face_label(style=''):
    if style and ':' in style:
        return '[立绘=%s]' % style.split(':', 1)[1]
    return '[立绘=正常]'


def last_jsonl_offset(path, chunk_size=1024 * 1024):
    """返回文件最后一条非空记录的起始偏移；读取失败时返回文件末尾。"""
    try:
        size = os.path.getsize(path)
        if size <= 0:
            return 0
        with open(path, 'rb') as f:
            start = max(0, size - chunk_size)
            f.seek(start)
            data = f.read()
        stripped = data.rstrip(b'\r\n')
        if not stripped:
            return size
        nl = stripped.rfind(b'\n')
        return start + (nl + 1 if nl >= 0 else 0)
    except Exception:
        return os.path.getsize(path) if os.path.exists(path) else 0


def peek_future_events(raw_parts, start, limit=None):
    """Read the next complete events from the current JSONL batch."""
    limit = PREFETCH_CONFIRM_LOOKAHEAD if limit is None else int(limit)
    result = []
    for raw in raw_parts[start:]:
        if len(result) >= limit:
            break
        try:
            if isinstance(raw, bytes):
                raw = raw.decode('utf-8', 'ignore')
            event = json.loads(raw)
        except Exception:
            continue
        text = clean_text(event.get('text') or '')
        if text and not audio_quality.is_punctuation_only(text):
            result.append(event)
    return result


def peek_future_event_texts(raw_parts, start, limit=None):
    """Read the next complete event texts from the current JSONL batch."""
    return [
        clean_text(event.get('text') or '')
        for event in peek_future_events(raw_parts, start, limit=limit)
    ]


def fade(arr, ms, sr):
    n = int(sr * ms / 1000)
    if n <= 1 or len(arr) < 2 * n:
        return arr
    arr = arr.copy()
    arr[:n] *= np.linspace(0, 1, n, dtype=np.float32)
    arr[-n:] *= np.linspace(1, 0, n, dtype=np.float32)
    return arr


def main():
    app_log.install_exception_hooks('live_tts')
    app_log.event('live_tts', 'process_start', pid=os.getpid())
    runtime_paths.ensure_runtime_layout()
    user_credit_meter.clear_status()
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-play', action='store_true', help='只生成不播放')
    ap.add_argument('--no-color', action='store_true',
                    help='关闭终端台词高亮')
    ap.add_argument('--verbose', action='store_true',
                    help='打印心跳等诊断信息')
    ap.add_argument('--prefetch', type=int, default=3,
                    help='当前场景最少预读几句（0=关闭，默认 3）')
    ap.add_argument('--prefetch-max', type=int, default=MAX_PREFETCH_LINES,
                    help='短句较多时最多预读几句（默认 6）')
    ap.add_argument('--prefetch-seconds', type=float,
                    default=PREFETCH_TARGET_SECONDS,
                    help='目标提前覆盖的待播放秒数（默认 20）')
    ap.add_argument('--prefetch-workers', type=int, default=2,
                    help='并行预读线程数（默认 2）')
    ap.add_argument('--prefetch-branches', type=int, default=1,
                    help='最多预读几个分支目标（默认 1，分支预读固定启用）')
    ap.add_argument('--prefetch-branch-lines', type=int, default=1,
                    help='每个分支目标预读的前几句（默认 1）')
    ap.add_argument('--prefetch-branch-tail-lines', type=int, default=4,
                    help='在剧本最后几句开始检查分支（默认 4）')
    ap.add_argument('--prefetch-branch-budget', type=float, default=30.0,
                    help='仅分支头部预读的预估积分上限，'
                         '不含普通预读和实时生成（默认 30）')
    ap.add_argument(
        '--allow-mod-prefetch', action='store_true',
        default=runtime_paths.mod_prefetch_enabled(),
        help='明确允许为已适配的 MOD 后台预读；会消耗用户 MOD credits')
    ap.add_argument('--tts-concurrency', type=int, default=0,
                    help='云端总并发上限（0=自动读取账号权益）')
    ap.add_argument('--no-start-last', action='store_true',
                    help='启动时不读取最后一句，只监听之后的新台词')
    ap.add_argument('--output-device', default=DEFAULT_OUTPUT_DEVICE,
                    help='播放输出设备名称（默认 SteelSeries Sonar - Media）')
    args = ap.parse_args()
    instance_handle = single_instance.acquire()
    if instance_handle is None:
        print('[启动] 已有配音进程正在运行，本次退出。', flush=True)
        return
    args.prefetch_max = max(args.prefetch, int(args.prefetch_max or 0))
    args.prefetch_seconds = max(0.0, float(args.prefetch_seconds or 0))
    args.prefetch_branches = max(
        1, min(4, int(args.prefetch_branches or 1)))
    args.prefetch_branch_lines = max(
        1, min(3, int(args.prefetch_branch_lines or 1)))
    args.prefetch_branch_tail_lines = max(
        1, min(8, int(args.prefetch_branch_tail_lines or 4)))
    args.prefetch_branch_budget = max(
        1.0, float(args.prefetch_branch_budget or 30.0))
    color_enabled = console_style.supports_color() and not args.no_color
    ui_mode = os.environ.get('HUOXIA_UI_MODE') == '1'
    highlight_state = '开启（UI）' if ui_mode else (
        '开启' if color_enabled else '关闭')
    print('[日志] 当前台词高亮：%s' % highlight_state, flush=True)

    from audio_bank import AudioBank, readable_filename
    from breeze_cloud import (CloudEngine, split_tts_chunks, CHUNK_PAUSE_VERSION,
                              voice_settings_for,
                              is_transient_cloud_error, cloud_retry_delay,
                              cloud_error_summary)
    import render_log

    try:
        gateway_eng = GatewayEngine.from_runtime()
    except Exception as e:
        print('[启动失败] 云端网关不可用：%s'
              % privacy.redact_gateway_text(
                  str(e)[:100],
                  product_mode=runtime_paths.product_mode()),
              flush=True)
        return 2

    if gateway_eng is not None:
        print('[启动] 使用%s（跳过本地 Breeze 同步）'
              % privacy.gateway_runtime_label(
                  gateway_eng.base_url,
                  product_mode=runtime_paths.product_mode()),
              flush=True)
        eng = gateway_eng
        app_log.event(
            'live_tts', 'gateway_ready',
            provider='gateway', manifest_version=(
                gateway_eng.manifest or {}).get('version') or '')
    else:
        # 开发直连模式只读取现有映射；音色维护由私有工具和产品网关负责。
        print('[启动] 直连模式使用现有本地声线映射', flush=True)
        eng = CloudEngine()

    requested_concurrency = max(0, int(args.tts_concurrency))
    meter = credit_meter.SessionMeter()
    user_meter = None
    user_engine = None

    def print_credit_generation(usage):
        snapshot = meter.snapshot()
        print('[积分估算] 本句 %.2f（%d units） | %s'
              % (usage.get('credits', 0.0), usage.get('units', 0),
                 credit_meter.format_snapshot(snapshot)),
              flush=True)

    def print_user_credit_generation(usage):
        if user_meter is None:
            return
        snapshot = user_meter.snapshot()
        print('  [用户积分] 本句估算 %.2f（%d units） | %s'
              % (usage.get('credits', 0.0), usage.get('units', 0),
                 user_credit_meter.format_snapshot(snapshot)),
              flush=True)

    user_balance_refresh_lock = threading.Lock()
    user_balance_refresh_state = {
        'last_attempt': 0.0,
        'closing': False,
    }

    def refresh_user_balance(force=False, quiet=True, wait=False):
        if user_meter is None or user_engine is None:
            return
        if user_balance_refresh_state['closing'] and not force:
            return
        now = time.time()
        if not force and now - user_balance_refresh_state['last_attempt'] < 20.0:
            return
        if not user_balance_refresh_lock.acquire(blocking=bool(wait)):
            return
        try:
            user_balance_refresh_state['last_attempt'] = time.time()
            payload = user_engine.client.account.balance(timeout=6.0)
            value = user_meter.update_balance(payload)
            user_meter.write_status(active=True)
            if not quiet:
                print('[用户积分] Breeze 余额：%.2f' % value, flush=True)
        except Exception as exc:
            user_meter.record_balance_error(str(exc))
            user_meter.write_status(active=True)
            if not quiet:
                print('[用户积分] 余额查询失败，本次继续使用本地估算：%s'
                      % str(exc)[:100], flush=True)
        finally:
            user_balance_refresh_lock.release()

    def refresh_user_balance_async():
        threading.Thread(
            target=refresh_user_balance,
            kwargs={'force': False, 'quiet': True},
            daemon=True).start()

    account_limit = 0
    try:
        account_limit = eng.max_concurrent_generations(timeout=10.0)
    except Exception as e:
        print('[并发] 读取账号权益失败，使用保守默认值：%s' % str(e)[:90],
              flush=True)
    concurrency = concurrency_policy.build_plan(
        account_limit=account_limit,
        requested=requested_concurrency,
        prefetch_enabled=args.prefetch > 0,
        prefetch_workers=args.prefetch_workers,
        max_prefetch_workers=MAX_PREFETCH_WORKERS,
    )
    tts_concurrency = concurrency.total
    if account_limit and requested_concurrency:
        print('[并发] 账号上限 %d，手动限制为 %d 路'
              % (account_limit, tts_concurrency), flush=True)
    elif account_limit:
        if concurrency.reserved:
            print('[并发] 账号上限 %d，本程序使用 %d 路，保留 %d 路'
                  % (account_limit, tts_concurrency, concurrency.reserved),
                  flush=True)
        else:
            print('[并发] 账号上限 %d，本程序使用全部 %d 路'
                  % (account_limit, tts_concurrency), flush=True)
    if args.prefetch > 0 and concurrency.prefetch < 1:
        print('[并发] 账号并发不足以同时保留实时与预读，本次关闭预读',
              flush=True)
        args.prefetch = 0
    realtime_slots = threading.Semaphore(concurrency.realtime)
    prefetch_slots = threading.Semaphore(max(1, concurrency.prefetch))
    print('[并发] 云端总计最多 %d 路：实时 1 + 预读 %d；预读线程上限 %d'
          % (concurrency.total, concurrency.prefetch,
             concurrency.worker_threads),
          flush=True)

    remote_manifest = (gateway_eng.manifest
                       if gateway_eng is not None else {})
    runtime_data.set_manifest(remote_manifest)
    if (remote_manifest.get('obj_map')
            and remote_manifest.get('voice_slots', {}).get('slots')):
        obj = remote_manifest['obj_map']
        slot_plan = remote_manifest['voice_slots']
        print('[启动] 已加载云端声线关系：版本 %s'
              % (remote_manifest.get('version') or 'unknown'), flush=True)
    else:
        if runtime_paths.product_mode():
            print('[启动失败] 无法从网关加载服务端声线关系，'
                  '请检查网络或邀请码。', flush=True)
            return 2
        obj = json.load(io.open(
            os.path.join(VOICE, 'obj_map.json'), encoding='utf-8'))
        slot_plan = json.load(io.open(
            os.path.join(VOICE, 'voice_slots.json'), encoding='utf-8'))
        if gateway_eng is not None:
            print('[启动] 云端声线清单不可用，临时使用本地映射', flush=True)

    if gateway_eng is not None:
        try:
            current_voice_ids = manifest_voice_ids(remote_manifest)
            previous_state = load_voice_state()
            previous_voice_ids = previous_state.get('voice_ids') or {}
            changes = changed_voice_slots(
                previous_voice_ids, current_voice_ids)
            if changes:
                # 新 voice_id 会生成新的缓存身份，旧文件不会被误命中。
                print('[声线同步] %d 个槽位 voice_id 变化，将使用新的缓存身份'
                      % len(changes), flush=True)
            save_voice_state(
                current_voice_ids,
                version=remote_manifest.get('version') or '')
        except Exception as exc:
            print('[声线同步] 本地缓存清理失败：%s' % str(exc)[:100],
                  flush=True)
    catalog = voice_catalog.VoiceCatalog(obj, slot_plan)
    identity = identity_resolver.IdentityResolver(catalog)
    user_voice_matches = {}
    user_voice_fingerprint = ''
    config = runtime_paths.load_config()
    if (gateway_eng is not None
            and bool(config.get('use_user_voice'))):
        user_key = user_voice.load_api_key()
        voice_state = user_voice.load_state()
        state_fingerprint = str(
            voice_state.get('account_fingerprint') or '')
        matches = voice_state.get('matches') or {}
        if (user_key and state_fingerprint
                and state_fingerprint == user_voice.account_fingerprint(
                    user_key) and matches):
            user_engine = CloudEngine(api_key=user_key, verbose=False)
            user_voice_ids = {
                str(item.get('voice_id') or '')
                for item in matches.values()
                if isinstance(item, dict) and item.get('voice_id')
            }
            eng = HybridEngine(eng, user_engine, user_voice_ids)
            user_voice_matches = matches
            user_voice_fingerprint = state_fingerprint
            print('[用户音色] 已启用 %d 个同名角色，使用用户 Breeze 账号计费'
                  % len(matches), flush=True)
            match_names = [
                str(item.get('voice_name') or item.get('speaker') or oid)
                for oid, item in matches.items()
                if isinstance(item, dict)
            ]
            if match_names:
                preview = '、'.join(match_names[:8])
                if len(match_names) > 8:
                    preview += '……'
                print('[用户音色] 已加载：%s' % preview, flush=True)
            user_meter = user_credit_meter.UserCreditMeter()
            user_meter.write_status(active=True)
            try:
                initial_balance = user_meter.update_balance(
                    user_engine.client.account.balance(timeout=8.0))
                user_balance_refresh_state['last_attempt'] = time.time()
                user_meter.write_status(active=True)
                print('[用户积分] 本次会话起始 Breeze 余额：%.2f'
                      % initial_balance, flush=True)
            except Exception as exc:
                user_meter.record_balance_error(str(exc))
                user_meter.write_status(active=True)
                print('[用户积分] 余额查询失败，本次仅统计本地估算：%s'
                      % str(exc)[:100], flush=True)
        else:
            print('[用户音色] 已启用但未找到有效的个人音色扫描结果，'
                  '继续使用在线声线', flush=True)
    local_planner = None
    if gateway_eng is None or not runtime_paths.product_mode():
        from synthesis_planner import SynthesisPlanner
        local_planner = SynthesisPlanner(
            eng, identity, user_voice_matches,
            user_account_fingerprint=user_voice_fingerprint)
    if gateway_eng is not None:
        planner = RemotePlanner(
            gateway_eng,
            local_planner,
            user_voice_matches=user_voice_matches,
            user_account_fingerprint=user_voice_fingerprint,
            strict=runtime_paths.product_mode(),
            allow_mod_prefetch=bool(args.allow_mod_prefetch))
    else:
        planner = local_planner
    slot_names = {s['id']: s.get('name') or s['id'] for s in slot_plan.get('slots', [])}

    def build_plan_safe(context, *args, **kwargs):
        """A transient planning failure must never terminate the voice process."""
        return planner_guard.build(
            planner, context, *args,
            error_formatter=cloud_error_summary, **kwargs)

    def role_from_speaker(name):
        return identity.resolve_name(name)

    def role_from_art(art_id):
        """严格匹配：不用按前缀猜的通用声线，避免压过已观察到的真实角色。"""
        return identity.exact_art_role(art_id)

    def role_from_any(name):
        return identity.role_for_any(name)

    portrait_logged = set()
    effect_profiles = audio_effects.load_profiles()
    line_effect_profiles = audio_effects.load_line_profiles()
    portrait_effect_profiles = audio_effects.load_portrait_profiles()
    scene_effect_profiles = audio_effects.load_scene_profiles()
    bank = AudioBank()
    combat_talk_texts = combat_filter.load_combat_talk_texts(BATTLE_PLAN)

    def voice_tag(info):
        info = info or {}
        slot = info.get('cloud_slot') or ''
        source = slot_names.get(slot) or info.get('speaker') or '未绑定'
        return '[声线=%s/%s]' % (source, slot or '?')

    def portrait_source(art_id, match=None):
        if match:
            return match
        meta = portrait_voice.explain(art_id, obj)
        if meta and str(meta.get('method') or '').startswith('manual'):
            return meta
        return None

    def log_portrait_voice(art_id, info, match=None):
        if not art_id or art_id in portrait_logged:
            return
        meta = match or (info or {}).get('portrait_match')
        if not meta:
            return
        portrait_logged.add(art_id)
        source_oid = meta.get('source_oid') or meta.get('target_oid') or ''
        source_info = obj.get(source_oid) or info or {}
        distance = meta.get('distance')
        try:
            distance_text = '%.3f' % float(distance)
        except Exception:
            distance_text = '-'
        print('  [立绘声线] %s -> %s(%s) 距离=%s %s'
              % (art_id, source_info.get('speaker') or source_oid, source_oid,
                 distance_text, voice_tag(source_info)), flush=True)

    def find_cached(speaker, text, style='', oid_hint=None,
                    allow_aliases=True, identity=None, generation_tag='',
                    voice_id=''):
        """新稳定键优先，旧 speaker 键兼容回退。"""
        info = obj.get(oid_hint) or {}
        oid = oid_hint
        if not oid:
            oid = role_from_any((speaker or '').split(',')[0]) or role_from_any(speaker)
            info = obj.get(oid) or {}
        owner = identity or cache_resolver.owner_for('', oid)
        aliases = catalog.aliases_for(oid) if oid else []
        return cache_resolver.lookup(
            bank, owner, voice_id or info.get('cloud_voice_id') or '',
            speaker, aliases,
            text, style, CHUNK_PAUSE_VERSION, allow_aliases=allow_aliases,
            expected_performance=cache_resolver.performance_mode(oid),
            allow_legacy=(not bool(
                _performance_profiles.tag_for(oid)
                if _performance_profiles else '')
                          and not audio_quality.is_very_short_text(text)),
            generation_tag=generation_tag, role_id=oid or '')

    def planned_record_ok(hit, plan, label=''):
        if not hit:
            return False
        return cache_resolver.record_ok(
            hit, plan.voice_id, plan.lookup_text,
            CHUNK_PAUSE_VERSION, label,
            plan.performance_mode,
            plan.generation_tag, plan.oid)

    def find_planned_cached(plan, speaker, allow_aliases=True):
        if getattr(plan, 'remote', False):
            return compatible_planned_cached(
                bank,
                plan,
                lambda hit: planned_record_ok(hit, plan, speaker),
            )
        return find_cached(
            speaker, plan.lookup_text, plan.style, plan.oid,
            allow_aliases=allow_aliases,
            identity=plan.cache_identity,
            generation_tag=plan.generation_tag,
            voice_id=plan.voice_id)

    # ---------- 预读：剧本索引 + 后台生成 ----------
    by_text = {}
    by_pfx = {}
    state = {'script': '', 'idx': -1, 'seq': 0,
             'last_event_speaker': '', 'last_event_text': '',
             'script_variant': text_normalizer.ZH_HANS,
             'pf_selection_pending': {},
             'selection_event_seen': {},
             'recent_selection': {},
             'pf_pending': set(), 'pf_generation': 0, 'in_combat': False,
             'pf_window': set(),
             'combat_skip_texts': combat_talk_texts,
             'event_art_to_oid': {},
             'scene_art_to_oid': {},
             'free_next': {},
             'free_job_seq': 0,
             'pf_deferred': {},
             'text_flags': {},
             'thought_spots': set(),
             'recent_events': [],
             'recent_event_contexts': [],
             'session_free_bootstrap_sent': False,
             'scene_identity_overrides': load_scene_identity_overrides()}
    branch_event_watcher = branch_events.BranchEventWatcher(BRANCH_EVENTS)
    pf_metrics = prefetch_metrics.PrefetchMetrics()
    pf_q = queue.PriorityQueue()
    pf_enqueue_lock = threading.Lock()
    pf_enqueue_counter = {'n': 0}
    pf_stop = threading.Event()
    recent_audio = runtime_cache.BoundedLRU(
        int(os.environ.get('HUOXIA_RECENT_AUDIO_LIMIT', '256')))
    generation_claims = {}
    generation_claims_lock = threading.Lock()

    def enqueue_prefetch(job):
        """离当前句越近越先执行，避免后文抢在近处台词之前。"""
        script = job[1]
        line_idx = job[2]
        priority = prefetch_policy.queue_priority(
            script, line_idx, state.get('script'), state.get('idx', -1))
        with pf_enqueue_lock:
            pf_enqueue_counter['n'] += 1
            order = pf_enqueue_counter['n']
        pf_q.put((priority, order, job))

    def claim_generation(key):
        runtime_cache.prune_completed_claims(
            generation_claims, generation_claims_lock, ttl=30.0)
        now = time.time()
        with generation_claims_lock:
            claim = generation_claims.get(key)
            if claim and claim['event'].is_set():
                if claim.get('error') is not None:
                    generation_claims.pop(key, None)
                    claim = None
                elif now - claim.get('finished_at', now) > 30.0:
                    generation_claims.pop(key, None)
                    claim = None
            if claim is None:
                claim = {
                    'event': threading.Event(),
                    'result': None,
                    'error': None,
                    'cache_status': '',
                    'owner': True,
                    'finished_at': 0.0,
                }
                generation_claims[key] = claim
                return claim, True
            return claim, False

    def finish_generation(claim, result=None, error=None, cache_status=None):
        if not claim or not claim.get('owner'):
            return
        claim['result'] = result
        claim['error'] = error
        if cache_status is not None:
            claim['cache_status'] = str(cache_status or '')
        claim['finished_at'] = time.time()
        claim['event'].set()

    if args.prefetch > 0:
        try:
            texts = {}
            with runtime_paths.open_static_text('game_text.tsv') as f:
                for line in f:
                    p2 = line.rstrip('\n').split('\t')
                    if len(p2) == 2:
                        texts[p2[0]] = p2[1].replace('\\n', ' ')
            idx_data = runtime_paths.load_static_json(
                'scene_index.json')['keys']
            by_script = {}
            text_flags = {}
            for k, spots in idx_data.items():
                raw_text = texts.get(k, '')
                t = clean_text(raw_text)
                if not t:
                    continue
                flags = {
                    'small_text': audio_effects.has_small_text_tag(raw_text),
                    'large_text': audio_effects.has_large_text_tag(raw_text),
                }
                by_text.setdefault(t, []).extend(spots)
                for n in (8, 6, 4):
                    by_pfx.setdefault(t[:n], []).extend(spots)
                for sp in spots:
                    by_script.setdefault(sp['s'], []).append((sp['i'], sp['spk'], t))
                    text_flags[(sp['s'], sp['i'])] = flags
            for v in by_script.values():
                v.sort()
            state['thought_spots'].update(
                thought_index.collect_thought_spots(
                    texts, idx_data, by_text, clean_text))
            # 学插件实际写法：索引里是「赵活」，事件里是「赵活,{title}」
            obs = {}
            cnt = {}
            event_spk_by_text = {}
            event_art_to_oid = {}
            event_rows = []
            try:
                for line in io.open(LINES, encoding='utf-8', errors='ignore'):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        eo = json.loads(line)
                    except Exception:
                        continue
                    event_rows.append(eo)
                    sp_ev = (eo.get('speaker') or '').strip()
                    if not sp_ev:
                        continue
                    event_text = clean_text(eo.get('text'))
                    if event_text:
                        c = event_spk_by_text.setdefault(event_text, {})
                        c[sp_ev] = c.get(sp_ev, 0) + 1
                    base = text_normalizer.simplify(
                        (sp_ev.split(',')[0] or '').strip())
                    am = re.search(r'obj=([A-Za-z0-9_]+)', eo.get('art') or '')
                    if am:
                        art_key = am.group(1)
                        oid_ev = role_from_speaker(sp_ev) or role_from_speaker(base)
                        if oid_ev:
                            c_art = event_art_to_oid.setdefault(art_key, {})
                            c_art[oid_ev] = c_art.get(oid_ev, 0) + 1
                    pair = (sp_ev, cnt.get(sp_ev, 0) + 1)
                    cnt[sp_ev] = pair[1]
                    if base not in obs or pair[1] > obs[base][1]:
                        obs[base] = pair
            except Exception:
                pass
            state['recent_events'] = [
                (eo.get('t') or 0, clean_text(eo.get('text') or ''))
                for eo in event_rows[-12:]
                if clean_text(eo.get('text') or '')
            ]
            state['recent_event_contexts'] = [
                {
                    't': event_time,
                    'text': event_text,
                    'speaker': '',
                    'art_id': '',
                    'scene': '',
                }
                for event_time, event_text in state['recent_events']
            ]
            state['observed'] = {k: v[0] for k, v in obs.items()}
            # 一两字的短句会在不同角色间重复，不能按出现次数猜说话人。
            # 仅保留全局唯一映射；重复文本交给当前场景的立绘绑定判断。
            state['event_spk_by_text'] = {
                event_text: next(iter(counter))
                for event_text, counter in event_spk_by_text.items()
                if len(counter) == 1
            }
            state['event_art_to_oid'] = {
                art_key: next(iter(counter))
                for art_key, counter in event_art_to_oid.items()
                if len(counter) == 1
            }
            state['free_next'] = free_prefetch.build_next_map(
                event_rows, clean_text)
            script_names = {
                os.path.splitext(os.path.basename(path))[0].lower()
                for path in glob.glob(os.path.join(DATA, 'game_scripts', '*.lua'))
            }
            fallback_scripts, fallback_faces, fallback_arts = (
                scene_fallback.build(
                    event_rows, texts, set(by_script), script_names,
                    normalize=clean_text))
            for script, rows in fallback_scripts.items():
                by_script[script] = rows
                for line_index, line_speaker, line_text in rows:
                    text_flags[(script, line_index)] = {
                        'small_text': audio_effects.has_small_text_tag(
                            line_text),
                        'large_text': audio_effects.has_large_text_tag(
                            line_text),
                    }
                    spot = {
                        's': script,
                        'i': line_index,
                        'spk': line_speaker,
                    }
                    by_text.setdefault(line_text, []).append(spot)
                    for prefix_len in (8, 6, 4):
                        by_pfx.setdefault(
                            line_text[:prefix_len], []).append(spot)
            if fallback_scripts:
                print('  运行时补全缺失场景索引：%d 个剧本'
                      % len(fallback_scripts), flush=True)
            # 再建一份「角色ID -> 插件写法」，用于索引里存的是 ID 的情况
            by_oid = {}
            for base_name, (sp_ev, n) in obs.items():
                oid_x = role_from_speaker(base_name) or role_from_speaker(sp_ev)
                if oid_x and (oid_x not in by_oid or n > by_oid[oid_x][1]):
                    by_oid[oid_x] = (sp_ev, n)
            state['observed_oid'] = {k: v[0] for k, v in by_oid.items()}

            # 角色 -> 该角色所有可能出现的说话人写法（索引名 + 事件写法）
            alias_map = {}
            for script, rows2 in by_script.items():
                for _i2, spk2, _t2 in rows2:
                    oid2 = role_from_speaker(spk2)
                    if oid2:
                        alias_map.setdefault(oid2, set()).add(spk2)
            for base_name, (sp_ev, _n) in obs.items():
                oid2 = role_from_speaker(base_name)
                if oid2:
                    alias_map.setdefault(oid2, set()).add(sp_ev)
            for oid2, (sp_ev, _n) in by_oid.items():
                alias_map.setdefault(oid2, set()).add(sp_ev)
            state['aliases'] = {k: sorted(v) for k, v in alias_map.items()}
            # 立绘索引：预读时也能用上立绘情绪
            fp = runtime_paths.static_asset_file('face_index.json')
            if fp.exists():
                try:
                    state['faces'] = runtime_paths.load_static_json(
                        'face_index.json')
                    print('  立绘索引已加载（%d 个剧本）' % len(state['faces']), flush=True)
                except Exception as e:
                    print('  立绘索引加载失败：%s' % str(e)[:50], flush=True)
            ap = runtime_paths.static_asset_file('art_index.json')
            if ap.exists():
                try:
                    state['arts'] = runtime_paths.load_static_json(
                        'art_index.json')
                    print('  角色立绘索引已加载（%d 个剧本）' % len(state['arts']), flush=True)
                except Exception as e:
                    print('  角色立绘索引加载失败：%s' % str(e)[:50], flush=True)
            for script, values in fallback_faces.items():
                target = state.setdefault('faces', {}).setdefault(script, [])
                if len(target) < len(values):
                    target.extend([''] * (len(values) - len(target)))
                for index, value in enumerate(values):
                    if not target[index]:
                        target[index] = value
            for script, values in fallback_arts.items():
                target = state.setdefault('arts', {}).setdefault(script, [])
                if len(target) < len(values):
                    target.extend([''] * (len(values) - len(target)))
                for index, value in enumerate(values):
                    if not target[index]:
                        target[index] = value
            state['by_script'] = by_script
            state['text_flags'] = text_flags
            state['by_text'] = by_text
            state['by_pfx'] = by_pfx
            print('预读已启用：至少 %d 句，最多 %d 句，目标提前 %.0f 秒'
                  % (args.prefetch, args.prefetch_max,
                     args.prefetch_seconds), flush=True)
        except Exception as e:
            print('预读索引加载失败（关闭预读）：%s' % str(e)[:60], flush=True)
            args.prefetch = 0

    if not state.get('thought_spots'):
        try:
            texts = {}
            with runtime_paths.open_static_text('game_text.tsv') as f:
                for line in f:
                    p2 = line.rstrip('\n').split('\t')
                    if len(p2) == 2:
                        texts[p2[0]] = p2[1].replace('\\n', ' ')
            idx_data = runtime_paths.load_static_json(
                'scene_index.json')['keys']
            by_text_all = {}
            for key, spots in idx_data.items():
                text = clean_text(texts.get(key, ''))
                if not text:
                    continue
                by_text_all.setdefault(text, []).extend(spots)
            state['thought_spots'].update(
                thought_index.collect_thought_spots(
                    texts, idx_data, by_text_all, clean_text))
        except Exception as e:
            print('内心独白索引加载失败：%s' % str(e)[:60], flush=True)
    print('  内心独白索引已加载（%d 个位置）'
          % len(state.get('thought_spots') or []), flush=True)

    locator = scene_locator.SceneLocator(
        state.get('by_script') or {},
        state.get('by_text') or {},
        state.get('by_pfx') or {},
    )

    pf_threads = []
    pf_worker_lock = threading.Lock()
    pf_state = {
        'active': 0,
        'branch_credits_used': 0.0,
        'branch_budget_noted': False,
        'route_lock_logged': set(),
    }
    if args.prefetch_branches > 0:
        print(
            '[分支预读] 已启用：最多 %d 个目标 × %d 句，'
            '分支预算 %s（普通预读和实时生成另计）'
            % (args.prefetch_branches, args.prefetch_branch_lines,
               ('%.2f credits' % args.prefetch_branch_budget)
               if args.prefetch_branch_budget > 0 else '不限'),
            flush=True)
    # 预读不能无限扩线程：过多音色检查/合成线程会抢占实时播放线程，
    # 导致缓存命中后也要等待数秒才出声。
    pf_max_workers = max(1, concurrency.worker_threads)

    def ensure_prefetch_workers(target):
        target = max(1, min(int(target), pf_max_workers))
        with pf_worker_lock:
            alive = [t for t in pf_threads if t.is_alive()]
            pf_threads[:] = alive
            while len(pf_threads) < target:
                t = threading.Thread(target=prefetch_worker, daemon=True)
                t.start()
                pf_threads.append(t)

    def selection_job_key(job):
        return (job[0], job[1], job[2])

    def selection_meta_for(job):
        return (state.get('pf_selection_pending') or {}).get(
            selection_job_key(job))

    def finish_selection_meta(
            job, outcome, credits=0.0, reason=''):
        meta = (state.get('pf_selection_pending') or {}).pop(
            selection_job_key(job), None)
        if not meta:
            return None
        if outcome == 'completed':
            pf_metrics.record_selection_completed(credits)
        elif outcome == 'canceled':
            pf_metrics.record_selection_canceled(credits)
        elif outcome == 'failed':
            pf_metrics.record_selection_failed()
        else:
            pf_metrics.record_selection_skipped(reason or outcome)
        return meta

    def ensure_after_added(added):
        if not added:
            return
        with pf_worker_lock:
            alive_count = len([t for t in pf_threads if t.is_alive()])
            active_count = pf_state['active']
        needed = min(
            pf_max_workers,
            max(1, args.prefetch_workers,
                len(state.get('pf_pending') or [])))
        if active_count >= alive_count:
            needed = max(
                needed, min(pf_max_workers, alive_count + 2))
        ensure_prefetch_workers(needed)
        print(
            '  （预读排队 %d 句，工作线程 %d，执行中 %d）'
            % (added, len(pf_threads), pf_state['active']),
            flush=True)

    def enqueue_branch_rows(rows, seq, source_script,
                            selection_meta=None):
        added = 0
        for branch_row in rows or ():
            branch_job = branch_prefetch_job(
                branch_row, seq, obj, state['pf_generation'])
            if branch_job is None:
                if selection_meta:
                    pf_metrics.record_selection_skipped('invalid_target')
                continue
            (branch_seq, target_script, target_index, branch_spk,
             branch_text, branch_oid, branch_vid, branch_face,
             branch_prev_spk, branch_prev_text, branch_art,
             branch_generation, branch_attempt) = branch_job
            branch_key = (seq, target_script, target_index)
            if branch_key in state['pf_pending']:
                if selection_meta:
                    pf_metrics.record_selection_skipped(
                        'already_pending')
                continue
            branch_info = obj.get(branch_oid) or {}
            branch_credit_est = credit_meter.credits_for_text(
                branch_text)
            if not branch_budget_allows(
                    pf_state['branch_credits_used'],
                    branch_credit_est,
                    args.prefetch_branch_budget):
                if selection_meta:
                    pf_metrics.record_selection_skipped('branch_budget')
                if not pf_state['branch_budget_noted']:
                    print(
                        '  [分支预读预算] 已达到 %.2f/%.2f credits，'
                        '停止新增分支预读'
                        % (pf_state['branch_credits_used'],
                           args.prefetch_branch_budget),
                        flush=True)
                    pf_state['branch_budget_noted'] = True
                continue
            free_player_desc = (
                branch_art.strip().lower() == 'character')
            plan_tmp = build_plan_safe(
                '分支预读计划#%d' % target_index,
                branch_text, branch_spk, branch_info, branch_oid,
                art_id=branch_art, face=branch_face or None,
                prev_spk=branch_prev_spk,
                prev_text=branch_prev_text,
                free_player_desc=free_player_desc,
                small_text=bool(
                    (state.get('text_flags') or {}).get(
                        (target_script, target_index), {}).get(
                            'small_text')),
                large_text=bool(
                    (state.get('text_flags') or {}).get(
                        (target_script, target_index), {}).get(
                            'large_text')),
                resolved_script=target_script,
                resolved_index=target_index,
                purpose='prefetch')
            if plan_tmp is None or not getattr(
                    plan_tmp, 'prefetch_allowed', True):
                if selection_meta:
                    pf_metrics.record_selection_skipped('no_plan')
                continue
            if find_planned_cached(
                    plan_tmp, branch_spk, allow_aliases=True):
                if selection_meta:
                    pf_metrics.record_selection_skipped(
                        'already_cached')
                continue
            selection_fields = {}
            if selection_meta:
                state['pf_selection_pending'][branch_key] = dict(
                    selection_meta)
                selection_fields = {
                    'prefetch_source': 'selection',
                    'selection_key': str(
                        selection_meta.get('key') or ''),
                    'selection_kind': str(
                        selection_meta.get('kind') or ''),
                    'selection_event_at': int(
                        selection_meta.get('t') or 0),
                    'selection_event_script': str(
                        selection_meta.get('script') or ''),
                    'selection_event_index': int(
                        selection_meta.get('index') or -1),
                }
            else:
                selection_fields = {
                    'prefetch_source': 'tail_branch',
                }
            try:
                render_log.log(
                    src='branch-plan',
                    key=plan_tmp.cache_key,
                    spk=branch_spk,
                    oid=branch_oid,
                    text=branch_text[:120],
                    script=target_script,
                    art=branch_art,
                    face=branch_face,
                    billable_units=0,
                    credits=0,
                    credit_source=plan_credit_source(plan_tmp),
                    cache_origin='',
                    cache_location='memory',
                    cache_path='branch-plan',
                    gateway_cache_status='not-requested',
                    branch_source_script=source_script,
                    branch_target_script=target_script,
                    branch_estimated_credits=branch_credit_est,
                    branch_budget_used=(
                        pf_state['branch_credits_used']
                        + branch_credit_est),
                    branch_budget=args.prefetch_branch_budget,
                    branch_path_state=str(
                        branch_row.get('branch_path_state') or ''),
                    prompt_policy_version=plan_tmp.prompt_policy_version,
                    emotion=plan_tmp.spec.get('emotion'),
                    intensity=plan_tmp.spec.get('intensity'),
                    **selection_fields)
            except Exception:
                pass
            state['pf_pending'].add(branch_key)
            pf_metrics.record_planned(confirmed=False)
            if selection_meta:
                pf_metrics.record_selection_planned(branch_credit_est)
            pf_state['branch_credits_used'] += branch_credit_est
            enqueue_prefetch(branch_job)
            print(
                '  [%s] %s -> %s #%d %s %s [路径=%s] ~%.2f积分 '
                '[分支预算 %.2f/%.2f]'
                % ('选支预读计划' if selection_meta else '分支预读计划',
                   source_script, target_script, target_index,
                   voice_tag(branch_info), branch_text[:14],
                   branch_row.get('branch_path_state') or 'unknown',
                   branch_credit_est,
                   pf_state['branch_credits_used'],
                   args.prefetch_branch_budget),
                flush=True)
            added += 1
        ensure_after_added(added)
        return added

    def _process_prefetch_job_inner(job, retry_state):
        seq, script, line_idx, spk, text, oid, vid, face, prev_spk, prev_text,             art_id, generation, attempt = job
        is_selection = selection_meta_for(job) is not None
        if audio_quality.is_punctuation_only(text):
            print('  [预读跳过] 纯标点无有效文字：%s' % text[:12], flush=True)
            finish_selection_meta(job, 'skipped', reason='punctuation')
            return
        free_player_desc = str(art_id or '').strip().lower() == 'character'
        if generation != state['pf_generation']:
            pf_metrics.record_cancel()
            finish_selection_meta(job, 'canceled')
            print('  [预读取消] #%d 队列已清空' % line_idx, flush=True)
            return
        if state['seq'] != seq:
            pf_metrics.record_cancel()
            finish_selection_meta(job, 'canceled')
            print('  [预读取消] #%d 剧本已切换' % line_idx, flush=True)
            return
        if (script == state['script']
                and line_idx != state['idx']
                and not is_selection
                and not prefetch_policy.key_in_window(
                    script, line_idx, state.get('pf_window') or set())):
            window_text = ','.join(
                str(j) for s, j in sorted(state.get('pf_window') or set())
                if s == script)
            print('  [预读取消] #%d 已不在自适应预读窗口 [%s]'
                  % (line_idx, window_text or '-'), flush=True)
            pf_metrics.record_cancel()
            finish_selection_meta(job, 'canceled')
            return
        direct_art = role_from_art(art_id) if art_id else None
        voice_match = None
        if art_id and not direct_art:
            voice_match = portrait_voice.resolve(
                art_id, obj, speaker=(spk or '').split(',')[0])
        visual_borrow = bool(voice_match)
        info = obj.get(oid) or {}
        log_portrait_voice(art_id, info, portrait_source(art_id, voice_match))
        text_flags = (
            (state.get('text_flags') or {}).get((script, line_idx)) or {})
        plan = build_plan_safe(
            '预读#%d' % line_idx,
            text, spk, info, oid, art_id=art_id, face=face or None,
            prev_spk=prev_spk, prev_text=prev_text,
            free_player_desc=free_player_desc,
            small_text=bool(text_flags.get('small_text')),
            large_text=bool(text_flags.get('large_text')),
            resolved_script=script,
            resolved_index=line_idx,
            purpose='prefetch')
        if plan is None or not getattr(plan, 'prefetch_allowed', True):
            return
        spec, ins, speech_text = plan.spec, plan.instruction, plan.speech_text
        vid = plan.voice_id
        style_pf = plan.style
        settings_pf = plan.settings
        tag_pf = plan.generation_tag
        key = plan.cache_key
        if not vid:
            pf_metrics.record_failed()
            finish_selection_meta(job, 'failed')
            print('  [预读跳过] #%d 没有云端音色' % line_idx, flush=True)
            return
        if find_planned_cached(
                plan, spk, allow_aliases=not visual_borrow):
            finish_selection_meta(
                job, 'skipped', reason='already_cached')
            print('  [预读跳过] #%d 已有缓存 %s' % (line_idx, text[:14]), flush=True)
            return
        chunk_n = len(split_tts_chunks(speech_text))
        if chunk_n > 1:
            print('  [分句合成] %d 段 %s' % (chunk_n, text[:14]), flush=True)
        print('  [%s] #%-3d %s %s %s'
              % ('用户预读开始' if plan.provider == 'user' else '预读开始',
                 line_idx, voice_tag(info), spk or '旁白', text[:14]),
              flush=True)
        claim, claim_owner = claim_generation(key)
        if not claim_owner:
            if not claim['event'].wait(45.0):
                finish_selection_meta(job, 'canceled')
                print('  [预读等待] #%d 同一句请求超时' % line_idx, flush=True)
                return
            if claim.get('error') is not None or claim.get('result') is None:
                finish_selection_meta(job, 'failed')
                return
            finish_selection_meta(
                job, 'skipped', reason='reused_inflight')
            print('  [预读复用] #%d 同一句已由其他线程生成' % line_idx, flush=True)
            return
        else:
            recovered_from_history = False
        if claim_owner:
            try:
                with prefetch_slots:
                    stale_window = (
                        script == state['script']
                        and line_idx != state['idx']
                        and not is_selection
                        and not prefetch_policy.key_in_window(
                            script, line_idx, state.get('pf_window') or set()))
                    if generation != state['pf_generation'] or stale_window:
                        print('  [预读取消] #%d 等待并发期间已过窗口' % line_idx,
                              flush=True)
                        pf_metrics.record_cancel()
                        finish_selection_meta(job, 'canceled')
                        finish_generation(
                            claim, error=RuntimeError('prefetch cancelled'))
                        return
                    arr = eng.synth_chunked(
                        speech_text, instruction=ins or None, voice_id=vid,
                        voice_settings=settings_pf,
                        identity=plan.cache_identity, style=style_pf,
                        prompt_policy_version=plan.prompt_policy_version,
                        generation_ticket=plan.generation_ticket)
                    gateway_cache_status = getattr(
                        eng, 'last_cache_status', '')
            except Exception as e:
                err = str(e)
                history_id = eng.history_item_id_from_error(e)
                if history_id and chunk_n > 1:
                    print('  [预读放弃] #%d 多段任务中断于 %s；不拼接单段结果，也不重复提交'
                          % (line_idx, history_id), flush=True)
                    finish_generation(claim, error=e)
                    return
                if history_id:
                    print('  [预读恢复] #%d 已有云端任务 %s，读取保存的音频'
                          % (line_idx, history_id), flush=True)
                    arr = eng.recover_history_audio(history_id, max_wait=6.0)
                    recovered_from_history = arr is not None
                    if arr is None:
                        print('  [预读放弃] #%d 历史音频未就绪；不重复提交，避免重复计费'
                              % line_idx, flush=True)
                        finish_generation(claim, error=e)
                        return
                elif is_transient_cloud_error(e) and attempt < 3:
                    delay = cloud_retry_delay(e, attempt, base=0.8, cap=6.0)
                    if delay > MAX_PREFETCH_RETRY_WAIT:
                        print('  [预读放弃] #%d 服务端要求等待 %.1fs，超过预读上限'
                              % (line_idx, delay), flush=True)
                        finish_generation(claim, error=e)
                        return
                    print('  [预读重试] #%d 云端临时故障，%.1fs 后重试（%d/3）'
                          % (line_idx, delay, attempt + 1), flush=True)
                    finish_generation(claim, error=e)
                    state['pf_pending'].add((seq, script, line_idx))
                    retry_state['requeued'] = True
                    time.sleep(delay)
                    enqueue_prefetch(job[:-1] + (attempt + 1,))
                else:
                    print('  [预读失败] #%d %s: %s'
                          % (line_idx, text[:12], cloud_error_summary(e)), flush=True)
                    finish_generation(claim, error=e)
                if 'arr' not in locals() or arr is None:
                    return
        if arr is None or len(arr) < int(eng.sr * MIN_AUDIO_SECONDS):
            pf_metrics.record_failed()
            finish_selection_meta(job, 'failed')
            print('  [预读失败] #%d 返回音频为空' % line_idx, flush=True)
            finish_generation(claim, error=RuntimeError('empty prefetch audio'))
            return
        if generation != state['pf_generation']:
            units = credit_meter.billable_units(text)
            pf_metrics.record_cancel(
                after_submit=True, units=units, credits=units / 10.0)
            finish_selection_meta(
                job, 'canceled', credits=units / 10.0)
            print('  [预读取消] #%d 合成完成时队列已清空' % line_idx, flush=True)
            finish_generation(claim, error=RuntimeError('prefetch cancelled'))
            return
        if VOICE_CHECK_ENABLED and not recovered_from_history:
            arr = stabilize_voice(
                arr, text, ins, vid,
                '' if free_player_desc else oid,
                '预读#%d' % line_idx, prefetch_slots,
                expected_gender=info.get('gender') or '',
                cache_identity=plan.cache_identity,
                prompt_policy_version=plan.prompt_policy_version,
                generation_ticket=plan.generation_ticket)
        if arr is None:
            pf_metrics.record_failed()
            finish_selection_meta(job, 'failed')
            finish_generation(claim, error=RuntimeError('voice stabilization failed'))
            return
        if generation != state['pf_generation']:
            units = credit_meter.billable_units(text)
            pf_metrics.record_cancel(
                after_submit=True, units=units, credits=units / 10.0)
            finish_selection_meta(
                job, 'canceled', credits=units / 10.0)
            print('  [预读取消] #%d 音色复核期间队列已清空' % line_idx, flush=True)
            finish_generation(claim, error=RuntimeError('prefetch cancelled'))
            return
        dur = len(arr) / eng.sr
        published = False
        try:
            filename = readable_filename(info.get('speaker') or spk, text, key)
            sf.write(os.path.join(AUDIO, filename), arr, eng.sr, subtype='PCM_16')
            bank.add_key(key, spk, text, filename, dur, style=style_pf,
                         extra={'eng': 'breeze', 'cache_origin': 'cloud',
                            'emo': spec['emotion'],
                            'chunks': chunk_n,
                            'chunk_pause_version': CHUNK_PAUSE_VERSION if chunk_n > 1 else 0,
                            'performance_mode': (
                                plan.performance_mode
                                or cache_resolver.performance_mode(oid)),
                            'generation_tag': tag_pf,
                            'model_id': eng.model, 'language_code': eng.language,
                            'rt': 1, 'engine': 'cloud', 'pre': 1, 'ref': vid,
                            'oid': oid, 'art': art_id,
                            'voice_slot': info.get('cloud_slot') or '',
                            'voice_name': slot_names.get(info.get('cloud_slot') or '', ''),
                            'prompt_features': list(plan.features),
                            'prompt_components': [
                                {'kind': c.kind, 'text': c.text}
                                for c in plan.components],
                            'prompt_truncated': plan.truncated,
                            'prompt_raw_length': plan.raw_length,
                            'emotion': spec.get('emotion'),
                            'intensity': spec.get('intensity'),
                            'face': face,
                            'profile_source': profile_source(oid),
                            'line_override_id': prompt_override_id(plan),
                            'prompt_policy_version': plan.prompt_policy_version})
            finish_generation(
                claim, result=arr, cache_status=gateway_cache_status)
            published = True
            pf_metrics.record_completed()
            gateway_cache_hit = gateway_cache_status == 'hit'
            is_user_voice = plan.provider == 'user'
            if is_user_voice:
                stats['user'] += 1
                if user_meter is not None:
                    usage = user_meter.record_generation(
                        speech_text, source='prefetch', key=key, duration=dur)
                    user_meter.write_status(active=True)
                else:
                    usage = {
                        'units': 0,
                        'credits': 0.0,
                        'source': 'user-voice',
                        'key': key,
                        'duration': float(dur),
                    }
            elif gateway_cache_hit:
                stats['hit'] += 1
                meter.record_cache_hit()
                usage = {
                    'units': 0,
                    'credits': 0.0,
                    'source': 'gateway-cache',
                    'key': key,
                    'duration': float(dur),
                }
            else:
                usage = meter.record_generation(
                    speech_text, source='prefetch', key=key, duration=dur)
            recent_audio.set(key, (
                os.path.join(AUDIO, filename),
                {'dur': round(dur, 2),
                 'cache_origin': (
                     'user' if is_user_voice else 'cloud'),
                 'emo': spec.get('emotion'),
                 'intensity': spec.get('intensity'),
                 'performance_mode': (
                     plan.performance_mode
                     or cache_resolver.performance_mode(oid)),
                 'generation_tag': tag_pf}))
            selection_meta = selection_meta_for(job)
            selection_fields = {}
            if selection_meta:
                selection_fields = {
                    'prefetch_source': 'selection',
                    'selection_key': str(
                        selection_meta.get('key') or ''),
                    'selection_kind': str(
                        selection_meta.get('kind') or ''),
                    'selection_event_at': int(
                        selection_meta.get('t') or 0),
                    'selection_event_script': str(
                        selection_meta.get('script') or ''),
                    'selection_event_index': int(
                        selection_meta.get('index') or -1),
                }
            render_log.log(
                src=('user-voice' if is_user_voice else
                     ('gateway-cache' if gateway_cache_hit else 'prefetch')),
                cache_origin='user' if is_user_voice else 'cloud',
                cache_location='local',
                cache_path=('user' if is_user_voice else
                            ('gateway' if gateway_cache_status else 'direct')),
                gateway_cache_status=(gateway_cache_status
                                      or 'not-requested'),
                key=key, spk=spk, oid=oid,
                ref=vid, design=info.get('design', ''), instr=ins,
                dur=round(dur, 2), text=text[:120], script=script,
                art=art_id, voice_slot=info.get('cloud_slot') or '',
                voice_name=slot_names.get(info.get('cloud_slot') or '', ''),
                generation_tag=tag_pf,
                billable_units=usage['units'],
                credits=usage['credits'],
                credit_source=plan_credit_source(
                    plan, user_voice=is_user_voice),
                prompt_features=list(plan.features),
                prompt_components=[
                    {'kind': c.kind, 'text': c.text}
                    for c in plan.components],
                prompt_truncated=plan.truncated,
                prompt_raw_length=plan.raw_length,
                emotion=spec.get('emotion'),
                intensity=spec.get('intensity'),
                face=face,
                profile_source=profile_source(oid),
                line_override_id=prompt_override_id(plan),
                prompt_policy_version=plan.prompt_policy_version,
                portrait_match=voice_match or info.get('portrait_match') or {},
                **selection_fields)
            if selection_meta:
                finish_selection_meta(
                    job, 'completed', credits=usage['credits'])
            prefetch_label = prefetch_status_label(
                is_user_voice, gateway_cache_hit)
            print('  [%s] %s' % (prefetch_label, text), flush=True)
            if is_user_voice:
                print_user_credit_generation(usage)
                refresh_user_balance_async()
            else:
                print_credit_generation(usage)
        except Exception as e:
            if claim_owner and not published and not claim['event'].is_set():
                finish_generation(claim, error=e)
            if not published:
                pf_metrics.record_failed()
            print('  [预读入库失败] %s: %s' % (text[:12], str(e)[:60]), flush=True)

    def process_prefetch_job(job):
        key = (job[0], job[1], job[2])
        retry_state = {'requeued': False}
        try:
            _process_prefetch_job_inner(job, retry_state)
        finally:
            if not retry_state['requeued']:
                state['pf_pending'].discard(key)
                finish_selection_meta(
                    job, 'skipped', reason='task_not_completed')

    def prefetch_worker():
        while not pf_stop.is_set():
            try:
                item = pf_q.get(timeout=0.3)
            except queue.Empty:
                continue
            if item is None:
                return
            _priority, _order, job = item
            with pf_worker_lock:
                pf_state['active'] += 1
            try:
                process_prefetch_job(job)
            except Exception as e:
                print('  [预读线程错误] %s' % str(e)[:100], flush=True)
            finally:
                with pf_worker_lock:
                    pf_state['active'] = max(0, pf_state['active'] - 1)

    def schedule_prefetch(script, idx, seq, safe_lookahead=0,
                          confirmed_events=None, allow_unconfirmed=False,
                          remote_plan=_REMOTE_PLAN_UNSET):
        if args.prefetch <= 0 or not script:
            state['pf_window'].clear()
            return
        seqs = list(state.get('by_script', {}).get(script) or [])
        if remote_plan is _REMOTE_PLAN_UNSET:
            remote_plan = None
        if remote_plan is None and hasattr(planner, 'prefetch_plan'):
            scene_arts = (
                (state.get('scene_art_to_oid') or {}).get(script) or {})
            remote_plan = planner.prefetch_plan({
                'script': script,
                'current_index': idx,
                'min_lines': int(args.prefetch),
                'max_lines': int(args.prefetch_max),
                'target_seconds': float(args.prefetch_seconds),
                'safe_lookahead': int(safe_lookahead or 0),
                'observed_art_roles': scene_arts,
                'global_art_roles': state.get('event_art_to_oid') or {},
                'role_speakers': state.get('observed_oid') or {},
                'include_branch_heads': args.prefetch_branches > 0,
                'branch_max': int(args.prefetch_branches),
                'branch_lines': int(args.prefetch_branch_lines),
                'branch_tail_lines': int(
                    args.prefetch_branch_tail_lines),
                'script_variant': state.get(
                    'script_variant') or text_normalizer.ZH_HANS,
            })
        remote_plan = localize_prefetch_plan(
            remote_plan,
            state.get('script_variant') or text_normalizer.ZH_HANS)
        if (isinstance(remote_plan, dict)
                and str((remote_plan.get('route_lock') or {})
                        .get('reason') or '') ==
                'mod_prefetch_not_enabled'):
            state['pf_window'].clear()
            return
        remote_by_index = server_prefetch_candidates(remote_plan)
        if remote_by_index is None:
            state['pf_window'].clear()
            print('  [预读暂停] 服务端图谱规划不可用，本次不回退旧预读',
                  flush=True)
            return
        seqs = merge_prefetch_sequence_rows(seqs, remote_by_index)
        remain = len([1 for j, _, _ in seqs if j > idx])
        window = set(remote_by_index)
        if args.prefetch_branches > 0 and isinstance(remote_plan, dict):
            print(
                '  [分支预读检查] %s #%d heads=%d available=%s'
                % (script, idx,
                   len(remote_plan.get('branch_heads') or []),
                   bool(remote_plan.get('branch_available'))),
                flush=True)
            branch_plan = remote_plan.get('branch_plan') or {}
            if branch_plan.get('status') == 'skipped':
                unknown = branch_plan.get('unknown_targets') or ()
                print(
                    '  [分支预读跳过] %s #%d reason=%s unknown=%s'
                    % (script, idx, branch_plan.get('reason') or '-',
                       ','.join(unknown) if unknown else '-'),
                    flush=True)
        if args.prefetch_branches > 0 and isinstance(remote_plan, dict):
            route_lock = remote_plan.get('route_lock') or {}
            route_path = route_lock.get('path') or ()
            if route_lock.get('status') == 'locked':
                route_sig = (
                    script,
                    tuple(
                        (str(step.get('kind') or ''),
                         str(step.get('key') or ''),
                         int(step.get('arm') or 0))
                        for step in route_path
                        if isinstance(step, dict)
                    ),
                )
                if route_sig not in pf_state['route_lock_logged']:
                    pf_state['route_lock_logged'].add(route_sig)
                    ambiguous = route_lock.get('ambiguous_conditions') or ()
                    uncertain = route_lock.get('uncertain_conditions') or ()
                    unresolved = uncertain or ambiguous
                    suffix = (
                        '，未决条件=%s' % ','.join(unresolved)
                        if unresolved else '')
                    print(
                        '  [条件路径] %s #%d 已锁定 %s，'
                        '排除冲突/未决候选 %d 句%s，策略=%s'
                        % (script, idx, route_lock.get('story_key') or '-',
                           int(route_lock.get('filtered') or 0),
                           suffix, route_lock.get('strategy') or '-'),
                        flush=True)
        state['pf_window'] = {(script, j) for j in window}
        faces = (state.get('faces') or {}).get(script) or []
        arts = (state.get('arts') or {}).get(script) or []
        prev_spk = ''
        prev_text = ''
        added = 0
        deferred_count = 0
        for j, spk, t in seqs:
            remote_candidate = remote_by_index.get(j)
            candidate_prev_spk = ''
            candidate_prev_text = ''
            if remote_candidate:
                spk = remote_candidate.get('speaker') or spk
                t = remote_candidate.get('text') or t
                candidate_prev_spk = str(
                    remote_candidate.get('prev_spk') or '')
                candidate_prev_text = str(
                    remote_candidate.get('prev_text') or '')
            base2 = (spk or '').split(',')[0]
            art2 = arts[j] if j < len(arts) else ''
            if remote_candidate:
                art2 = remote_candidate.get('art_id') or art2
            if nonhuman_filter.should_skip(art2, spk):
                prev_spk, prev_text = spk, t
                continue
            if audio_quality.is_punctuation_only(t):
                prev_spk, prev_text = spk, t
                continue
            free_player_desc = (not (spk or '').strip()
                                and str(art2 or '').strip().lower() == 'character')
            learned_spk = (
                state.get('event_spk_by_text') or {}).get(clean_text(t))
            scene_override = scene_identity_override(
                state.get('scene_identity_overrides') or {},
                script, j, speaker=spk)
            scene_arts = (state.get('scene_art_to_oid') or {}).get(script) or {}
            local_art_oid = scene_arts.get(art2)
            observed_art_oid = ((state.get('event_art_to_oid') or {}).get(art2))
            remote_oid = (
                str(remote_candidate.get('oid') or '')
                if remote_candidate else '')
            if remote_oid:
                oid_x = remote_oid
            elif scene_override:
                oid_x = scene_override['role_id']
            elif free_player_desc:
                oid_x = role_from_speaker('赵活') or role_from_any('player')
            else:
                # 当前场景已经观察到该立绘的实际归属时，所有长度都优先
                # 使用该绑定。girl4 等共享立绘可能被场景索引写成旧说话人，
                # 若只对极短句生效，会让预读和实时生成两套声线及缓存键。
                bound_art_oid = (
                    prefetch_bound_art_role(
                        local_art_oid, observed_art_oid, t)
                    if art2 else '')
                if bound_art_oid:
                    oid_x = bound_art_oid
                else:
                    technical_scene_speaker = (
                        identity.is_technical_scene_speaker(spk))
                    explicit_scene_speaker = (
                        bool((spk or '').strip())
                        and not technical_scene_speaker)
                    decision = identity.resolve(
                        observed_speaker=learned_spk or '',
                        context_role_id=(
                            '' if explicit_scene_speaker
                            else (local_art_oid or observed_art_oid or '')),
                        context_source=(
                            'scene_art' if local_art_oid
                            and not explicit_scene_speaker
                            else ('observed_art' if observed_art_oid
                                  and not explicit_scene_speaker else '')),
                        scene_speaker=spk or '',
                        scene_confidence=1.0,
                        art_id=art2,
                        learned_art_to_oid=state.get('event_art_to_oid') or {},
                        allow_generic=False,
                    )
                    oid_x = decision.role_id or None
            voice_match = None
            if not oid_x and art2:
                voice_match = portrait_voice.resolve(art2, obj, speaker=base2)
                if voice_match:
                    oid_x = voice_match.get('target_oid')
            spk_ev = (
                (remote_candidate.get('speaker') if remote_candidate else '')
                or (scene_override or {}).get('speaker')
                or (state.get('observed_oid') or {}).get(oid_x)
                or (state.get('observed') or {}).get(base2)
                or spk)
            if voice_match:
                # 场景索引有时把立绘 ID 当说话人；若该声线来源已有插件实际写法，
                # 必须使用实际写法，否则预读和实时播放会生成两套缓存键。
                raw_spk = (spk or '').strip()
                observed_spk = (state.get('observed_oid') or {}).get(oid_x)
                if observed_spk and (not raw_spk or raw_spk == art2
                                     or raw_spk == base2
                                     or raw_spk.rstrip(',') == observed_spk.rstrip(',')):
                    spk_ev = observed_spk
                else:
                    spk_ev = raw_spk or base2 or observed_spk or art2
            if j <= idx:
                prev_spk, prev_text = spk_ev, t
                continue
            if j not in window:
                continue
            key = (seq, script, j)
            if key in state['pf_pending']:
                prev_spk, prev_text = spk_ev, t
                added += 1
                continue
            face2 = faces[j] if j < len(faces) else ''
            if remote_candidate:
                face2 = remote_candidate.get('face') or face2
            info2 = obj.get(oid_x) or {}
            vid2 = info2.get('cloud_voice_id') or ''
            if not vid2:
                prev_spk, prev_text = spk_ev, t
                continue
            effective_prev_spk = (
                candidate_prev_spk if remote_candidate else prev_spk)
            effective_prev_text = (
                candidate_prev_text if remote_candidate else prev_text)
            plan_tmp = build_plan_safe(
                '预读计划#%d' % j,
                t, spk_ev, info2, oid_x, art_id=art2, face=face2 or None,
                prev_spk=effective_prev_spk,
                prev_text=effective_prev_text,
                free_player_desc=free_player_desc,
                small_text=bool(
                    (state.get('text_flags') or {}).get(
                        (script, j), {}).get('small_text')),
                large_text=bool(
                    (state.get('text_flags') or {}).get(
                        (script, j), {}).get('large_text')),
                resolved_script=script,
                resolved_index=j,
                purpose='prefetch')
            if plan_tmp is None or not getattr(
                    plan_tmp, 'prefetch_allowed', True):
                prev_spk, prev_text = spk_ev, t
                continue
            if find_planned_cached(
                    plan_tmp, spk_ev,
                    allow_aliases=not bool(voice_match)):
                prev_spk, prev_text = spk_ev, t
                continue
            log_portrait_voice(art2, info2, portrait_source(art2, voice_match))
            job = (seq, script, j, spk_ev, t, oid_x, vid2, face2,
                   effective_prev_spk, effective_prev_text,
                   art2, state['pf_generation'], 0)
            has_future_events = bool(confirmed_events)
            confirmed = (
                prefetch_validation.confirmed(
                    t, candidate_art=art2,
                    actual_events=confirmed_events)
                if has_future_events else False
            )
            if ((has_future_events and not confirmed)
                    or (not has_future_events and not allow_unconfirmed)):
                state['pf_deferred'][key] = (job, t)
                pf_metrics.record_deferred()
                prev_spk, prev_text = spk_ev, t
                deferred_count += 1
                continue
            state['pf_pending'].add(key)
            pf_metrics.record_planned(confirmed=confirmed)
            enqueue_prefetch(job)
            print('  [预读计划] %-12s #%-3d %-10s %s %s'
                  % (script, j, face2 or '-', voice_tag(info2), t[:14]), flush=True)
            prev_spk, prev_text = spk_ev, t
            added += 1

        if (args.prefetch_branches > 0
                and isinstance(remote_plan, dict)):
            for branch_row in remote_plan.get('branch_heads') or ():
                branch_job = branch_prefetch_job(
                    branch_row, seq, obj, state['pf_generation'])
                if branch_job is None:
                    continue
                (branch_seq, target_script, target_index, branch_spk,
                 branch_text, branch_oid, branch_vid, branch_face,
                 branch_prev_spk, branch_prev_text, branch_art,
                 branch_generation, branch_attempt) = branch_job
                branch_key = (seq, target_script, target_index)
                if branch_key in state['pf_pending']:
                    continue
                branch_info = obj.get(branch_oid) or {}
                branch_credit_est = credit_meter.credits_for_text(
                    branch_text)
                if not branch_budget_allows(
                        pf_state['branch_credits_used'],
                        branch_credit_est,
                        args.prefetch_branch_budget):
                    if not pf_state['branch_budget_noted']:
                        print(
                            '  [分支预读预算] 已达到 %.2f/%.2f credits，'
                            '停止新增分支预读'
                            % (pf_state['branch_credits_used'],
                               args.prefetch_branch_budget),
                            flush=True)
                        pf_state['branch_budget_noted'] = True
                    continue
                free_player_desc = (
                    branch_art.strip().lower() == 'character')
                plan_tmp = build_plan_safe(
                    '分支预读计划#%d' % target_index,
                    branch_text, branch_spk, branch_info, branch_oid,
                    art_id=branch_art, face=branch_face or None,
                    prev_spk=branch_prev_spk,
                    prev_text=branch_prev_text,
                    free_player_desc=free_player_desc,
                    small_text=bool(
                        (state.get('text_flags') or {}).get(
                            (target_script, target_index), {}).get(
                                'small_text')),
                    large_text=bool(
                        (state.get('text_flags') or {}).get(
                            (target_script, target_index), {}).get(
                                'large_text')),
                    resolved_script=target_script,
                    resolved_index=target_index,
                    purpose='prefetch')
                if plan_tmp is None or not getattr(
                        plan_tmp, 'prefetch_allowed', True):
                    continue
                if find_planned_cached(
                        plan_tmp, branch_spk, allow_aliases=True):
                    continue
                try:
                    render_log.log(
                        src='branch-plan',
                        key=plan_tmp.cache_key,
                        spk=branch_spk,
                        oid=branch_oid,
                        text=branch_text[:120],
                        script=target_script,
                        art=branch_art,
                        face=branch_face,
                        billable_units=0,
                        credits=0,
                        credit_source=plan_credit_source(plan_tmp),
                        cache_origin='',
                        cache_location='memory',
                        cache_path='branch-plan',
                        gateway_cache_status='not-requested',
                        branch_source_script=script,
                        branch_target_script=target_script,
                        branch_estimated_credits=branch_credit_est,
                        branch_budget_used=(
                            pf_state['branch_credits_used']
                            + branch_credit_est),
                        branch_budget=args.prefetch_branch_budget,
                        branch_path_state=str(
                            branch_row.get('branch_path_state') or ''),
                        prompt_policy_version=plan_tmp.prompt_policy_version,
                        emotion=plan_tmp.spec.get('emotion'),
                        intensity=plan_tmp.spec.get('intensity'),
                    )
                except Exception:
                    pass
                state['pf_pending'].add(branch_key)
                pf_metrics.record_planned(confirmed=False)
                pf_state['branch_credits_used'] += branch_credit_est
                enqueue_prefetch(branch_job)
                print(
                    '  [分支预读计划] %s -> %s #%d %s %s [路径=%s] '
                    '~%.2f积分 '
                    '[分支预算 %.2f/%.2f]'
                    % (script, target_script, target_index,
                       voice_tag(branch_info), branch_text[:14],
                       branch_row.get('branch_path_state') or 'unknown',
                       branch_credit_est,
                       pf_state['branch_credits_used'],
                       args.prefetch_branch_budget),
                    flush=True)
                added += 1
        if added:
            with pf_worker_lock:
                alive_count = len([t for t in pf_threads if t.is_alive()])
                active_count = pf_state['active']
            needed = min(pf_max_workers, max(1, args.prefetch_workers,
                                            len(state.get('pf_pending') or [])))
            if active_count >= alive_count:
                needed = max(needed, min(pf_max_workers, alive_count + 2))
            ensure_prefetch_workers(needed)
            print('  （预读排队 %d 句，工作线程 %d，执行中 %d）'
                  % (added, len(pf_threads), pf_state['active']), flush=True)
        elif remain > 0 and state.get('pf_noted') != script:
            if deferred_count:
                state['pf_noted'] = script
                print('  [预读] %d 句待实际台词确认' % deferred_count,
                      flush=True)
            else:
                state['pf_noted'] = script
                print('  [本地缓存] 后续 %d 句已在缓存，无需生成'
                      % min(remain, len(window)), flush=True)
        elif not remain:
            print('  [预读] %s #%d 是本场景最后一句，没有可用的分支头部'
                  % (script, idx), flush=True)

    def schedule_selection_prefetch(event):
        kind = str(event.get('kind') or '')
        key = str(event.get('key') or '')
        if not kind or not key:
            return
        pf_metrics.record_selection_event()
        if args.prefetch <= 0 or args.prefetch_branches <= 0:
            pf_metrics.record_selection_skipped('prefetch_disabled')
            return
        script = str(state.get('script') or '')
        idx = int(state.get('idx') or -1)
        if not script or idx < 0 or state.get('in_combat'):
            pf_metrics.record_selection_skipped('no_active_scene')
            return
        family = 'dice' if kind.startswith('dice_') else 'menu'
        dedup_key = (script, idx, family, key.casefold())
        now = time.time()
        seen = state.setdefault('selection_event_seen', {})
        for old_key, old_at in list(seen.items()):
            if now - float(old_at or 0.0) > 10.0:
                seen.pop(old_key, None)
        if dedup_key in seen:
            pf_metrics.record_selection_skipped('duplicate_event')
            return
        seen[dedup_key] = now
        state['recent_selection'] = {
            'script': script,
            'index': idx,
            'key': key,
            'kind': kind,
            'at': now,
        }
        plan_method = getattr(planner, 'prefetch_plan', None)
        if plan_method is None:
            pf_metrics.record_selection_skipped('server_unavailable')
            return
        scene_arts = (
            (state.get('scene_art_to_oid') or {}).get(script) or {})
        remote_plan = plan_method({
            'script': script,
            'current_index': idx,
            'min_lines': 0,
            'max_lines': 0,
            'target_seconds': 0,
            'safe_lookahead': 0,
            'observed_art_roles': scene_arts,
            'global_art_roles': state.get('event_art_to_oid') or {},
            'role_speakers': state.get('observed_oid') or {},
            'include_branch_heads': False,
            'script_variant': state.get(
                'script_variant') or text_normalizer.ZH_HANS,
            'selection_key': key,
            'selection_kind': kind,
            'selection_only': True,
        })
        if not isinstance(remote_plan, dict):
            pf_metrics.record_selection_skipped('server_unavailable')
            return
        remote_plan = localize_prefetch_plan(
            remote_plan,
            state.get('script_variant') or text_normalizer.ZH_HANS)
        rows = remote_plan.get('selection_heads') or ()
        metadata = remote_plan.get('selection_plan') or {}
        if metadata.get('reason') == 'mod_prefetch_not_enabled':
            return
        if not rows:
            reason = str(metadata.get('reason') or 'no_target')
            pf_metrics.record_selection_skipped(reason)
            print(
                '  [选支预读跳过] %s #%d %s=%s reason=%s'
                % (script, idx, kind, key, reason),
                flush=True)
            return
        selection_meta = {
            'key': key,
            'kind': kind,
            't': int(event.get('t') or 0),
            'script': script,
            'index': idx,
        }
        added = enqueue_branch_rows(
            rows, state['seq'], script, selection_meta=selection_meta)
        if added:
            print(
                '  [选支事件] %s #%d %s=%s -> %d 条预读'
                % (script, idx, kind, key, added),
                flush=True)

    def schedule_free_prefetch(text, seq, confirmed_events=None,
                               allow_unconfirmed=False,
                               following_override=_REMOTE_PLAN_UNSET):
        """Prefetch learned continuations for unindexed Free/Character lines."""
        if following_override is _REMOTE_PLAN_UNSET:
            following = (
                (state.get('free_next') or {}).get(clean_text(text)) or [])
        else:
            following = list(following_override or [])
        if not following:
            return
        player_oid = role_from_speaker('赵活') or role_from_any('player')
        info = obj.get(player_oid) or {}
        voice_id = info.get('cloud_voice_id') or ''
        if not player_oid or not voice_id:
            return
        state['free_job_seq'] = int(state.get('free_job_seq') or 0) + 1
        base_index = 500000 + state['free_job_seq'] * 10
        prev_text = clean_text(text)
        deferred_count = 0
        for offset, next_text in enumerate(following):
            line_idx = base_index + offset
            key = (seq, '__free_character__', line_idx)
            if key in state['pf_pending']:
                continue
            plan_tmp = build_plan_safe(
                'Free预读#%d' % line_idx,
                next_text, '', info, player_oid,
                art_id='Character', face='',
                prev_spk='', prev_text=prev_text,
                free_player_desc=True,
                small_text=audio_effects.has_small_text_tag(next_text),
                large_text=audio_effects.has_large_text_tag(next_text),
                purpose='prefetch',
            )
            if plan_tmp is None or not getattr(
                    plan_tmp, 'prefetch_allowed', True) or find_planned_cached(
                    plan_tmp, '', allow_aliases=False):
                prev_text = next_text
                continue
            job = (seq, '__free_character__', line_idx, '', next_text,
                   player_oid, voice_id, '', '', prev_text, 'Character',
                   state['pf_generation'], 0)
            has_future_events = bool(confirmed_events)
            confirmed = (
                prefetch_validation.confirmed(
                    next_text, candidate_art='Character',
                    actual_events=confirmed_events)
                if has_future_events else False
            )
            if ((has_future_events and not confirmed)
                    or (not has_future_events and not allow_unconfirmed)):
                state['pf_deferred'][key] = (job, next_text)
                pf_metrics.record_deferred()
                deferred_count += 1
                prev_text = next_text
                continue
            state['pf_pending'].add(key)
            pf_metrics.record_planned(confirmed=confirmed)
            enqueue_prefetch(job)
            print('  [Free预读] #%d  %s' % (line_idx, next_text[:14]),
                  flush=True)
            prev_text = next_text
        if deferred_count:
            print('  [Free预读] %d 句待实际台词确认' % deferred_count,
                  flush=True)

    def confirm_deferred_prefetch(text, seq, art_id='',
                                  current_script='', current_index=-1,
                                  current_free=False):
        """Submit a deferred job only after the actual event text appears."""
        for key, (job, candidate) in list(state['pf_deferred'].items()):
            if (job[0] != seq
                    or job[-2] != state['pf_generation']):
                state['pf_deferred'].pop(key, None)
                continue
            if not prefetch_validation.confirmed(
                    candidate,
                    candidate_art=job[10],
                    actual_events=[{
                        'text': text,
                        'art': 'obj=%s' % art_id if art_id else '',
                    }]):
                continue
            state['pf_deferred'].pop(key, None)
            is_current = (
                (job[1] == current_script and job[2] == current_index)
                or (current_free and job[1] == '__free_character__')
            )
            if is_current:
                pf_metrics.record_current_skipped()
                print('  [预读确认] %s #%d 已到当前句，跳过重复提交'
                      % (job[1], job[2]), flush=True)
                continue
            if key in state['pf_pending']:
                continue
            state['pf_pending'].add(key)
            pf_metrics.record_planned(confirmed=True)
            enqueue_prefetch(job)
            print('  [预读确认] %s #%d %s'
                  % (job[1], job[2], candidate[:14]), flush=True)

    def prune_prefetch(script, idx, seq):
        """只保留服务端图谱规划当前窗口内的任务。"""
        keep = []
        window = {
            line_index
            for window_script, line_index in state.get('pf_window') or set()
            if window_script == script
        }
        while True:
            try:
                item = pf_q.get_nowait()
            except queue.Empty:
                break
            if item is None:
                continue
            priority, order, job = item
            key = (job[0], job[1], job[2])
            if (job[-2] == state['pf_generation']
                    and job[0] == seq
                    and (key in (state.get('pf_selection_pending') or {})
                         or job[1] == '__free_character__'
                         or (job[1] == script
                             and (job[2] in window or job[2] == idx)))):
                keep.append((priority, order, job))
            else:
                state['pf_pending'].discard(key)
        for item in keep:
            pf_q.put(item)
        for key, (job, _candidate) in list(state['pf_deferred'].items()):
            if (job[0] != seq
                    or job[-2] != state['pf_generation']
                    or (job[1] == script
                        and job[2] not in window and job[2] != idx)):
                state['pf_deferred'].pop(key, None)

    def clear_prefetch(reason='场景切换'):
        state['pf_generation'] += 1
        drained = 0
        pending = len(state['pf_pending'])
        deferred = len(state['pf_deferred'])
        while True:
            try:
                pf_q.get_nowait()
                drained += 1
            except queue.Empty:
                break
        state['pf_pending'].clear()
        state['pf_deferred'].clear()
        state['pf_selection_pending'].clear()
        state['pf_window'].clear()
        if drained or pending or deferred:
            print('  [预读清理] %s：清除 %d 条未完成任务'
                  % (reason, max(drained, pending, deferred)), flush=True)

    print('[音量] 播放响度统一目标 %.0f dBFS RMS' % audio_effects.TARGET_RMS_DBFS,
          flush=True)
    print('[音量] 整体配音增益 %d%%（播放时实时读取）'
          % runtime_paths.playback_volume_percent(), flush=True)
    player = None if args.no_play else Player(eng.sr, args.output_device)

    q = queue.Queue(maxsize=2)
    cancel = threading.Event()
    playback_interrupt = threading.Event()

    class _PlaybackCancel:
        def is_set(self):
            return cancel.is_set() or playback_interrupt.is_set()

    playback_cancel = _PlaybackCancel()
    arrival_seq = {'n': 0}
    playback_lock = threading.Lock()
    control_enabled = playback_control.control_enabled()
    current_line_lock = threading.Lock()
    current_line_holder = {'snapshot': None, 'next_id': 1}
    auto_advance_lock = threading.Lock()
    auto_advance_state = {'dialog_at': 0}
    control_q = queue.Queue()
    regenerate_q = queue.Queue()
    feedback_q = queue.Queue()
    size0 = os.path.getsize(LINES) if os.path.exists(LINES) else 0
    replay_last = bool(size0 and not args.no_start_last)
    pos = last_jsonl_offset(LINES) if replay_last else size0
    grace_until = time.time() + 30.0 if replay_last else 0.0
    stats = {
        'hit': 0, 'gen': 0, 'user': 0, 'user_cache': 0,
        'reuse': 0, 'skip': 0,
    }
    free_playback_once = free_interaction.PlaybackOnce()

    def publish_current_line(plan, cleaned, speaker, cache_spk, oid,
                             art_obj, face, inner_thought, effect, source,
                             duration, meta, event_seq=0, dialog_at=0):
        with current_line_lock:
            snapshot_id = int(current_line_holder['next_id'])
            current_line_holder['next_id'] = snapshot_id + 1
        spec = dict(plan.spec or {})
        info = plan.info or {}
        snapshot = {
            'id': snapshot_id,
            'event_seq': int(event_seq or 0),
            'dialog_at': int(dialog_at or 0),
            'text': str(cleaned or ''),
            'speech_text': str(plan.speech_text or ''),
            'lookup_text': str(plan.lookup_text or ''),
            'speaker': str(speaker or ''),
            'cache_spk': str(cache_spk or ''),
            'oid': str(plan.oid or oid or ''),
            'art_id': str(art_obj or ''),
            'face': str(face or ''),
            'script': str(state.get('script') or ''),
            'line_index': int(state.get('idx') or -1),
            'inner_thought': bool(inner_thought),
            'provider': str(plan.provider or ''),
            'voice_id': str(plan.voice_id or ''),
            'voice_slot': str(info.get('cloud_slot') or ''),
            'voice_name': str(info.get('speaker') or cache_spk or ''),
            'design': str(info.get('design') or ''),
            'style': str(plan.style or ''),
            'spec': spec,
            'instruction': str(plan.instruction or ''),
            'settings': dict(plan.settings or {}),
            'generation_tag': str(plan.generation_tag or ''),
            'prompt_policy_version': str(
                plan.prompt_policy_version or 'p2'),
            'cache_identity': str(plan.cache_identity or ''),
            'cache_key': str(plan.cache_key or ''),
            'generation_ticket': str(
                getattr(plan, 'generation_ticket', '') or ''),
            'content_scope': str(
                getattr(plan, 'content_scope', 'official') or 'official'),
            'charge_policy': str(
                getattr(plan, 'charge_policy', 'platform') or 'platform'),
            'cache_scope': str(
                getattr(plan, 'cache_scope', 'official_shared')
                or 'official_shared'),
            'credit_cost': float(
                getattr(plan, 'credit_cost', 0.0) or 0.0),
            'performance_mode': str(plan.performance_mode or ''),
            'features': list(plan.features or ()),
            'components': [
                {'kind': str(component.kind), 'text': str(component.text)}
                for component in (plan.components or ())
            ],
            'truncated': bool(plan.truncated),
            'raw_length': int(plan.raw_length or 0),
            'line_override_id': prompt_override_id(plan),
            'profile_source': profile_source(oid),
            'playback_effect': (
                dict(effect) if isinstance(effect, dict) else {}),
            'source': str(source or ''),
            'duration': float(duration or 0.0),
            'estimated_credits': float(
                credit_meter.credits_for_text(plan.speech_text or '')),
            'chunk_count': len(split_tts_chunks(plan.speech_text or '')),
            'meta': dict(meta or {}),
            'take_revision': int(
                (meta or {}).get('local_take_revision') or 0),
            'can_regenerate_personal': bool(
                plan.provider == 'user' and user_engine is not None),
            'created_at': time.time(),
        }
        with current_line_lock:
            current_line_holder['snapshot'] = snapshot
        playback_control.emit_event(
            'current_line', enabled=control_enabled,
            **playback_control.public_line_event(snapshot))
        return snapshot

    def play_wave(arr):
        if (not player or cancel.is_set() or playback_interrupt.is_set()
                or arr is None or not len(arr)):
            return False
        with playback_lock:
            if cancel.is_set() or playback_interrupt.is_set():
                return False
            return player.play(
                fade(arr, FADE_MS, eng.sr), playback_cancel)

    def apply_playback_speed(arr):
        speed = runtime_paths.playback_speed()
        if abs(speed - 1.0) < 0.005:
            return arr
        try:
            return playback_speed.change_speed(arr, speed, eng.sr)
        except Exception as exc:
            print('  [语速处理失败] %.2fx：%s，使用原速播放'
                  % (speed, str(exc)[:70]), flush=True)
            return arr

    def wait_for_playback_tail():
        """Wait for the output buffer to drain after the final audio block."""
        latency = float(getattr(player, 'latency_seconds', 0.08) or 0.08)
        wait = max(0.03, min(0.25, latency + 0.03))
        deadline = time.time() + wait
        while time.time() < deadline:
            if cancel.is_set() or playback_interrupt.is_set():
                return False
            time.sleep(0.01)
        return not (cancel.is_set() or playback_interrupt.is_set())

    def maybe_request_auto_advance(snapshot, played):
        """Publish one auto-advance request only after this line fully plays."""
        if (not played or not snapshot
                or not runtime_paths.auto_play_enabled()):
            return False
        if cancel.is_set() or playback_interrupt.is_set():
            return False
        with current_line_lock:
            live_snapshot = current_line_holder.get('snapshot')
            still_current = bool(
                live_snapshot
                and int(live_snapshot.get('id') or 0)
                == int(snapshot.get('id') or 0))
        if not still_current or not wait_for_playback_tail():
            return False
        dialog_at = int(snapshot.get('dialog_at') or 0)
        if dialog_at <= 0:
            return False
        with auto_advance_lock:
            if int(auto_advance_state.get('dialog_at') or 0) == dialog_at:
                return False
            try:
                playback_control.write_auto_advance_request(
                    runtime_paths.user_data_dir(), dialog_at,
                    snapshot_id=snapshot.get('id') or 0)
            except Exception as exc:
                print('  [自动播放请求失败] %s'
                      % str(exc)[:80], flush=True)
                return False
            auto_advance_state['dialog_at'] = dialog_at
        print('  [自动播放] 本句播放完成，请求推进一步', flush=True)
        return True

    def skip_combat_talk(scene_name, text, art=''):
        if not combat_filter.should_skip_combat_talk(
                scene_name, text, state.get('combat_skip_texts') or set(), art):
            return False
        stats['skip'] += 1
        return True

    def stabilize_voice(arr, text, instruction, vid, settings_oid,
                        label, slot, expected_gender='', cache_identity='',
                        prompt_policy_version='p2',
                        generation_ticket=''):
        def inspect_voice(candidate):
            probe = audio_quality.voice_shift_info(
                candidate, eng.sr, text, expected_gender=expected_gender)
            segment = audio_quality.segment_voice_drift(
                candidate, eng.sr, expected_gender=expected_gender)
            timbre = audio_quality.timbre_shift_info(candidate, eng.sr)
            probe['segment'] = segment
            probe['timbre'] = timbre
            if segment.get('shifted'):
                probe['segment_shifted'] = True
                probe['shifted'] = True
                probe['reason'] = segment.get('reason') or 'segment_voice_drift'
            if timbre.get('shifted'):
                probe['timbre_shifted'] = True
                probe['shifted'] = True
                probe['reason'] = timbre.get('reason') or 'spectral_timbre_drift'
            try:
                ratio_score = abs(np.log(max(probe.get('ratio') or 1.0, 1e-6)))
            except Exception:
                ratio_score = 0.0
            probe['score'] = max(
                ratio_score,
                float(segment.get('score') or 1.0),
                float(timbre.get('score') or 1.0))
            return probe

        probe = inspect_voice(arr)
        if not probe.get('shifted'):
            return arr
        reason = {
            'female_to_male': '后半句突然偏低',
            'male_to_female': '后半句突然偏高',
            'segment_voice_drift': '段落间音色明显漂移',
            'spectral_timbre_drift': '频谱/音色特征明显变化',
        }.get(probe.get('reason'), '疑似换声')
        if probe.get('timbre_shifted'):
            timbre = probe.get('timbre') or {}
            print('  [音色检查] %s 频谱质心 %.0f ~ %.0f Hz，%s，重新生成'
                  % (label, timbre.get('min_hz') or 0,
                     timbre.get('max_hz') or 0, reason), flush=True)
        elif probe.get('segment_shifted'):
            segment = probe.get('segment') or {}
            print('  [音色检查] %s 分段基频 %.0f ~ %.0f Hz，%s，重新生成'
                  % (label, segment.get('min_hz') or 0,
                     segment.get('max_hz') or 0, reason), flush=True)
        else:
            print('  [音色检查] %s 前后半句基频 %.0f -> %.0f Hz，%s，重新生成'
                  % (label, probe.get('first_hz') or 0,
                     probe.get('second_hz') or 0, reason), flush=True)
        retry_instruction = ((instruction or '') +
                             '；保持整句前后完全相同的音色和年龄感，不要中途换声').strip('；')
        current = arr
        best = arr
        best_probe = probe
        best_score = float(probe.get('score') or 0.0)
        deadline = time.time() + 12.0
        for attempt in range(2):
            if time.time() >= deadline:
                break
            try:
                with slot:
                    current = eng.synth_chunked(
                        text, instruction=retry_instruction, voice_id=vid,
                        voice_settings=voice_settings_for(settings_oid),
                        identity=cache_identity or settings_oid,
                        prompt_policy_version=prompt_policy_version,
                        generation_ticket=generation_ticket)
            except Exception as e:
                history_id = eng.history_item_id_from_error(e)
                if history_id:
                    if len(split_tts_chunks(text)) > 1:
                        print('  [音色重试放弃] %s 多段任务中断于 %s，不重复提交'
                              % (label, history_id), flush=True)
                        continue
                    current = eng.recover_history_audio(history_id, max_wait=4.0)
                    if current is not None:
                        print('  [音色恢复] %s 读取已保存任务 %s'
                              % (label, history_id), flush=True)
                    else:
                        print('  [音色重试放弃] %s 历史音频未就绪，不重复提交'
                              % label, flush=True)
                        continue
                elif is_transient_cloud_error(e):
                    delay = cloud_retry_delay(e, attempt, base=0.8, cap=3.0)
                    if delay > MAX_REALTIME_RETRY_WAIT or time.time() + delay >= deadline:
                        print('  [音色重试放弃] %s 服务端要求等待 %.1fs'
                              % (label, delay), flush=True)
                        continue
                    print('  [音色重试等待] %s %.1fs 后重试' % (label, delay),
                          flush=True)
                    time.sleep(delay)
                    continue
                else:
                    print('  [音色重试失败] %s: %s' % (label, str(e)[:70]),
                          flush=True)
                    continue
            if current is None or not len(current):
                continue
            probe = inspect_voice(current)
            score = float(probe.get('score') or 0.0)
            if score < best_score:
                best, best_probe, best_score = current, probe, score
            if not probe.get('shifted'):
                print('  [音色检查] %s 重试后通过（%.0f -> %.0f Hz）'
                      % (label, probe.get('first_hz') or 0,
                         probe.get('second_hz') or 0), flush=True)
                return current
        best_timbre = best_probe.get('timbre') or {}
        best_segment = best_probe.get('segment') or {}
        if best_timbre.get('shifted'):
            detail = '频谱 %.0f ~ %.0f Hz' % (
                best_timbre.get('min_hz') or 0,
                best_timbre.get('max_hz') or 0)
        else:
            detail = '分段 %.0f ~ %.0f Hz' % (
                best_segment.get('min_hz') or 0,
                best_segment.get('max_hz') or 0)
        print('  [音色检查] %s 无完全稳定版本，回退到漂移最小版本（%s）'
              % (label, detail), flush=True)
        return best

    def worker():
        while True:
            item = q.get()
            if item is None:
                break
            cancel.clear()
            playback_interrupt.clear()
            speaker, text, t_emit, face, scene_name, art_obj, prev_spk, prev_text, \
                scene_spk, scene_oid, scene_text, scene_confidence, inner_thought, \
                prefetch_hint, event_seq, located_script, located_index = item
            cleaned = clean_text(text)
            speech_source = clean_speech_text(text) or cleaned
            state['script_variant'] = text_normalizer.script_variant(
                speech_source)
            large_text = audio_effects.has_large_text_tag(text)
            small_text = audio_effects.has_small_text_tag(text)
            if not cleaned:
                continue
            if nonhuman_filter.should_skip(art_obj, speaker):
                stats['skip'] += 1
                continue
            if skip_combat_talk(scene_name, cleaned, art_obj):
                continue
            if audio_quality.is_punctuation_only(cleaned):
                print('[跳过] 纯标点无有效文字：%s' % cleaned[:12], flush=True)
                stats['skip'] += 1
                continue

            lag = time.time() - t_emit

            # ① 缓存命中：实时、预读共用同一身份解析器。
            voice_match = None
            free_player_desc = (not speaker and scene_name == 'Free')
            learned_spk = (
                '' if scene_override_oid
                else (state.get('event_spk_by_text') or {}).get(cleaned))
            decision = identity.resolve(
                speaker=speaker,
                observed_speaker=learned_spk or '',
                scene_role_id=scene_oid or '',
                scene_speaker=scene_spk or '',
                scene_confidence=scene_confidence,
                art_id=art_obj,
                learned_art_to_oid=state.get('event_art_to_oid') or {},
                allow_generic=False,
            )
            oid = decision.role_id or None
            if free_player_desc:
                # 自由互动里的无说话人描述始终是主角视角；场景索引也不能改写身份。
                oid = role_from_speaker('赵活') or role_from_any('player')
            elif not oid and art_obj:
                voice_match = portrait_voice.resolve(
                    art_obj, obj, speaker=(speaker or '').split(',')[0])
                if voice_match:
                    oid = voice_match.get('target_oid')
            if not oid:
                decision = identity.resolve(
                    speaker=speaker,
                    observed_speaker=learned_spk or '',
                    scene_role_id=scene_oid or '',
                    scene_speaker=scene_spk or '',
                    scene_confidence=scene_confidence,
                    art_id=art_obj,
                    learned_art_to_oid=state.get('event_art_to_oid') or {},
                    allow_generic=True,
                )
                oid = decision.role_id or None
            info = (obj.get(oid) or {}) if oid else {}
            if art_obj:
                log_portrait_voice(art_obj, info,
                                   portrait_source(art_obj, voice_match))
            lookup_text = scene_lookup_text(cleaned, scene_text)
            fallback_name = ''
            if not oid:
                # 没有说话人：自由活动的互动描述是主角视角 → 赵活；其余用旁白。
                # 但如果台词明明有说话人却无法解析，宁可跳过也不能错配旁白。
                if speaker:
                    print('  [未匹配] 说话人无法识别，跳过：%s / %s'
                          % (speaker, cleaned[:16]), flush=True)
                    stats['skip'] += 1
                    continue
                if scene_name == 'Free':
                    oid = role_from_speaker('赵活') or role_from_any('player')
                    fallback_name = '赵活'
                else:
                    oid = role_from_speaker('旁白') or role_from_any('Narrative')
                    fallback_name = '旁白'
                info = (obj.get(oid) or {}) if oid else {}
                if not oid or not (info.get('cloud_voice_id') or ''):
                    stats['skip'] += 1
                    continue

            info_oid = obj.get(oid) or {}
            if voice_match:
                # 相似立绘只决定借用谁的声线；缓存元数据仍应记录
                # 目标角色名，避免 scholar1 之类的立绘 ID 无法回查身份。
                cache_spk = (info_oid.get('speaker') or speaker
                             or scene_spk or art_obj)
            else:
                cache_spk = ((state.get('observed_oid') or {}).get(oid)
                             or (state.get('observed') or {}).get(info_oid.get('speaker') or '')
                             or scene_spk or speaker or fallback_name)
            prompt_speaker = '' if fallback_name else speaker
            resolved_script, resolved_index = resolved_scene_context(
                located_script, located_index)
            if not scene_text_matches_event(cleaned, scene_text):
                resolved_script, resolved_index = '', -1
            plan = build_plan_safe(
                '实时',
                lookup_text, prompt_speaker, info_oid, oid,
                art_id=art_obj, face=face or None,
                prev_spk=prev_spk, prev_text=prev_text,
                free_player_desc=free_player_desc,
                speech_text_source=speech_source,
                inner_thought=inner_thought,
                large_text=large_text,
                small_text=small_text,
                resolved_script=resolved_script,
                resolved_index=resolved_index)
            if plan is None:
                stats['skip'] += 1
                continue
            oid, info_oid, cache_spk = apply_remote_plan_identity(
                plan, oid, info_oid, cache_spk, obj)
            spec, ins, speech_text = plan.spec, plan.instruction, plan.speech_text
            style = plan.style
            settings = plan.settings
            gen_tag = plan.generation_tag
            cache_key = plan.cache_key
            vtag = voice_tag(info_oid)
            vid = plan.voice_id
            if not vid:
                print('  [跳过] %s 没有云端音色' % (info_oid.get('speaker') or oid), flush=True)
                stats['skip'] += 1
                continue
            if fallback_name:
                print('  [无说话人] 用%s音色：%s' % (fallback_name, cleaned[:14]), flush=True)

            # ① 缓存命中（带生成参数指纹）：直接播
            hit = recent_audio.get(cache_key)
            if hit and not planned_record_ok(
                    hit, plan, speaker or cache_spk):
                recent_audio.pop(cache_key, None)
                hit = None
            if not (hit and os.path.exists(hit[0])):
                hit = find_planned_cached(
                    plan, cache_spk,
                    allow_aliases=not bool(voice_match))
            # stable key 已由 plan 校验；预读缓存命中时不能因事件延迟误跳过。
            if should_skip_stale_event(
                    lag, bool(hit), grace_active=time.time() <= grace_until):
                print('[跳过] %s 已过期 %.1fs（无可用缓存）'
                      % (cleaned[:12], lag), flush=True)
                stats['skip'] += 1
                continue
            if hit:
                recent_audio.set(cache_key, hit)
                path, meta = hit
                stats['hit'] += 1
                user_cache_hit = plan.provider == 'user'
                if user_cache_hit:
                    stats['user_cache'] += 1
                    if user_meter is not None:
                        user_meter.record_cache_hit()
                        user_meter.write_status(active=True)
                meter.record_cache_hit()
                cache_origin = meta.get('cache_origin') or 'unknown'
                cache_label = '用户音色缓存' if user_cache_hit else '本地缓存'
                console_style.print_current_text(
                    cleaned, color_enabled, status=cache_label,
                    tag=current_line_content_tag(plan))
                emo = meta.get('emo') or spec.get('emotion')
                inten = meta.get('intensity') or spec.get('intensity')
                effect = playback_effect_for_plan(
                    plan, effect_profiles, line_effect_profiles, oid,
                    inner_thought=inner_thought,
                    art_id=art_obj or '',
                    portrait_profiles=portrait_effect_profiles,
                    large_text=large_text,
                    scene_profiles=scene_effect_profiles,
                    script=resolved_script,
                    line_index=resolved_index)
                local_snapshot = publish_current_line(
                    plan, cleaned, speaker, cache_spk, oid, art_obj,
                    face, inner_thought, effect,
                    ('user-cache' if user_cache_hit else 'local-cache'),
                    meta.get('dur') or 0.0, meta,
                    event_seq=event_seq,
                    dialog_at=int(round(t_emit * 1000.0)))
                fx = (' [音效=%s]' % audio_effects.profile_name(effect)) if effect else ''
                if args.verbose:
                    print('[%s] %s %s%s %s %s %s  ♪ %.1fs'
                          % (cache_label,
                             emotion_label(emo, inten), face_label(style),
                             fx, vtag, speaker or cache_spk or '旁白',
                             cleaned[:14], meta.get('dur', 0)),
                          flush=True)
                played = False
                if player:
                    try:
                        data, _ = sf.read(path, dtype='float32')
                        if data.ndim > 1:
                            data = data.mean(axis=1)
                        data = apply_playback_speed(data)
                        data = audio_effects.process_for_playback(
                            data.astype(np.float32), eng.sr, effect, text=cleaned)
                        data = audio_effects.apply_output_gain(
                            data, runtime_paths.playback_volume_percent())
                        played = play_wave(data.astype(np.float32))
                    except Exception as e:
                        print('  [缓存播放失败] %s: %s' % (cleaned[:12], str(e)[:60]), flush=True)
                maybe_request_auto_advance(local_snapshot, played)
                try:
                    render_log.log(
                        # 本机磁盘命中，本次没有访问网关；cache_origin
                        # 仅说明音频最初来自云端还是本地。
                        src='local-cache',
                        cache_origin=cache_origin,
                        cache_location='local',
                        cache_path='local',
                        gateway_cache_status='not-requested',
                        key=cache_key,
                        spk=speaker or cache_spk,
                        oid=oid, ref=vid, design=info_oid.get('design', ''),
                        dur=meta.get('dur', 0), text=cleaned[:120],
                        script=resolved_script, art=art_obj or '',
                        line_index=resolved_index,
                        content_scope=plan.content_scope,
                        official_match_reason=plan.official_match_reason,
                        classification_policy=plan.classification_policy,
                        generation_allowed=plan.generation_allowed,
                        voice_slot=info_oid.get('cloud_slot') or '',
                        voice_name=slot_names.get(
                            info_oid.get('cloud_slot') or '', ''),
                        generation_tag=meta.get('generation_tag') or gen_tag,
                        billable_units=0, credits=0,
                        credit_source=plan_credit_source(
                            plan, user_voice=user_cache_hit),
                        emotion=emo, intensity=inten, face=face,
                        profile_source=profile_source(oid),
                        portrait_match=voice_match
                        or info_oid.get('portrait_match') or {})
                except Exception:
                    pass
                continue

            if not getattr(plan, 'generation_allowed', True):
                stats['skip'] += 1
                print(
                    '  [跳过] 原版上下文无法确认，未提交云端生成：%s'
                    % cleaned[:18], flush=True)
                continue

            request_started = time.time()
            claim, claim_owner = claim_generation(cache_key)
            reused_claim = not claim_owner
            reused_claim_status = ''
            if not claim_owner:
                claim_status = runtime_cache.wait_for_claim_result(
                    claim, 45.0)
                if claim_status == 'timeout':
                    pf_metrics.record_miss('prefetch_claim_timeout')
                    print('  [实时等待] 同一句请求超时：%s' % cleaned[:14], flush=True)
                    continue
                if claim_status == 'retry':
                    # 预读在等待并发槽位时可能已被窗口清理；当前句
                    # 到达后必须重新取得 claim，不能直接跳过播放。
                    claim, claim_owner = claim_generation(cache_key)
                    reused_claim = not claim_owner
                    if claim_owner:
                        print('  [实时接管] 预读已取消，当前句重新生成：%s'
                              % cleaned[:14], flush=True)
                    else:
                        claim_status = runtime_cache.wait_for_claim_result(
                            claim, 45.0)
                        if claim_status == 'timeout':
                            pf_metrics.record_miss('prefetch_claim_timeout')
                            print('  [实时等待] 同一句请求超时：%s'
                                  % cleaned[:14], flush=True)
                            continue
                        if claim_status == 'retry':
                            pf_metrics.record_miss('prefetch_claim_retry')
                            continue
                if not claim_owner:
                    chunks = [claim['result']]
                    reused_claim_status = claim.get('cache_status', '')
                    recovered_from_history = True
                    err = ''
                    err_context = ''

            pf_metrics.record_miss(
                'prefetch_in_flight' if reused_claim
                else (prefetch_hint or 'not_planned'))

            log_name = (speaker or cache_spk or locals().get('fallback_name')
                        or info_oid.get('speaker') or oid or '旁白')
            t0 = time.time()
            chunk_texts = split_tts_chunks(speech_text)
            if len(chunk_texts) > 1:
                print('[分句合成] %d 段 %s' % (len(chunk_texts), cleaned[:14]), flush=True)
            if claim_owner:
                chunks = []
                err = ''
                err_context = ''
                recovered_from_history = False
            gateway_cache_status = ''
            for attempt in range(4 if claim_owner else 0):
                if cancel.is_set():
                    break
                chunks = []
                try:
                    with realtime_slots:
                        if len(chunk_texts) > 1:
                            arr = eng.synth_chunked(
                                speech_text, instruction=ins or None, voice_id=vid,
                                voice_settings=settings,
                                identity=plan.cache_identity, style=style,
                                prompt_policy_version=plan.prompt_policy_version,
                                generation_ticket=plan.generation_ticket)
                            if arr is not None and len(arr):
                                chunks = [arr]
                        else:
                            for piece in eng.synth_stream(
                                    speech_text, instruction=ins or None, voice_id=vid,
                                    voice_settings=settings,
                                    identity=plan.cache_identity, style=style,
                                    prompt_policy_version=plan.prompt_policy_version,
                                    generation_ticket=plan.generation_ticket):
                                if cancel.is_set():
                                    break
                                chunks.append(piece)
                    err = ''
                    gateway_cache_status = getattr(
                        eng, 'last_cache_status', '')
                    break
                except Exception as e:
                    err = str(e)
                    err_context = cloud_error_summary(e)
                    history_id = eng.history_item_id_from_error(e)
                    if history_id and len(chunk_texts) > 1:
                        print('  [实时放弃] 多段任务中断于 %s；不拼接单段结果，也不重复提交'
                              % history_id, flush=True)
                        break
                    if history_id:
                        print('  [实时恢复] 已有云端任务 %s，读取保存的音频' % history_id,
                              flush=True)
                        recovered = eng.recover_history_audio(history_id, max_wait=5.0)
                        if recovered is not None:
                            chunks = [recovered]
                            recovered_from_history = True
                            err = ''
                            break
                        print('  [实时放弃] 历史音频未就绪；不重复提交，避免重复计费',
                              flush=True)
                        break
                    if is_transient_cloud_error(e) and attempt < 3:
                        delay = cloud_retry_delay(e, attempt, base=1.2, cap=6.0)
                        if delay > MAX_REALTIME_RETRY_WAIT:
                            print('  [实时放弃] 服务端要求等待 %.1fs，超过实时上限'
                                  % delay, flush=True)
                            break
                        print('  [实时重试] 云端临时故障，%.1fs 后重试（%d/3）：%s'
                              % (delay, attempt + 1, cleaned[:14]), flush=True)
                        time.sleep(delay)
                        continue
                    break
            if cancel.is_set():
                if claim_owner:
                    finish_generation(claim, error=RuntimeError('realtime cancelled'))
                continue
            if err:
                print('  [失败] %s: %s' % (cleaned[:12], err_context or err[:80]),
                      flush=True)
                if claim_owner:
                    finish_generation(claim, error=RuntimeError(err))
                continue
            if not chunks:
                if claim_owner:
                    finish_generation(claim, error=RuntimeError('empty realtime audio'))
                continue
            arr = np.concatenate(chunks)
            if len(arr) < int(eng.sr * MIN_AUDIO_SECONDS):
                print('  [丢弃] 合成结果过短：%s' % cleaned[:14], flush=True)
                if claim_owner:
                    finish_generation(claim, error=RuntimeError('short realtime audio'))
                continue
            if VOICE_CHECK_ENABLED and not recovered_from_history:
                arr = stabilize_voice(
                    arr, cleaned, ins, vid, oid,
                    '实时 ' + cleaned[:12], realtime_slots,
                    expected_gender=info_oid.get('gender') or '',
                    cache_identity=plan.cache_identity,
                    prompt_policy_version=plan.prompt_policy_version,
                    generation_ticket=plan.generation_ticket)
            if arr is None:
                if claim_owner:
                    finish_generation(claim, error=RuntimeError('voice stabilization failed'))
                continue
            if cancel.is_set():
                if claim_owner:
                    finish_generation(claim, error=RuntimeError('realtime cancelled'))
                continue
            if claim_owner:
                finish_generation(
                    claim, result=arr, cache_status=gateway_cache_status)
            dur = len(arr) / eng.sr
            cost = time.time() - (request_started if reused_claim else t0)

            # ③ 新生成才入库和计费；复用线程结果由 owner 完成这些工作。
            key = plan.cache_key
            is_user_voice = plan.provider == 'user'
            usage = None
            if not reused_claim:
                try:
                    filename = readable_filename(info_oid.get('speaker') or log_name,
                                                  cleaned, key)
                    sf.write(os.path.join(AUDIO, filename), arr, eng.sr, subtype='PCM_16')
                    bank.add_key(key, cache_spk, lookup_text, filename, dur, style=style,
                                 extra={'eng': 'breeze',
                                    'cache_origin': (
                                        'user' if is_user_voice else 'cloud'),
                                    'emo': spec['emotion'],
                                    'chunks': len(chunk_texts),
                                    'chunk_pause_version': CHUNK_PAUSE_VERSION if len(chunk_texts) > 1 else 0,
                                        'performance_mode': (
                                            plan.performance_mode
                                            or cache_resolver.performance_mode(oid)),
                                    'generation_tag': gen_tag,
                                    'model_id': eng.model, 'language_code': eng.language,
                                    'rt': 1, 'engine': 'cloud', 'ref': vid,
                                    'oid': oid, 'art': art_obj,
                                    'voice_slot': info_oid.get('cloud_slot') or '',
                                    'voice_name': slot_names.get(info_oid.get('cloud_slot') or '', ''),
                                    'prompt_features': list(plan.features),
                                    'prompt_components': [
                                        {'kind': c.kind, 'text': c.text}
                                        for c in plan.components],
                                    'prompt_truncated': plan.truncated,
                                    'prompt_raw_length': plan.raw_length,
                                    'emotion': spec.get('emotion'),
                                    'intensity': spec.get('intensity'),
                                    'face': face,
                                    'profile_source': profile_source(oid),
                                    'line_override_id': prompt_override_id(plan),
                                    'prompt_policy_version': plan.prompt_policy_version})
                    usage = {
                        'units': 0, 'credits': 0.0,
                        'source': 'user-voice', 'key': key,
                        'duration': float(dur),
                    }
                    if is_user_voice and user_meter is not None:
                        usage = user_meter.record_generation(
                            speech_text, source='realtime', key=key,
                            duration=dur)
                        user_meter.write_status(active=True)
                    elif not is_user_voice:
                        usage = (
                            meter.record_generation(
                                speech_text, source='realtime', key=key,
                                duration=dur)
                            if gateway_cache_status != 'hit' else {
                                'units': 0, 'credits': 0.0,
                                'source': 'gateway-cache', 'key': key,
                                'duration': float(dur),
                            })
                    if is_user_voice:
                        stats['user'] += 1
                    elif gateway_cache_status == 'hit':
                        stats['hit'] += 1
                        meter.record_cache_hit()
                    else:
                        stats['gen'] += 1
                    recent_audio.set(cache_key, (
                        os.path.join(AUDIO, filename),
                        {'dur': round(dur, 2),
                         'cache_origin': (
                             'user' if is_user_voice else 'cloud'),
                         'emo': spec.get('emotion'),
                         'intensity': spec.get('intensity'),
                         'performance_mode': (
                             plan.performance_mode
                             or cache_resolver.performance_mode(oid)),
                         'generation_tag': gen_tag}))
                except Exception as e:
                    print('  [入库失败] %s: %s' % (cleaned[:12], str(e)[:60]), flush=True)
                    continue
            else:
                stats['reuse'] += 1
                meter.record_reuse()
                try:
                    render_log.log(
                        src='reuse', key=cache_key, spk=speaker or cache_spk,
                        oid=oid, ref=vid, design=info_oid.get('design', ''),
                        dur=round(dur, 2), text=cleaned[:120],
                        script=resolved_script, art=art_obj or '',
                        line_index=resolved_index,
                        content_scope=plan.content_scope,
                        official_match_reason=plan.official_match_reason,
                        classification_policy=plan.classification_policy,
                        generation_allowed=plan.generation_allowed,
                        voice_slot=info_oid.get('cloud_slot') or '',
                        voice_name=slot_names.get(
                            info_oid.get('cloud_slot') or '', ''),
                        generation_tag=gen_tag, billable_units=0, credits=0,
                        credit_source=plan_credit_source(
                            plan, user_voice=is_user_voice),
                        cache_origin=(
                            'user' if is_user_voice else 'cloud'),
                        cache_location='memory',
                        cache_path='reuse',
                        gateway_cache_status=(reused_claim_status
                                              or 'unknown'),
                        emotion=spec.get('emotion'),
                        intensity=spec.get('intensity'), face=face,
                        profile_source=profile_source(oid),
                        portrait_match=voice_match
                        or info_oid.get('portrait_match') or {})
                except Exception:
                    pass

            stored_hit = bank.get_key(cache_key)
            current_meta = stored_hit[1] if stored_hit else {}
            effect = playback_effect_for_plan(
                plan, effect_profiles, line_effect_profiles, oid,
                inner_thought=inner_thought,
                art_id=art_obj or '',
                portrait_profiles=portrait_effect_profiles,
                large_text=large_text,
                scene_profiles=scene_effect_profiles,
                script=resolved_script,
                line_index=resolved_index)
            cloud_status = (
                reused_claim_status if reused_claim
                else gateway_cache_status)
            current_source = (
                'user-voice' if is_user_voice else
                ('gateway-cache' if cloud_status == 'hit' else 'cloud'))
            current_snapshot = publish_current_line(
                plan, cleaned, speaker, cache_spk, oid, art_obj,
                face, inner_thought, effect, current_source, dur,
                current_meta, event_seq=event_seq,
                dialog_at=int(round(t_emit * 1000.0)))
            fx = (' [音效=%s]' % audio_effects.profile_name(effect)) if effect else ''
            if is_user_voice or cloud_status == 'user':
                cloud_label = '用户音色'
            elif cloud_status == 'hit':
                cloud_label = '云端缓存'
            else:
                cloud_label = '云端生成'
            console_style.print_current_text(
                cleaned, color_enabled, status=cloud_label,
                tag=current_line_content_tag(plan))
            print('[%s] %s %s%s %s %s %.1fs音频  %s'
                  % (cloud_label,
                     emotion_label(spec.get('emotion'), spec.get('intensity')),
                     face_label(style), fx, vtag, log_name,
                     dur, cleaned[:14]), flush=True)
            played = False
            if player and not cancel.is_set():
                try:
                    play_arr = audio_effects.process_for_playback(
                        apply_playback_speed(arr),
                        eng.sr, effect, text=cleaned)
                    play_arr = audio_effects.apply_output_gain(
                        play_arr, runtime_paths.playback_volume_percent())
                    played = play_wave(play_arr)
                except Exception as e:
                    print('  [播放失败] %s: %s'
                          % (cleaned[:12], str(e)[:60]), flush=True)
            maybe_request_auto_advance(current_snapshot, played)
            if not reused_claim and is_user_voice and usage is not None:
                print_user_credit_generation(usage)
                refresh_user_balance_async()
            elif (not reused_claim and not is_user_voice
                    and gateway_cache_status != 'hit'):
                print_credit_generation(usage)

            if not reused_claim:
                try:
                    render_log.log(
                                   src=('user-voice' if is_user_voice else
                                        ('gateway-cache'
                                         if gateway_cache_status == 'hit'
                                         else 'cloud')),
                                   cache_origin=(
                                       'user' if is_user_voice else 'cloud'),
                                   cache_location='local',
                                   cache_path=(
                                       'user' if is_user_voice else
                                       ('gateway'
                                        if gateway_cache_status
                                        else 'direct')),
                                   gateway_cache_status=(
                                       gateway_cache_status or 'not-requested'),
                                   prefetch_miss_reason=(
                                       prefetch_hint
                                       if gateway_cache_status != 'hit' else ''),
                                   key=key, spk=cache_spk or speaker, oid=oid,
                                   ref=vid, design=info_oid.get('design', ''), instr=ins,
                                   dur=round(dur, 2), text=cleaned[:120],
                                   script=resolved_script,
                                   line_index=resolved_index,
                                   content_scope=plan.content_scope,
                                   official_match_reason=(
                                       plan.official_match_reason),
                                   classification_policy=(
                                       plan.classification_policy),
                                   generation_allowed=plan.generation_allowed,
                                   art=art_obj or '',
                                   voice_slot=info_oid.get('cloud_slot') or '',
                                   voice_name=slot_names.get(info_oid.get('cloud_slot') or '', ''),
                                   generation_tag=gen_tag,
                                   billable_units=usage['units'],
                                   credits=usage['credits'],
                                    credit_source=plan_credit_source(
                                        plan, user_voice=is_user_voice),
                                   prompt_features=list(plan.features),
                                   prompt_components=[
                                       {'kind': c.kind, 'text': c.text}
                                       for c in plan.components],
                                   prompt_truncated=plan.truncated,
                                   prompt_raw_length=plan.raw_length,
                                   emotion=spec.get('emotion'),
                                   intensity=spec.get('intensity'),
                                   face=face,
                                   profile_source=profile_source(oid),
                                   line_override_id=prompt_override_id(plan),
                                   prompt_policy_version=plan.prompt_policy_version,
                                   portrait_match=voice_match or info_oid.get('portrait_match') or {})
                except Exception:
                    pass

    def snapshot_for_command(snapshot_id):
        with current_line_lock:
            snapshot = current_line_holder.get('snapshot')
            if not snapshot:
                return None
            if snapshot_id and int(snapshot.get('id') or 0) != int(snapshot_id):
                return None
            return dict(snapshot)

    def acquire_regeneration_claim(key):
        deadline = time.time() + 45.0
        while time.time() < deadline:
            with generation_claims_lock:
                existing = generation_claims.get(key)
                if existing is None or existing.get('event').is_set():
                    if existing is not None:
                        generation_claims.pop(key, None)
                    claim = {
                        'event': threading.Event(),
                        'result': None,
                        'error': None,
                        'cache_status': '',
                        'owner': True,
                        'finished_at': 0.0,
                    }
                    generation_claims[key] = claim
                    return claim
            existing.get('event').wait(min(0.5, max(0.0, deadline - time.time())))
        return None

    def synthesize_snapshot(snapshot):
        chunks = split_tts_chunks(snapshot.get('speech_text') or '')
        last_error = None
        for attempt in range(4):
            try:
                with realtime_slots:
                    if len(chunks) > 1:
                        arr = eng.synth_chunked(
                            snapshot['speech_text'],
                            instruction=snapshot.get('instruction') or None,
                            voice_id=snapshot['voice_id'],
                            voice_settings=snapshot.get('settings') or {},
                            identity=snapshot.get('cache_identity') or '',
                            style=snapshot.get('style') or '',
                            prompt_policy_version=(
                                snapshot.get('prompt_policy_version') or 'p2'),
                            generation_ticket=(
                                snapshot.get('generation_ticket') or ''))
                    else:
                        pieces = []
                        for piece in eng.synth_stream(
                                snapshot['speech_text'],
                                instruction=snapshot.get('instruction') or None,
                                voice_id=snapshot['voice_id'],
                                voice_settings=snapshot.get('settings') or {},
                                identity=snapshot.get('cache_identity') or '',
                                style=snapshot.get('style') or '',
                                prompt_policy_version=(
                                    snapshot.get('prompt_policy_version')
                                    or 'p2'),
                                generation_ticket=(
                                    snapshot.get('generation_ticket') or '')):
                            pieces.append(piece)
                        arr = np.concatenate(pieces) if pieces else None
                if arr is None or not len(arr):
                    raise RuntimeError('生成结果为空')
                return arr, len(chunks)
            except Exception as exc:
                last_error = exc
                history_id = eng.history_item_id_from_error(exc)
                if history_id:
                    if len(chunks) > 1:
                        raise
                    recover = getattr(
                        user_engine, 'recover_history_audio', None)
                    recovered = (
                        recover(history_id, max_wait=5.0)
                        if recover else None)
                    if recovered is not None:
                        return recovered, len(chunks)
                    raise
                if is_transient_cloud_error(exc) and attempt < 3:
                    delay = cloud_retry_delay(
                        exc, attempt, base=1.2, cap=6.0)
                    time.sleep(delay)
                    continue
                raise
        raise last_error or RuntimeError('重新生成失败')

    def regenerate_loop():
        while True:
            cmd = regenerate_q.get()
            command_id = str(cmd.get('id') or '')
            snapshot = snapshot_for_command(
                int(cmd.get('snapshot_id') or 0))
            if not snapshot:
                playback_control.emit_event(
                    'regenerate_error', enabled=control_enabled,
                    command_id=command_id,
                    message='当前台词已经变化，请重新点击。')
                continue
            if snapshot.get('provider') != 'user' or user_engine is None:
                playback_control.emit_event(
                    'regenerate_error', enabled=control_enabled,
                    command_id=command_id,
                    message='只有使用个人音色的当前台词可以在本机重新生成。')
                continue
            key = str(snapshot.get('cache_key') or '')
            if not key:
                playback_control.emit_event(
                    'regenerate_error', enabled=control_enabled,
                    command_id=command_id, message='当前台词缺少缓存身份。')
                continue
            playback_control.emit_event(
                'regenerate_started', enabled=control_enabled,
                command_id=command_id, snapshot_id=snapshot['id'])
            # Stop the old local playback without cancelling a different
            # realtime generation that may already be running in worker().
            playback_interrupt.set()
            claim = acquire_regeneration_claim(key)
            if claim is None:
                playback_control.emit_event(
                    'regenerate_error', enabled=control_enabled,
                    command_id=command_id,
                    message='当前台词仍在生成，请稍后再试。')
                continue
            claim_published = False
            try:
                arr, chunk_count = synthesize_snapshot(snapshot)
                if len(arr) < int(eng.sr * MIN_AUDIO_SECONDS):
                    raise RuntimeError('生成音频过短')
                existing = bank.get_key(key)
                existing_meta = existing[1] if existing else dict(
                    snapshot.get('meta') or {})
                filename = (
                    existing_meta.get('f')
                    or readable_filename(
                        snapshot.get('voice_name')
                        or snapshot.get('cache_spk'),
                        snapshot.get('text') or '',
                        key))
                local_regenerate.replace_audio_file(
                    AUDIO, AUDIO_REGENERATED, filename,
                    arr, eng.sr, key=key)
                new_revision = local_regenerate.next_take_revision(
                    existing_meta)
                dur = len(arr) / float(eng.sr)
                spec = snapshot.get('spec') or {}
                extra = dict(snapshot.get('meta') or {})
                for base_field in ('k', 'f', 'spk', 'dur', 't', 's'):
                    extra.pop(base_field, None)
                extra.update({
                    'eng': 'breeze',
                    'cache_origin': 'user',
                    'emo': spec.get('emotion'),
                    'chunks': chunk_count,
                    'chunk_pause_version': (
                        CHUNK_PAUSE_VERSION if chunk_count > 1 else 0),
                    'performance_mode': snapshot.get('performance_mode') or '',
                    'generation_tag': snapshot.get('generation_tag') or '',
                    'model_id': eng.model,
                    'language_code': eng.language,
                    'rt': 1,
                    'engine': 'cloud',
                    'ref': snapshot.get('voice_id') or '',
                    'oid': snapshot.get('oid') or '',
                    'art': snapshot.get('art_id') or '',
                    'voice_slot': snapshot.get('voice_slot') or '',
                    'voice_name': snapshot.get('voice_name') or '',
                    'prompt_features': list(snapshot.get('features') or []),
                    'prompt_components': list(
                        snapshot.get('components') or []),
                    'prompt_truncated': bool(snapshot.get('truncated')),
                    'prompt_raw_length': int(snapshot.get('raw_length') or 0),
                    'emotion': spec.get('emotion'),
                    'intensity': spec.get('intensity'),
                    'face': snapshot.get('face') or '',
                    'profile_source': snapshot.get('profile_source') or '',
                    'line_override_id': (
                        snapshot.get('line_override_id') or ''),
                    'prompt_policy_version': (
                        snapshot.get('prompt_policy_version') or 'p2'),
                    'local_take_revision': new_revision,
                    'regenerated_at': time.time(),
                })
                bank.add_key(
                    key, snapshot.get('cache_spk') or '',
                    snapshot.get('lookup_text') or '',
                    filename, dur, extra=extra,
                    style=snapshot.get('style') or '')
                stored = bank.get_key(key)
                new_meta = stored[1] if stored else extra
                recent_audio.pop(key, None)
                recent_audio.set(key, (stored[0] if stored else
                                       os.path.join(AUDIO, filename),
                                       new_meta))
                finish_generation(
                    claim, result=arr, cache_status='user')
                claim_published = True
                with generation_claims_lock:
                    if generation_claims.get(key) is claim:
                        generation_claims.pop(key, None)
                usage = {
                    'units': 0, 'credits': 0.0,
                    'source': 'user-regenerate', 'key': key,
                    'duration': dur,
                }
                if user_meter is not None:
                    usage = user_meter.record_generation(
                        snapshot.get('speech_text') or '',
                        source='regenerate', key=key, duration=dur)
                    user_meter.write_status(active=True)
                    refresh_user_balance_async()
                with current_line_lock:
                    live_snapshot = current_line_holder.get('snapshot')
                    still_current = bool(
                        live_snapshot
                        and int(live_snapshot.get('id') or 0)
                        == int(snapshot.get('id') or 0))
                    if still_current:
                        updated = dict(live_snapshot)
                        updated.update({
                            'meta': new_meta,
                            'take_revision': new_revision,
                            'duration': dur,
                            'source': 'user-regenerate',
                            'estimated_credits': float(
                                credit_meter.credits_for_text(
                                    updated.get('speech_text') or '')),
                        })
                        current_line_holder['snapshot'] = updated
                if still_current:
                    playback_control.emit_event(
                        'current_line', enabled=control_enabled,
                        **playback_control.public_line_event(updated))
                played = False
                if player and still_current:
                    effect = snapshot.get('playback_effect') or {}
                    try:
                        play_arr = audio_effects.process_for_playback(
                            apply_playback_speed(arr),
                            eng.sr, effect,
                            text=snapshot.get('text') or '')
                        play_arr = audio_effects.apply_output_gain(
                            play_arr,
                            runtime_paths.playback_volume_percent())
                        with playback_lock:
                            with current_line_lock:
                                live_now = current_line_holder.get('snapshot')
                                same_now = bool(
                                    live_now
                                    and int(live_now.get('id') or 0)
                                    == int(snapshot.get('id') or 0))
                            if (same_now and q.empty()
                                    and int(snapshot.get('event_seq') or 0)
                                    == int(arrival_seq['n'])):
                                playback_interrupt.clear()
                                played = bool(player.play(
                                    fade(play_arr, FADE_MS, eng.sr),
                                    playback_cancel))
                    except Exception as exc:
                        print('  [重新生成播放失败] %s'
                              % str(exc)[:80], flush=True)
                if played and still_current:
                    maybe_request_auto_advance(snapshot, True)
                try:
                    render_log.log(
                        src='user-regenerate',
                        cache_origin='user', cache_location='local',
                        cache_path='user',
                        gateway_cache_status='not-requested',
                        key=key, spk=snapshot.get('cache_spk') or '',
                        oid=snapshot.get('oid') or '',
                        ref=snapshot.get('voice_id') or '',
                        design=snapshot.get('design') or '',
                        instr=snapshot.get('instruction') or '',
                        dur=round(dur, 2),
                        text=(snapshot.get('text') or '')[:120],
                        script=snapshot.get('script') or '',
                        line_index=int(snapshot.get('line_index') or -1),
                        art=snapshot.get('art_id') or '',
                        voice_slot=snapshot.get('voice_slot') or '',
                        voice_name=snapshot.get('voice_name') or '',
                        generation_tag=snapshot.get('generation_tag') or '',
                        billable_units=usage.get('units', 0),
                        credits=usage.get('credits', 0.0),
                        credit_source='user',
                        prompt_features=list(snapshot.get('features') or []),
                        prompt_components=list(
                            snapshot.get('components') or []),
                        prompt_truncated=bool(snapshot.get('truncated')),
                        prompt_raw_length=int(
                            snapshot.get('raw_length') or 0),
                        emotion=spec.get('emotion'),
                        intensity=spec.get('intensity'),
                        face=snapshot.get('face') or '',
                        profile_source=snapshot.get('profile_source') or '',
                        line_override_id=(
                            snapshot.get('line_override_id') or ''),
                        prompt_policy_version=(
                            snapshot.get('prompt_policy_version') or 'p2'))
                except Exception:
                    pass
                print('  [重新生成] 已更新个人音色：%s（%.1fs）'
                      % ((snapshot.get('text') or '')[:18], dur), flush=True)
                if user_meter is not None:
                    print_user_credit_generation(usage)
                playback_control.emit_event(
                    'regenerate_done', enabled=control_enabled,
                    command_id=command_id,
                    snapshot_id=snapshot['id'],
                    take_revision=new_revision,
                    duration=round(dur, 2),
                    credits=float(usage.get('credits') or 0.0),
                    played=played,
                    stale=not still_current)
            except Exception as exc:
                if not claim_published:
                    finish_generation(claim, error=exc)
                    with generation_claims_lock:
                        if generation_claims.get(key) is claim:
                            generation_claims.pop(key, None)
                print('  [重新生成失败] %s'
                      % cloud_error_summary(exc), flush=True)
                playback_control.emit_event(
                    'regenerate_error', enabled=control_enabled,
                    command_id=command_id,
                    message=cloud_error_summary(exc))

    def feedback_loop():
        while True:
            cmd = feedback_q.get()
            command_id = str(cmd.get('id') or '')
            snapshot = snapshot_for_command(
                int(cmd.get('snapshot_id') or 0))
            try:
                if not snapshot:
                    raise RuntimeError('当前台词已经变化，请重新标记。')
                if gateway_eng is None:
                    raise RuntimeError('当前未连接云端服务，无法提交问题标记。')
                payload = playback_control.build_problem_report_payload(
                    snapshot, cmd.get('reason'), cmd.get('note') or '')
                result = gateway_eng.report_problem(payload)
                playback_control.emit_event(
                    'feedback_done', enabled=control_enabled,
                    command_id=command_id,
                    snapshot_id=int(snapshot.get('id') or 0),
                    duplicate=bool((result or {}).get('duplicate')))
                print('  [问题标记] 已提交：%s'
                      % line_feedback_label(cmd.get('reason')), flush=True)
            except Exception as exc:
                message = str(exc)[:160]
                print('  [问题标记失败] %s' % message, flush=True)
                playback_control.emit_event(
                    'feedback_error', enabled=control_enabled,
                    command_id=command_id, message=message)

    def line_feedback_label(reason):
        import line_feedback
        return line_feedback.REASON_LABELS.get(
            str(reason or ''), str(reason or ''))

    def read_control_stdin():
        try:
            for raw in sys.stdin:
                command = playback_control.parse_command(raw)
                if command:
                    control_q.put(command)
        except Exception:
            pass

    def dispatch_controls():
        while True:
            try:
                command = control_q.get_nowait()
            except queue.Empty:
                return
            if command.get('action') == 'regenerate_current':
                regenerate_q.put(command)
            elif command.get('action') == 'report_problem':
                feedback_q.put(command)

    if control_enabled:
        threading.Thread(
            target=read_control_stdin, daemon=True).start()
        threading.Thread(
            target=regenerate_loop, daemon=True).start()
        threading.Thread(
            target=feedback_loop, daemon=True).start()
        playback_control.emit_event(
            'control_ready', enabled=True,
            capabilities=['regenerate_current', 'report_problem'])
    threading.Thread(target=worker, daemon=True).start()
    if args.prefetch > 0:
        ensure_prefetch_workers(min(pf_max_workers,
                                    max(1, args.prefetch_workers)))

    # 默认读取最后一句；历史更早的台词不补播。
    buf = b''
    if replay_last:
        print('[启动] 将自动读取当前最后一句', flush=True)
    bpos = os.path.getsize(BATTLE_PLAN) if os.path.exists(BATTLE_PLAN) else 0
    bbuf = b''
    hb = {'t': time.time()}
    bad_lines = {'n': 0}
    print('监听 %s（Ctrl+C 停止）' % LINES, flush=True)

    try:
        while True:
            dispatch_controls()
            if os.path.exists(LINES):
                size = os.path.getsize(LINES)
                # 文件被删除/重建后变小：重置读取位置，否则永远读不到新内容
                if size < pos:
                    print('  检测到 %s 被重建，重新从末尾读取' % os.path.basename(LINES), flush=True)
                    pos = size
                    buf = b''
                if size > pos:
                    with io.open(LINES, 'rb') as f:
                        f.seek(pos)
                        buf += f.read()
                    pos = size
                    parts = buf.split(b'\n')
                    buf = parts.pop() if parts else b''
                    i = 0
                    while i < len(parts):
                        line = parts[i]
                        if not line.strip():
                            i += 1
                            continue
                        eo = None
                        used = 1
                        for k2 in (1, 2, 3):
                            try:
                                eo = json.loads(b'\n'.join(parts[i:i + k2]).decode('utf-8', 'ignore'))
                                used = k2
                                break
                            except Exception:
                                continue
                        if eo is None:
                            bad_lines['n'] += 1
                            if bad_lines['n'] in (1, 5, 20) or bad_lines['n'] % 100 == 0:
                                print('  [警告] 已有 %d 行事件无法解析（可能文件损坏）'
                                      % bad_lines['n'], flush=True)
                            i += 1
                            continue
                        i += used
                        future_events = peek_future_events(parts, i)
                        spk = (eo.get('speaker') or '').strip()
                        txt = (eo.get('text') or '').strip()
                        if not txt:
                            continue
                        event_clean = clean_text(txt)
                        state['script_variant'] = (
                            text_normalizer.script_variant(
                                clean_speech_text(txt) or event_clean))
                        cleaned2 = event_clean
                        art_raw = eo.get('art') or ''
                        scene_type = (eo.get('scene') or '').strip()
                        is_free_desc = not spk and scene_type == 'Free'
                        if (is_free_desc
                                and not audio_quality.is_punctuation_only(
                                    event_clean)
                                and not free_playback_once.accept(event_clean)):
                            stats['skip'] += 1
                            print('  [跳过] 自由互动台词已触发过：%s'
                                  % event_clean[:18], flush=True)
                            continue
                        is_combat = combat_filter.is_combat_scene(scene_type, art_raw)
                        if is_combat != state.get('in_combat', False):
                            state['in_combat'] = is_combat
                            clear_prefetch('进入战斗' if is_combat else '退出战斗')
                        if skip_combat_talk(scene_type, event_clean, art_raw):
                            continue
                        prev_spk = state.get('last_event_speaker', '')
                        prev_text = state.get('last_event_text', '')
                        fm = re.search(r'face=([^;\]]+)', art_raw)
                        face = fm.group(1).strip() if fm else ''
                        cancel.set()
                        try:
                            while True:
                                q.get_nowait()
                        except queue.Empty:
                            pass
                        om = re.search(r'obj=([A-Za-z0-9_]+)', art_raw)
                        art_obj = om.group(1) if om else ''
                        event_time = eo.get('t') or 0
                        state['recent_events'] = remember_recent_event(
                            state.get('recent_events') or [],
                            event_time,
                            event_clean,
                        )
                        if nonhuman_filter.should_skip(art_obj, spk):
                            stats['skip'] += 1
                            print('  [跳过] 动物立绘不生成配音：%s %s'
                                  % (spk or art_obj or '未知动物',
                                     event_clean[:16]), flush=True)
                            continue
                        role_hint = role_hint_for_event(
                            catalog,
                            state.get('event_art_to_oid') or {},
                            spk, art_obj)
                        session_data = None
                        remote_location = None
                        remote_prefetch_plan = None
                        remote_free_following = _REMOTE_PLAN_UNSET
                        session_method = getattr(
                            planner, 'session_plan', None)
                        if (args.prefetch > 0 and not is_combat
                                and session_method):
                            recent_contexts = (
                                state.get('recent_event_contexts') or [])
                            if recent_contexts and event_time:
                                last_context_time = int(
                                    recent_contexts[-1].get('t') or 0)
                                if (last_context_time
                                        and event_time - last_context_time
                                        > RECENT_EVENT_CONTEXT_MS):
                                    recent_contexts = []
                                else:
                                    recent_contexts = [
                                        row for row in recent_contexts
                                        if not row.get('t')
                                        or event_time - int(
                                            row.get('t') or 0)
                                        <= RECENT_EVENT_CONTEXT_MS
                                    ]
                            session_payload = {
                                'text': cleaned2,
                                'speaker': spk,
                                'art_id': art_obj,
                                'face': face,
                                'scene': scene_type,
                                'current_script': state.get('script') or '',
                                'current_index': int(
                                    state.get('idx') or -1),
                                'recent_events': [
                                    {
                                        'text': row.get('text') or '',
                                        'speaker': row.get('speaker') or '',
                                        'art_id': row.get('art_id') or '',
                                        'scene': row.get('scene') or '',
                                    }
                                    for row in recent_contexts
                                ],
                                'role_hint': role_hint or '',
                                'observed_art_roles': (
                                    (state.get('scene_art_to_oid') or {})
                                    .get(state.get('script') or '') or {}),
                                'global_art_roles': (
                                    state.get('event_art_to_oid') or {}),
                                'role_speakers': (
                                    state.get('observed_oid') or {}),
                                'min_lines': int(args.prefetch),
                                'max_lines': int(args.prefetch_max),
                                'target_seconds': float(
                                    args.prefetch_seconds),
                                'safe_lookahead': 0,
                                'include_branch_heads': (
                                    args.prefetch_branches > 0),
                                'branch_max': int(args.prefetch_branches),
                                'branch_lines': int(
                                    args.prefetch_branch_lines),
                                'branch_tail_lines': int(
                                    args.prefetch_branch_tail_lines),
                                'script_variant': (
                                    state.get('script_variant')
                                    or text_normalizer.ZH_HANS),
                            }
                            recent_selection = (
                                state.get('recent_selection') or {})
                            current_script_for_selection = str(
                                state.get('script') or '')
                            if (recent_selection.get('key')
                                    and recent_selection.get('script')
                                    == current_script_for_selection
                                    and time.time() - float(
                                        recent_selection.get('at') or 0)
                                    <= 60.0):
                                session_payload.update({
                                    'selection_key': str(
                                        recent_selection.get('key') or ''),
                                    'selection_kind': str(
                                        recent_selection.get('kind') or ''),
                                })
                            if not state.get('session_free_bootstrap_sent'):
                                session_payload['free_followups'] = dict(
                                    list(
                                        (state.get('free_next') or {})
                                        .items())[:1000])
                            session_data = session_method(session_payload)
                            if isinstance(session_data, dict):
                                state['session_free_bootstrap_sent'] = True
                                remote_prefetch_plan = (
                                    session_data.get('prefetch_plan'))
                                if not is_free_desc:
                                    remote_location = (
                                        scene_location_from_session(
                                            session_data.get('location')))
                                if is_free_desc:
                                    free_plan = (
                                        session_data.get('free_plan') or {})
                                    if (isinstance(free_plan, dict)
                                            and free_plan.get('status')
                                            in ('ready', 'empty')):
                                        remote_free_following = [
                                            str(row.get('text') or '')
                                            for row in (
                                                free_plan.get('candidates')
                                                or ())
                                            if isinstance(row, dict)
                                            and row.get('text')
                                        ]
                        scene_spk = ''
                        scene_oid = None
                        scene_text = ''
                        inner_thought = False
                        located_script = ''
                        located_index = -1
                        scene_override_oid = ''
                        prefetch_hint = 'not_planned'

                        # 定位到剧本位置；身份优先级由 IdentityResolver 统一决定。
                        scene_confidence = 0.0
                        if args.prefetch > 0 and not is_combat and not is_free_desc:
                            location = remote_location
                            if not location or not location.script:
                                location = locator.locate(
                                    cleaned2,
                                    current_script=state['script'],
                                    current_index=state['idx'],
                                    role_hint=role_hint,
                                    role_resolver=lambda name: role_from_learned_speaker(
                                        catalog,
                                        state.get('event_art_to_oid') or {},
                                        name),
                                )
                            if not location or not location.script:
                                location = locator.locate_sequence(
                                    [
                                        event_text
                                        for _event_time, event_text
                                        in (state.get('recent_events') or [])
                                    ]
                                )
                            if not location or not location.script:
                                prefetch_hint = 'scene_unresolved'
                                miss = state.get('miss', 0) + 1
                                state['miss'] = miss
                                if miss <= 3 or miss % 100 == 0:
                                    print('  [场景匹配] 暂时无法唯一定位（第 %d 次）：%s'
                                          % (miss, cleaned2[:16]), flush=True)
                            else:
                                located_script = location.script
                                located_index = location.index
                                scene_confidence = location.confidence
                                inner_thought = (
                                    (location.script, location.index)
                                    in (state.get('thought_spots') or set()))
                                scene_spk = location.speaker
                                scene_text = location.text or cleaned2
                                scene_override = scene_identity_override(
                                    state.get('scene_identity_overrides') or {},
                                    location.script, location.index,
                                    speaker=location.speaker)
                                if scene_override:
                                    scene_override_oid = scene_override['role_id']
                                    scene_oid = scene_override_oid
                                    scene_spk = (
                                        scene_override.get('speaker') or scene_spk)
                                    scene_confidence = 1.0
                                else:
                                    scene_oid = role_from_learned_speaker(
                                        catalog,
                                        state.get('event_art_to_oid') or {},
                                        scene_spk)
                                # 用实际事件说话人建立“本场景立绘 -> 角色”绑定。
                                # 后续短句即使与别处重名，也能沿当前场景身份预读。
                                if spk and art_obj:
                                    actual_oid = identity.resolve(
                                        speaker=spk,
                                        art_id=art_obj,
                                        learned_art_to_oid=state.get('event_art_to_oid') or {},
                                        allow_generic=False,
                                    ).role_id
                                    if actual_oid:
                                        scene_arts = state.setdefault(
                                            'scene_art_to_oid', {}).setdefault(
                                                location.script, {})
                                        scene_arts[art_obj] = actual_oid
                                seen = state.setdefault('seen_scripts', {})
                                seen[location.script] = seen.get(location.script, 0) + 1
                                changed_scene = location.script != state['script']
                                rewound = (location.script == state['script']
                                           and location.index < state['idx']
                                           and bool(by_text.get(cleaned2)))
                                branch_jump = (
                                    not changed_scene
                                    and not rewound
                                    and state['idx'] >= 0
                                    and location.index > state['idx'] + 1
                                )
                                if changed_scene:
                                    prefetch_hint = 'scene_transition'
                                elif branch_jump:
                                    prefetch_hint = 'branch_jump'
                                elif is_free_desc:
                                    prefetch_hint = 'free_description'
                                elif not prefetch_validation.route_trusted(
                                        location.script, location.confidence,
                                        location.ambiguous):
                                    prefetch_hint = 'low_confidence_route'
                                elif future_events:
                                    prefetch_hint = 'confirmed_route'
                                else:
                                    prefetch_hint = 'predicted_route'
                                if (changed_scene or location.index > state['idx']
                                        or rewound):
                                    if (changed_scene or branch_jump
                                            or rewound):
                                        confirm_deferred_prefetch(
                                            cleaned2, state['seq'],
                                            art_id=art_obj,
                                            current_script=location.script,
                                            current_index=location.index,
                                            current_free=is_free_desc)
                                    old_script = state['script']
                                    state['script'] = location.script
                                    state['idx'] = location.index
                                    state['misses'] = 0
                                    action = prefetch_transition_action(
                                        changed_scene, rewound, branch_jump)
                                    if action == 'clear':
                                        state['seq'] += 1
                                        clear_prefetch(
                                            '剧情分支跳转' if branch_jump else
                                            ('场景回退' if rewound else '场景切换'))
                                    else:
                                        prune_prefetch(
                                            location.script, location.index, state['seq'])
                                        if branch_jump:
                                            print(
                                                '  [预读保留] 剧情分支跳转：'
                                                '保留当前路线窗口内任务',
                                                flush=True)
                                    if rewound:
                                        print('  [场景回退] %s #%d（本场景共 %d 句）'
                                              % (location.script, location.index,
                                                 len(state['by_script'].get(location.script) or [])),
                                              flush=True)
                                    elif location.source == 'role_hint':
                                        print('  [场景匹配] 重复短句按身份定位 %s #%d（%.2f）'
                                              % (location.script, location.index,
                                                 location.confidence), flush=True)
                                    elif location.source == 'sequence_similarity':
                                        print('  [顺序匹配] %s #%d 置信度 %.2f：%s'
                                              % (location.script, location.index,
                                                 location.confidence, cleaned2[:14]),
                                              flush=True)
                                    elif location.source == 'recent_sequence':
                                        print('  [场景恢复] 最近台词序列定位 %s #%d（%.2f）'
                                              % (location.script, location.index,
                                                 location.confidence),
                                              flush=True)
                                    elif branch_jump:
                                        print('  [场景分支] %s #%d（本场景共 %d 句）'
                                              % (location.script, location.index,
                                                 len(state['by_script'].get(
                                                     location.script) or [])),
                                              flush=True)
                                    elif changed_scene or args.verbose:
                                        print('  [场景] %s #%d（本场景共 %d 句）'
                                              % (location.script, location.index,
                                                 len(state['by_script'].get(location.script) or [])),
                                              flush=True)
                                    schedule_prefetch(
                                        location.script, location.index, state['seq'],
                                        safe_lookahead=location.safe_lookahead,
                                        confirmed_events=future_events,
                                        allow_unconfirmed=(
                                            prefetch_validation.route_trusted(
                                                location.script,
                                                location.confidence,
                                                location.ambiguous)),
                                        remote_plan=(
                                            remote_prefetch_plan
                                            if remote_location
                                            and remote_location.script
                                            == location.script
                                            and remote_location.index
                                            == location.index
                                            and isinstance(
                                                remote_prefetch_plan, dict)
                                            else _REMOTE_PLAN_UNSET))

                        if args.prefetch > 0:
                            confirm_deferred_prefetch(
                                cleaned2, state['seq'], art_id=art_obj,
                                current_script=state.get('script') or '',
                                current_index=state.get('idx', -1),
                                current_free=is_free_desc)
                            if is_free_desc:
                                schedule_free_prefetch(
                                    cleaned2, state['seq'],
                                    confirmed_events=future_events,
                                    allow_unconfirmed=True,
                                    following_override=(
                                        remote_free_following))
                        state['recent_event_contexts'] = (
                            remember_recent_event_context(
                                state.get('recent_event_contexts') or [],
                                event_time,
                                event_clean,
                                speaker=spk,
                                art_id=art_obj,
                                scene=scene_type,
                            ))

                        arrival_seq['n'] += 1
                        q.put((spk, txt, eo.get('t', 0) / 1000.0, face,
                               scene_type, art_obj,
                               prev_spk, prev_text, scene_spk, scene_oid,
                               scene_text, scene_confidence, inner_thought,
                               prefetch_hint, arrival_seq['n'],
                               located_script, located_index))
                        state['last_event_speaker'] = spk
                        state['last_event_text'] = event_clean

            # 战斗对白预排：嘴攻/斗嘴池只建排除索引，其余对白排进预读队列
            if os.path.exists(BATTLE_PLAN):
                try:
                    bsize = os.path.getsize(BATTLE_PLAN)
                    if bsize < bpos:
                        bpos = bsize
                        bbuf = b''
                    if bsize > bpos:
                        with io.open(BATTLE_PLAN, 'rb') as bf:
                            bf.seek(bpos)
                            bbuf += bf.read()
                        bpos = bsize
                        while b'\n' in bbuf:
                            bline, bbuf = bbuf.split(b'\n', 1)
                            if not bline.strip():
                                continue
                            try:
                                bo = json.loads(bline.decode('utf-8', 'ignore'))
                            except Exception:
                                continue
                            btxt = clean_text(bo.get('text'))
                            bspk = (bo.get('speaker') or '').strip()
                            bart = (bo.get('art') or '').strip()
                            if not btxt:
                                continue
                            if nonhuman_filter.should_skip(bart, bspk):
                                continue
                            if audio_quality.is_punctuation_only(btxt):
                                continue
                            if combat_filter.is_talk_record(bo):
                                state['combat_skip_texts'].add(btxt)
                                continue
                            if args.prefetch <= 0:
                                continue
                            learned = (state.get('event_spk_by_text') or {}).get(btxt)
                            b_decision = identity.resolve(
                                speaker=bspk,
                                observed_speaker=learned or '',
                                learned_art_to_oid=state.get('event_art_to_oid') or {},
                                allow_generic=False,
                            )
                            b_oid = b_decision.role_id or None
                            if not b_oid and not bspk:
                                b_oid = role_from_speaker('旁白')
                            if not b_oid:
                                continue
                            b_info = obj.get(b_oid) or {}
                            b_vid = b_info.get('cloud_voice_id') or ''
                            if not b_vid:
                                continue
                            b_disp = ((state.get('observed_oid') or {}).get(b_oid)
                                      or (state.get('observed') or {}).get(bspk)
                                      or b_info.get('speaker') or bspk)
                            b_plan = build_plan_safe(
                                '战斗预排',
                                btxt, bspk, b_info, b_oid,
                                prev_spk=state.get('last_event_speaker', ''),
                                prev_text=state.get('last_event_text', ''),
                                small_text=audio_effects.has_small_text_tag(
                                    btxt),
                                large_text=audio_effects.has_large_text_tag(
                                    btxt),
                                purpose='prefetch')
                            if b_plan is None or not getattr(
                                    b_plan, 'prefetch_allowed', True):
                                continue
                            if find_planned_cached(b_plan, b_disp):
                                continue
                            battle_job = battle_prefetch_job(
                                bo,
                                state['seq'],
                                b_disp,
                                btxt,
                                b_oid,
                                b_vid,
                                prev_speaker=state.get(
                                    'last_event_speaker', ''),
                                prev_text=state.get(
                                    'last_event_text', ''),
                                generation=state['pf_generation'])
                            enqueue_prefetch(battle_job)
                            print('  [战斗预排] %s %s' % (b_disp or '旁白', btxt[:14]), flush=True)
                except Exception:
                    pass

            try:
                for branch_event in branch_event_watcher.poll():
                    schedule_selection_prefetch(branch_event)
            except Exception as exc:
                print('  [选支事件] 处理失败：%s' % str(exc)[:100],
                      flush=True)

            time.sleep(0.05)
            if args.verbose and time.time() - hb['t'] > 15:
                hb['t'] = time.time()
                try:
                    sz = os.path.getsize(LINES)
                except Exception:
                    sz = -1
                print('[心跳] 文件 %d 字节，已读到 %d，%s'
                      % (sz, pos, '有新内容待读' if sz > pos else '无新台词'),
                      flush=True)
    except KeyboardInterrupt:
        print('\n停止', flush=True)
    finally:
        cancel.set()
        q.put(None)
        if player:
            player.close()
        print('缓存命中 %d，云端生成 %d，用户音色 %d，个人音色缓存 %d，'
              '请求复用 %d，跳过 %d'
              % (stats['hit'], stats['gen'], stats['user'],
                 stats['user_cache'], stats['reuse'], stats['skip']),
              flush=True)
        print('[积分总结] %s' % credit_meter.format_snapshot(meter.snapshot()),
              flush=True)
        prefetch_summary = pf_metrics.snapshot()
        print('[预读统计] %s' % pf_metrics.format(), flush=True)
        if user_meter is not None:
            user_balance_refresh_state['closing'] = True
            refresh_user_balance(force=True, quiet=True, wait=True)
            user_meter.write_status(active=False, finished=True)
            print('[用户积分总结] %s'
                  % user_credit_meter.format_snapshot(
                      user_meter.snapshot()), flush=True)
        app_log.event(
            'live_tts', 'process_stop',
            cache_hits=stats['hit'], generated=stats['gen'],
            user_voice=stats['user'], reused=stats['reuse'],
            skipped=stats['skip'], **prefetch_summary)


if __name__ == '__main__':
    raise SystemExit(main())
