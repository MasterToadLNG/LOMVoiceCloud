# -*- coding: utf-8 -*-
"""User-facing gateway address redaction helpers."""
from hashlib import sha256
import re
from urllib.parse import urlparse


def gateway_fingerprint(gateway_url):
    value = str(gateway_url or '').strip().rstrip('/')
    if not value:
        return ''
    return sha256(value.encode('utf-8')).hexdigest()[:16]


def gateway_display(gateway_url, product_mode=True):
    value = str(gateway_url or '').strip().rstrip('/')
    if product_mode:
        return '已配置，由程序自动连接' if value else '未配置'
    return value


def gateway_runtime_label(gateway_url, product_mode=True):
    value = str(gateway_url or '').strip().rstrip('/')
    if product_mode:
        return '云端配音服务'
    return value or '云端配音服务'


def redact_gateway_text(text, gateway_url='', product_mode=True):
    value = str(text or '')
    if not product_mode:
        return value
    gateway_url = str(gateway_url or '').strip().rstrip('/')
    replacements = set()
    if gateway_url:
        replacements.add(gateway_url)
        parsed = urlparse(gateway_url)
        if parsed.netloc:
            replacements.add(parsed.netloc)
    for item in sorted(replacements, key=len, reverse=True):
        if item:
            value = value.replace(item, 'cloud-gateway')
    # Keep endpoint paths readable while removing any remaining public IPv4.
    value = re.sub(
        r'(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?',
        'cloud-gateway',
        value)
    return value
