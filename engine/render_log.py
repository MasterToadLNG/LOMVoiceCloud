# -*- coding: utf-8 -*-
"""配音生成日志：每渲一句记一条，便于事后定位“这句是谁的声音”。

写入 data/render_log.jsonl，字段：
    ts        生成时间
    src       记录来源：实际生成（prefetch/prio/overnight/rerender/refix/cloud/user-voice），
              本机磁盘命中（local-cache），
              云端网关共享缓存命中（gateway-cache），
              或同一 live_tts 进程内的请求复用（reuse）。
              local-cache 的 cache_origin 仍可表示音频最初来自云端；
              gateway-cache 只表示本次请求确实由网关返回 X-Cache-Status=hit。
    key       音频键
    spk       说话人（插件写法）
    oid       实际声线来源角色 ID
    art       台词立绘对象 ID
    voice_slot/voice_name  实际使用的音色槽位
    portrait_match  未绑定立绘的匹配来源与距离
    ref       参考音频文件名
    ref_f0    参考音高
    design    生成时用的音色描述
    instr     实际指令
    sim       音色相似度
    semi      音高偏差（半音）
    dur       时长
    billable_units  按语法计费规则计算的字符单位
    credits   按 10 units = 1 credit 估算的积分消耗
    credit_source  platform（官方网关）、mod（MOD credits）或 user（个人 Breeze）
    emotion/intensity/face  当前情绪、强度和立绘
    cache_origin/cache_location/cache_path  音频最初来源、本次读取位置和请求路径
    gateway_cache_status  网关返回的 X-Cache-Status（hit/miss/not-requested）
    profile_source  演出档案来源
    line_override_id  命中的逐句人工覆盖 ID
    prompt_policy_version  提示词策略版本
    script    剧本名（能定位到时）
    text      台词
"""
import io
import hashlib
import json
import os
import threading
import time

import runtime_paths

ROOT = str(runtime_paths.static_root())
LOG = str(runtime_paths.runtime_file('render_log.jsonl'))
_lock = threading.Lock()


def _detailed():
    value = str(os.environ.get('HUOXIA_DETAILED_LOGS', '')).strip().lower()
    if value in ('1', 'true', 'yes', 'on'):
        return True
    return not runtime_paths.product_mode()


def _digest(value):
    return hashlib.sha256(str(value or '').encode('utf-8')).hexdigest()[:16]


def _redact(record):
    """Keep diagnostic value without persisting prompts or dialogue text."""
    result = {}
    sensitive = {
        'instr', 'design', 'text', 'prompt_components', 'prompt_features',
        'prompt_raw_length', 'spk', 'oid', 'art', 'ref', 'voice_slot',
        'voice_name',
    }
    for key, value in record.items():
        if key not in sensitive:
            result[key] = value
            continue
        if value in ('', None, [], {}):
            result[key] = value
        else:
            result[key + '_sha256'] = _digest(value)
    result['redacted'] = True
    return result


def log(**kw):
    rec = {'ts': time.strftime('%Y-%m-%d %H:%M:%S')}
    rec.update(kw)
    if not _detailed():
        rec = _redact(rec)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        line = json.dumps(rec, ensure_ascii=False)
        with _lock:
            with io.open(LOG, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
    except Exception:
        pass


def tail(n=10):
    if not os.path.exists(LOG):
        return []
    with io.open(LOG, encoding='utf-8') as f:
        lines = f.readlines()[-n:]
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


if __name__ == '__main__':
    rows = tail(20)
    print('最近 %d 条生成记录：' % len(rows))
    for r in rows:
        print('  %s %-8s %-12s sim=%.2f 音高%+.1f %s'
              % (r.get('ts', '')[11:], r.get('src', ''), (r.get('spk') or '')[:12],
                 r.get('sim') or 0, r.get('semi') or 0, (r.get('text') or '')[:20]))
