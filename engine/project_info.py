# -*- coding: utf-8 -*-
"""Validation and local cache helpers for dynamic project information."""
import copy
import json
import os
from pathlib import Path
from urllib.parse import urlparse


MAX_SECTIONS = 80
MAX_BULLETS = 20


DEFAULT_PROJECT_INFO = {
    'version': 1,
    'updated_at': '',
    'title': '活侠传云端配音',
    'sections': [
        {'type': 'heading', 'text': '项目简介'},
        {
            'type': 'paragraph',
            'text': '项目使用 Breeze 云端 TTS 为《活侠传》提供实时配音。',
        },
        {
            'type': 'bullets',
            'items': [
                '客户端负责台词采集、预取、缓存和播放',
                '角色、声线和演出提示由服务端权威规划',
                '个人 Breeze 音色使用用户自己的账号和积分',
            ],
        },
        {'type': 'heading', 'text': '项目主页'},
        {
            'type': 'link',
            'text': 'GitHub：MasterToadLNG',
            'url': 'https://github.com/MasterToadLNG',
        },
    ],
}


def _text(value, limit):
    value = str(value or '').replace('\x00', '').strip()
    value = '\n'.join(
        line.rstrip() for line in value.splitlines()
    ).strip()
    return value[:limit]


def _https_url(value):
    value = _text(value, 500)
    try:
        parsed = urlparse(value)
    except Exception:
        return ''
    if parsed.scheme.lower() != 'https' or not parsed.netloc:
        return ''
    if parsed.username or parsed.password:
        return ''
    return value


def default_project_info():
    return copy.deepcopy(DEFAULT_PROJECT_INFO)


def normalize_project_info(payload):
    """Accept only bounded, display-only project information."""
    if not isinstance(payload, dict):
        return default_project_info()
    try:
        version = max(0, int(payload.get('version') or 0))
    except (TypeError, ValueError):
        version = 0
    result = {
        'version': version,
        'updated_at': _text(payload.get('updated_at'), 40),
        'title': _text(payload.get('title'), 120),
        'sections': [],
    }
    sections = payload.get('sections')
    if not isinstance(sections, list):
        return default_project_info()
    for section in sections[:MAX_SECTIONS]:
        if not isinstance(section, dict):
            continue
        kind = _text(section.get('type'), 20).lower()
        if kind in ('heading', 'paragraph'):
            text = _text(
                section.get('text'),
                160 if kind == 'heading' else 3000)
            if text:
                result['sections'].append({'type': kind, 'text': text})
        elif kind == 'bullets':
            items = []
            for item in (section.get('items') or [])[:MAX_BULLETS]:
                text = _text(item, 800)
                if text:
                    items.append(text)
            if items:
                result['sections'].append({
                    'type': 'bullets',
                    'items': items,
                })
        elif kind == 'link':
            url = _https_url(section.get('url'))
            text = _text(section.get('text'), 160)
            if url and text:
                result['sections'].append({
                    'type': 'link',
                    'text': text,
                    'url': url,
                })
    if not result['title']:
        result['title'] = DEFAULT_PROJECT_INFO['title']
    if not result['sections']:
        result['sections'] = copy.deepcopy(
            DEFAULT_PROJECT_INFO['sections'])
    return result


def load_cached_project_info(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except Exception:
        return default_project_info()
    return normalize_project_info(data)


def save_cached_project_info(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_project_info(payload)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')
    os.replace(str(temporary), str(path))
    return normalized
