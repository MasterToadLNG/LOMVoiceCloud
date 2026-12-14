# -*- coding: utf-8 -*-
"""未绑定立绘 -> 已绑定角色声线匹配。

用本地 LoM-wiki 立绘离线计算视觉特征。优先读取人工覆盖表；没有覆盖时，
只在相似度达到阈值后才自动借用最接近角色的音色槽。结果写入缓存，运行时不重复计算。
"""
import argparse
import io
import json
import os
import re

import numpy as np
try:
    from PIL import Image
except ImportError:
    # The packaged client uses the generated match cache and does not ship
    # wiki source images, so Pillow is not required at runtime.
    Image = None

import runtime_paths
import runtime_data

ROOT = runtime_paths.static_root()
DATA = ROOT / 'data'
VOICE = DATA / 'voices'
IMAGES = ROOT / 'vendor' / 'LoM-wiki' / 'docs' / 'public' / 'images'
OBJ_MAP = VOICE / 'obj_map.json'
OVERRIDES = VOICE / 'portrait_voice_overrides.json'
MATCH_CACHE = VOICE / 'portrait_match_cache.json'
SIGNATURE_CACHE = VOICE / 'portrait_signatures.npz'
FEATURE_VERSION = 2
MAX_AUTO_DISTANCE = 0.400
_image_index = None
_match_cache = None
_signature_data = None
_lock = None


def _norm_id(value):
    return re.sub(r'[^a-z0-9]', '', (value or '').lower())


def _atomic_json(path, value):
    tmp = str(path) + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=1)
        f.write('\n')
    os.replace(tmp, path)


def _load_json(path, default):
    try:
        with io.open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _build_image_index():
    index = {}
    if not IMAGES.exists():
        return index
    for path in IMAGES.rglob('*.webp'):
        keys = []
        parts = {x.lower() for x in path.parts}
        if 'characters' in parts:
            keys.append(path.parent.name)
        if 'avatars' in parts:
            keys.append(path.stem)
        stem = path.stem
        if stem.lower().endswith('_normal'):
            stem = stem[:-7]
        keys.append(stem)
        for key in keys:
            nk = _norm_id(key)
            if nk:
                index.setdefault(nk, path)
    return index


def portrait_path(art_id):
    global _image_index
    if _image_index is None:
        _image_index = _build_image_index()
    return _image_index.get(_norm_id(art_id))


def _image_features(path):
    if Image is None:
        raise RuntimeError('Pillow 未安装，无法计算新的立绘特征')
    im = Image.open(path).convert('RGBA')
    bg = Image.new('RGBA', im.size, 'white')
    bg.alpha_composite(im)
    rgb = np.asarray(bg.convert('RGB'), dtype=np.uint8)
    mask = (rgb.min(axis=2) < 242).astype(np.float32)
    ys, xs = np.where(mask > 0)
    if len(xs):
        pad = 3
        x0 = max(0, int(xs.min()) - pad)
        x1 = min(rgb.shape[1], int(xs.max()) + pad + 1)
        y0 = max(0, int(ys.min()) - pad)
        y1 = min(rgb.shape[0], int(ys.max()) + pad + 1)
        rgb = rgb[y0:y1, x0:x1]
        mask = mask[y0:y1, x0:x1]

    m = Image.fromarray((mask * 255).astype(np.uint8)).resize(
        (32, 64), Image.Resampling.BILINEAR)
    mask_small = np.asarray(m, dtype=np.float32) / 255.0

    gray = np.asarray(Image.fromarray(rgb).convert('L').resize(
        (33, 64), Image.Resampling.BILINEAR), dtype=np.float32)
    edge = (gray[:, 1:] > gray[:, :-1]).astype(np.float32)

    small = np.asarray(Image.fromarray(rgb).resize(
        (64, 64), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    hist, _ = np.histogramdd(
        small.reshape(-1, 3), bins=(4, 4, 4), range=((0, 1), (0, 1), (0, 1)))
    hist = hist.ravel().astype(np.float32)
    hist /= max(1.0, float(hist.sum()))

    r, g, b = small[..., 0], small[..., 1], small[..., 2]
    skin = float(((r > .45) & (r > g * 1.05)
                  & (g > b * .85) & (b < .85)).mean())
    widths = mask_small.mean(axis=1).astype(np.float32)
    aspect = float(rgb.shape[1]) / max(1.0, float(rgb.shape[0]))
    return mask_small, edge, hist, widths, skin, aspect


def _known_roles(obj):
    roles, paths = [], []
    seen = set()
    for oid, info in obj.items():
        if oid in seen or not info.get('cloud_voice_id'):
            continue
        candidates = [oid] + list(info.get('aliases') or [])
        path = None
        for candidate in candidates:
            path = portrait_path(candidate)
            if path is not None:
                break
        if path is None:
            continue
        roles.append(oid)
        paths.append(str(path))
        seen.add(oid)
    return roles, paths


def _fingerprint(roles, paths):
    rows = []
    for oid, path in zip(roles, paths):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        rows.append([oid, path, round(mtime, 3)])
    raw = json.dumps([FEATURE_VERSION, rows], ensure_ascii=False, sort_keys=True)
    import hashlib
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()


def _build_signatures(obj):
    roles, paths = _known_roles(obj)
    masks, edges, hists, widths, skins, aspects = [], [], [], [], [], []
    for path in paths:
        try:
            mask, edge, hist, width, skin, aspect = _image_features(path)
        except Exception:
            mask = np.zeros((64, 32), dtype=np.float32)
            edge = np.zeros((64, 32), dtype=np.float32)
            hist = np.zeros(64, dtype=np.float32)
            width = np.zeros(64, dtype=np.float32)
            skin, aspect = 0.0, 0.0
        masks.append(mask.astype(np.uint8))
        edges.append(edge.astype(np.uint8))
        hists.append(hist.astype(np.float16))
        widths.append(width.astype(np.float16))
        skins.append(skin)
        aspects.append(aspect)
    data = {
        'fingerprint': np.asarray(_fingerprint(roles, paths)),
        'roles': np.asarray(roles, dtype=object),
        'paths': np.asarray(paths, dtype=object),
        'masks': np.asarray(masks, dtype=np.uint8),
        'edges': np.asarray(edges, dtype=np.uint8),
        'hists': np.asarray(hists, dtype=np.float16),
        'widths': np.asarray(widths, dtype=np.float16),
        'skins': np.asarray(skins, dtype=np.float32),
        'aspects': np.asarray(aspects, dtype=np.float32),
    }
    tmp = str(SIGNATURE_CACHE) + '.tmp.npz'
    np.savez_compressed(tmp, **data)
    os.replace(tmp, SIGNATURE_CACHE)
    return data


def _load_signatures(obj):
    global _signature_data
    if _signature_data is not None:
        return _signature_data
    roles, paths = _known_roles(obj)
    fingerprint = _fingerprint(roles, paths)
    if SIGNATURE_CACHE.exists():
        try:
            z = np.load(SIGNATURE_CACHE, allow_pickle=True)
            try:
                if str(z['fingerprint'].item()) == fingerprint:
                    _signature_data = {k: z[k] for k in z.files}
                    return _signature_data
            finally:
                z.close()
        except Exception:
            pass
    _signature_data = _build_signatures(obj)
    return _signature_data


def _load_overrides():
    data = runtime_data.get('portrait_voice_overrides')
    if not isinstance(data, dict):
        data = _load_json(OVERRIDES, {})
    return {k: v for k, v in data.items() if not k.startswith('_')}


def _load_match_cache():
    global _match_cache
    if _match_cache is None:
        data = runtime_data.get('portrait_match_cache')
        if not isinstance(data, dict):
            data = _load_json(MATCH_CACHE, {})
        _match_cache = data
    return _match_cache


def _save_match_cache():
    if _match_cache is None:
        return
    _atomic_json(MATCH_CACHE, _match_cache)


def _kind_hints(art_id, speaker=''):
    blob = ((art_id or '') + ' ' + (speaker or '')).lower()
    female = any(x in blob for x in (
        'female', 'women', 'girl', 'maid', 'mother', 'sister', 'aunt',
        '女', '姑娘', '娘子', '夫人', '婆婆', '大妈', '妈', '姐', '妹',
        '妃', '太后', '公主', '少女', '小女子', '尼姑', '道姑'))
    male = any(x in blob for x in (
        'boy', 'male', 'man', 'brother', 'father', 'uncle', 'blacksmith',
        'guard', 'scholar', 'waiter', 'shopman', 'merchant', 'badguy',
        'bandit', 'hero', '男', '公子', '少爷', '少侠', '大侠', '汉子',
        '兄', '弟', '郎', '和尚', '道士', '老者', '翁', '爷', '将军', '掌柜'))
    old = any(x in blob for x in (
        'old', 'elder', 'aunt', 'mother', 'father', 'grand', '老', '婆婆',
        '翁', '大娘', '夫人'))
    child = bool(re.search(r'(^|_)(boy|child|kid)\d', art_id or '', re.I)
                 or any(x in (speaker or '') for x in ('孩子', '儿童', '小童', '孩童')))
    brute = any(x in blob for x in (
        'badguy', 'bandit', 'pirate', 'robber', 'brute', 'guard', 'soldier',
        'merchant', '歹', '匪', '盗', '恶', '凶', '壮汉', '流氓', '兵', 'guard'))
    return {'female': female, 'male': male and not female, 'old': old,
            'child': child, 'brute': brute}


def match(art_id, obj, refresh=False, save=True, speaker=''):
    """返回最佳声线来源；人工覆盖优先，并按说话人称谓过滤明显错配。"""
    if not art_id:
        return None
    overrides = _load_overrides()
    override = overrides.get(art_id) or overrides.get(_norm_id(art_id))
    if override:
        target = override.get('target_oid')
        if target in obj:
            out = dict(override)
            out.update({
                'art_id': art_id,
                'target_oid': target,
                'source_oid': override.get('source_oid') or target,
                'method': override.get('method') or 'manual',
                'distance': float(override.get('distance') or 0.0),
                'reason': override.get('reason') or '',
            })
            return out

    cache = _load_match_cache()
    if not refresh and art_id in cache:
        out = cache[art_id]
        cached_speaker = out.get('speaker') or ''
        if out.get('target_oid') in obj and (not speaker or cached_speaker == speaker):
            return out

    path = portrait_path(art_id)
    if path is None:
        return None
    try:
        mask, edge, hist, width, skin, aspect = _image_features(path)
    except Exception:
        return None

    sig = _load_signatures(obj)
    if not len(sig.get('roles', [])):
        return None
    masks = sig['masks'].astype(np.float32) / 255.0
    edges = sig['edges'].astype(np.float32)
    hists = sig['hists'].astype(np.float32)
    widths = sig['widths'].astype(np.float32)
    mask_d = np.mean((masks - mask[None, :, :]) ** 2, axis=(1, 2))
    edge_d = np.mean(edges != edge[None, :, :], axis=(1, 2))
    hist_d = np.abs(hists - hist[None, :]).sum(axis=1) / 2.0
    width_d = np.mean(np.abs(widths - width[None, :]), axis=1)
    skin_d = np.abs(sig['skins'].astype(np.float32) - skin)
    aspect_d = np.abs(sig['aspects'].astype(np.float32) - aspect) / np.maximum(
        0.2, np.maximum(sig['aspects'].astype(np.float32), aspect))
    distances = (0.35 * mask_d + 0.22 * edge_d + 0.18 * hist_d
                 + 0.13 * width_d + 0.08 * skin_d + 0.04 * aspect_d)
    roles = [str(x) for x in sig['roles']]
    hints = _kind_hints(art_id, speaker)
    allow = []
    for i, oid in enumerate(roles):
        info = obj.get(oid) or {}
        gender = info.get('gender') or ''
        if hints['female'] and gender == '男':
            continue
        if hints['male'] and gender == '女':
            continue
        allow.append(i)
    if not allow:
        allow = list(range(len(roles)))
    # 粗略类型提示只用于同性别候选排序，不直接覆盖视觉距离。
    seen_slots = {str(sig['roles'][i]): (obj.get(str(sig['roles'][i])) or {}).get('cloud_slot') or ''
                  for i in allow}
    if hints['child']:
        child_slots = {'boy_generic', 'girl_generic', 'core_girl_2'}
        child_allow = [i for i in allow if seen_slots.get(roles[i], '') in child_slots]
        if child_allow:
            allow = child_allow
    if hints['brute']:
        distances = distances.copy()
        for i in allow:
            slot = seen_slots.get(roles[i], '')
            if slot == 'brute':
                distances[i] -= 0.055
            elif slot == 'villain_m':
                distances[i] -= 0.025
    if hints['old']:
        distances = distances.copy()
        for i in allow:
            slot = seen_slots.get(roles[i], '')
            if 'old' in slot or 'elder' in slot:
                distances[i] -= 0.025
    order = np.asarray([i for i in np.argsort(distances) if i in set(allow)])[:5]
    tops = [{'oid': roles[i], 'distance': round(float(distances[i]), 4)}
            for i in order]
    best = tops[0]
    out = {
        'art_id': art_id,
        'target_oid': best['oid'],
        'source_oid': best['oid'],
        'distance': best['distance'],
        'method': 'portrait-similarity',
        'portrait': str(path),
        'speaker': speaker or '',
        'hints': hints,
        'top': tops,
    }
    cache[art_id] = out
    if save:
        _save_match_cache()
    return out


def resolve(art_id, obj, refresh=False, speaker=''):
    """人工映射优先；无覆盖时采用足够接近且性别/类型不冲突的立绘。"""
    out = match(art_id, obj, refresh=refresh, speaker=speaker)
    if not out:
        return None
    method = out.get('method') or ''
    if method.startswith('manual') or float(out.get('distance') or 9) <= MAX_AUTO_DISTANCE:
        return out
    return None


def explain(art_id, obj=None):
    if not art_id:
        return None
    override = _load_overrides().get(art_id) or _load_overrides().get(_norm_id(art_id))
    if override:
        return dict(override, art_id=art_id, method=override.get('method') or 'manual')
    return _load_match_cache().get(art_id)


def scan(art_ids=None, obj=None):
    obj = obj or _load_json(OBJ_MAP, {})
    if art_ids is None:
        art_ids = set()
        pat = re.compile(r'characters\.Get\("([A-Za-z0-9_]+)"\)|'
                         r'LoadCharacterAsset\("([A-Za-z0-9_]+)"\)|'
                         r'obj=([A-Za-z0-9_]+)')
        for path in (DATA / 'game_scripts').glob('*.lua'):
            text = path.read_text(encoding='utf-8', errors='ignore')
            for m in pat.finditer(text):
                art_ids.add(next(x for x in m.groups() if x))
    rows = []
    for art_id in sorted(art_ids):
        if portrait_path(art_id) is None:
            continue
        out = match(art_id, obj, refresh=True, save=False)
        if out:
            rows.append(out)
    _save_match_cache()
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--scan', action='store_true', help='扫描剧本中的未绑定立绘')
    ap.add_argument('--build-signatures', action='store_true')
    args = ap.parse_args()
    obj = _load_json(OBJ_MAP, {})
    if args.build_signatures:
        data = _build_signatures(obj)
        print('已生成 %d 个声线参考立绘特征' % len(data['roles']))
    if args.scan:
        rows = scan(obj=obj)
        print('已生成 %d 条立绘声线候选' % len(rows))
        for row in sorted(rows, key=lambda x: float(x.get('distance') or 9))[:80]:
            print('%8.4f  %-20s -> %-18s %s' % (
                float(row.get('distance') or 0), row['art_id'],
                row['target_oid'],
                (obj.get(row['target_oid']) or {}).get('cloud_slot') or ''))


if __name__ == '__main__':
    main()
