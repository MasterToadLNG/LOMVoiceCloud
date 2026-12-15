# -*- coding: utf-8 -*-
"""Compact read-only maintenance summaries for UI and diagnostic reports."""
import json
from pathlib import Path


ERROR_MARKERS = (
    '[计划失败]',
    '[预读入库失败]',
    '[播放失败]',
    '[缓存播放失败]',
    '[音色重试失败]',
    '[预读线程错误]',
    'Traceback (most recent call last)',
)


def tail_lines(path, max_bytes=262144, max_lines=400):
    path = Path(path)
    if not path.is_file():
        return []
    with path.open('rb') as handle:
        size = path.stat().st_size
        if size > max_bytes:
            handle.seek(size - max_bytes)
            data = handle.read()
            data = data.split(b'\n', 1)[-1]
        else:
            data = handle.read()
    return [
        line.decode('utf-8', errors='replace')
        for line in data.splitlines()[-max(1, int(max_lines)):]
    ]


def summarize_render_log(path, max_records=200):
    counts = {}
    gateway_status = {}
    credits = 0.0
    branch_plans = 0
    selection_plans = 0
    records = 0
    for raw in tail_lines(path, max_lines=max_records):
        try:
            row = json.loads(raw)
        except Exception:
            continue
        if not isinstance(row, dict):
            continue
        records += 1
        source = str(row.get('src') or 'unknown')
        counts[source] = counts.get(source, 0) + 1
        status = str(row.get('gateway_cache_status') or 'unknown')
        gateway_status[status] = gateway_status.get(status, 0) + 1
        try:
            credits += float(row.get('credits') or 0.0)
        except (TypeError, ValueError):
            pass
        if source == 'branch-plan':
            branch_plans += 1
        if row.get('prefetch_source') == 'selection':
            selection_plans += 1
    return {
        'records': records,
        'sources': counts,
        'gateway_cache_status': gateway_status,
        'credits': round(credits, 2),
        'branch_plans': branch_plans,
        'selection_plans': selection_plans,
    }


def summarize_text_log(path, max_lines=400):
    lines = tail_lines(path, max_lines=max_lines)
    errors = [
        line for line in lines
        if any(marker in line for marker in ERROR_MARKERS)
    ]
    return {
        'lines': len(lines),
        'errors': len(errors),
        'last_error': errors[-1][:240] if errors else '',
    }


def summarize_plugin_runtime(path):
    path = Path(path)
    if not path.is_file():
        return {'loaded': False}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {'loaded': False, 'error': 'invalid-json'}
    if not isinstance(data, dict):
        return {'loaded': False, 'error': 'invalid-json'}
    return {
        'loaded': True,
        'version': str(data.get('version') or ''),
        'hook_ok': int(data.get('hook_ok') or 0),
        'hook_total': int(data.get('hook_total') or 0),
        'lomassistant_detected': bool(
            data.get('lomassistant_detected')),
        'speech_adapter_hits': int(
            data.get('speech_adapter_hits') or 0),
        'branch_events_captured': int(
            data.get('branch_events_captured') or 0),
        'branch_log_errors': int(
            data.get('branch_log_errors') or 0),
        'branch_capture_errors': int(
            data.get('branch_capture_errors') or 0),
    }


def summarize(data_dir, max_records=200):
    data_dir = Path(data_dir)
    return {
        'render': summarize_render_log(
            data_dir / 'render_log.jsonl', max_records=max_records),
        'log': summarize_text_log(
            data_dir / 'logs' / 'live_tts.log'),
        'plugin': summarize_plugin_runtime(
            data_dir / 'plugin_runtime.json'),
    }


def format_summary(summary):
    summary = summary or {}
    render = summary.get('render') or {}
    sources = render.get('sources') or {}
    log = summary.get('log') or {}
    plugin = summary.get('plugin') or {}
    hook_text = (
        '%d/%d' % (
            int(plugin.get('hook_ok') or 0),
            int(plugin.get('hook_total') or 0))
        if plugin.get('loaded') else '未加载')
    return (
        '维护观测：近 %d 条缓存记录（本地 %d · 复用 %d · 云端共享 %d · '
        '云端生成 %d） · 分支/选支 %d/%d · 插件 Hook %s · '
        '近期错误 %d'
        % (
            int(render.get('records') or 0),
            int(sources.get('local-cache') or 0),
            int(sources.get('reuse') or 0),
            int(sources.get('gateway-cache') or 0),
            int(sources.get('cloud') or 0)
            + int(sources.get('prefetch') or 0),
            int(render.get('branch_plans') or 0),
            int(render.get('selection_plans') or 0),
            hook_text,
            int(log.get('errors') or 0),
        )
    )
