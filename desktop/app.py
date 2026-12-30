# -*- coding: utf-8 -*-
"""Lightweight Tkinter test UI for the cloud voice gateway."""
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox as _messagebox_backend
from tkinter import scrolledtext, ttk
from urllib.parse import urlparse
import webbrowser

import requests


ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / 'engine'
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import runtime_paths
import privacy
import app_log
import line_feedback
import playback_control
import compatibility_matrix
import maintenance_metrics
import localization
import ui_theme
from gateway_client import (
    FriendInviteError,
    InviteCodeError,
    UsageTokenError,
    exchange_access,
    fetch_usage,
    issue_friend_invite,
    verify_connection,
)
import user_voice
import user_credit_meter
import plugin_install
import bepinex_install
import game_path
import diagnostics
import single_instance
import updater
import audio_player
import project_info as project_info_content
from ui_helpers import (
    USER_LOG_ERROR_MARKERS,
    USER_LOG_MARKERS,
    build_control_command,
    build_voice_command,
    cache_source_key,
    cache_status_text,
    connection_status_text,
    current_line_action_text,
    empty_cache_counts,
    format_invite_validity,
    format_friend_invite_result,
    format_playback_speed,
    format_user_credit_status,
    mod_credit_text,
    update_cache_counts,
    user_visible_log,
    version_tuple,
)


_current_ui_language = localization.DEFAULT_LANGUAGE
messagebox = localization.LocalizedMessageBox(
    _messagebox_backend, lambda: _current_ui_language)


BREEZE_INVITE_URL = 'https://breezeblue.ai/zh?code=JLANPM'
STEAM_GAME_APP_ID = '1859910'
QQ_FEEDBACK_GROUP = '432210965'
MOD_CREDIT_REFRESH_MS = 5000
MOD_CREDIT_REFRESH_MIN_INTERVAL = 1.0
MOD_CREDIT_TOKEN_REFRESH_SKEW_SECONDS = 60
MOD_CREDIT_RETRY_BASE_SECONDS = 30
MOD_CREDIT_RETRY_MAX_SECONDS = 300
PAID_PLAN_OFFERS = (
    {
        'tier': 'free',
        'name': '免费档',
        'price': '¥0',
        'tag': '默认档位',
        'audience': '适合先体验官方剧情与基础预读',
        'features': (
            '官方原版剧情免费',
            '后续预读 2–4 句 / 约 12 秒',
            '1 个分支预读目标',
            '无月度非原版剧情 MOD credits',
            '无好友码',
        ),
        'button': '',
        'style': '',
    },
    {
        'tier': 'light',
        'name': '轻量支持版',
        'price': '9.9 元/月',
        'tag': '轻度支持',
        'audience': '适合日常游玩，希望新配音更快出现',
        'features': (
            '分支预读覆盖 ×1.5',
            '每 1,000 字连续对白，等待时间减少约 25–35 秒',
            '连续播放流畅度约 +30%',
            '500 非原版剧情 MOD credits/月',
            '赠送 1 张好友码/月',
        ),
        'button': '获取轻量版',
        'style': 'Primary.TButton',
    },
    {
        'tier': 'advanced',
        'name': '进阶支持版',
        'price': '19.9 元/月',
        'tag': '更深预读',
        'audience': '适合重度游玩、常用 MOD 或追求更强预读',
        'features': (
            '分支预读覆盖 ×2',
            '每 1,000 字连续对白，等待时间减少约 40–60 秒',
            '连续播放流畅度约 +50%',
            '1,500 非原版剧情 MOD credits/月',
            '赠送 2 张好友码/月',
        ),
        'button': '获取进阶版',
        'style': 'Gold.TButton',
    },
)
PAID_FEATURE_ROW_HEIGHTS = (20, 38, 20, 38, 20)
MOD_CREDIT_PACKAGE_OFFERS = (
    {
        'id': 'mod_1k',
        'name': '轻量补充包',
        'credits': '1,000 MOD credits',
        'price': '2.7 元',
        'price_cny': 2.7,
        'estimate': '约 200 句 MOD 对白',
        'description': '适合少量补充非原版剧情配音。',
        'enabled': True,
    },
    {
        'id': 'mod_3k',
        'name': '常玩补充包',
        'credits': '3,000 MOD credits',
        'price': '8.0 元',
        'price_cny': 8.0,
        'estimate': '约 600 句 MOD 对白',
        'description': '适合经常体验剧情 MOD 的玩家。',
        'enabled': True,
    },
    {
        'id': 'mod_6k',
        'name': '重度补充包',
        'credits': '6,000 MOD credits',
        'price': '16.0 元',
        'price_cny': 16.0,
        'estimate': '约 1,200 句 MOD 对白',
        'description': '适合重度 MOD 游玩和较长自制剧情。',
        'enabled': True,
    },
)
USER_VOICE_GUIDE = (
    '填写自己的 Breeze 开发者 API Key（以 brz_ 开头），扫描同名个人音色后启用，'
    '使用个人账号积分；Key 仅保存在本机，不上传平台网关。\n\n'
    '创建规则：在 Breeze 用“语音设计”或“声音克隆”创建并保存个人音色。'
    '想替换哪个角色，就将音色命名为该角色的标准中文名；'
    '只忽略空格、全半角和大小写，不要添加前后缀。'
    '保存后到开发者页面创建 API Key，在本页填写并点击“扫描同名音色”；'
    '这里不是填写邀请码、登录密码或账号 Token。'
    '配音运行中需重启后生效。同名个人音色重复时会跳过。\n\n'
    '个人音色只替换对应角色，不影响共用其他声线的角色。')


def validate_afdian_purchase_url(url):
    parsed = urlparse(str(url or '').strip())
    item_id = (
        parsed.path[len('/item/'):]
        if parsed.path.startswith('/item/') else '')
    valid_item = bool(
        item_id and '/' not in item_id
        and all(char.isalnum() or char in '-_' for char in item_id))
    if (parsed.scheme != 'https'
            or parsed.hostname not in ('ifdian.net', 'www.ifdian.net')
            or (parsed.path != '/order/create' and not valid_item)):
        raise ValueError('爱发电购买链接无效')
    return parsed.geturl()


def request_paid_purchase_link(
        base, token, tier, verify=True, session=None):
    tier = str(tier or '').strip().lower()
    if tier not in ('light', 'advanced'):
        raise ValueError('未知的付费档位')
    base = str(base or '').strip().rstrip('/')
    token = str(token or '').strip()
    if not base or not token:
        raise ValueError('支付服务尚未连接')
    client = session or requests
    response = client.post(
        base + '/test/afdian/item-link',
        headers={'Authorization': 'Bearer ' + token},
        json={'tier': tier},
        timeout=15,
        verify=verify)
    if response.status_code != 200:
        detail = ''
        try:
            detail = str(response.json().get('detail') or '')
        except Exception:
            detail = str(getattr(response, 'text', '') or '')[:100]
        raise RuntimeError(
            '创建购买链接失败：HTTP %s %s'
            % (response.status_code, detail))
    try:
        payload = response.json()
    except Exception as exc:
        raise RuntimeError('购买链接响应格式无效') from exc
    if (not isinstance(payload, dict)
            or str(payload.get('plan_id') or '') != tier):
        raise RuntimeError('购买链接档位不匹配')
    url = validate_afdian_purchase_url(payload.get('url'))
    return {
        'url': url,
        'plan_id': tier,
        'plan_name': str(payload.get('plan_name') or ''),
        'price_cny': float(payload.get('price_cny') or 0.0),
    }


def request_credit_package_link(
        base, token, package_id, verify=True, session=None):
    package_id = str(package_id or '').strip().lower()
    if not package_id:
        raise ValueError('MOD 积分加油包编号为空')
    base = str(base or '').strip().rstrip('/')
    token = str(token or '').strip()
    if not base or not token:
        raise ValueError('支付服务尚未连接')
    client = session or requests
    response = client.post(
        base + '/test/afdian/item-link',
        headers={'Authorization': 'Bearer ' + token},
        json={'package_id': package_id},
        timeout=15,
        verify=verify)
    if response.status_code != 200:
        detail = ''
        try:
            detail = str(response.json().get('detail') or '')
        except Exception:
            detail = str(getattr(response, 'text', '') or '')[:100]
        raise RuntimeError(
            '创建加油包购买链接失败：HTTP %s %s'
            % (response.status_code, detail))
    try:
        payload = response.json()
    except Exception as exc:
        raise RuntimeError('加油包购买链接响应格式无效') from exc
    if (not isinstance(payload, dict)
            or str(payload.get('package_id') or '') != package_id):
        raise RuntimeError('加油包购买链接编号不匹配')
    url = validate_afdian_purchase_url(payload.get('url'))
    return {
        'url': url,
        'package_id': package_id,
        'plan_name': str(payload.get('plan_name') or ''),
        'price_cny': float(payload.get('price_cny') or 0.0),
        'credits': float(payload.get('credits') or 0.0),
        'product_type': int(payload.get('product_type') or 1),
    }


def steam_launch_url(app_id=STEAM_GAME_APP_ID):
    return 'steam://rungameid/%s' % app_id


def launch_game_via_steam(app_id=STEAM_GAME_APP_ID):
    url = steam_launch_url(app_id)
    if hasattr(os, 'startfile'):
        os.startfile(url)
        return url
    if webbrowser.open(url, new=2):
        return url
    raise OSError('无法调用 Steam 启动协议')


def log_connection_manifest(provider, slot_count, manifest, sync_error=''):
    """Keep the manifest fingerprint in technical logs only."""
    app_log.event(
        'ui', 'gateway_manifest',
        provider=str(provider or ''),
        slots=int(slot_count or 0),
        manifest=str(manifest or '?'),
        sync_error=str(sync_error or ''))


def log_invite_usage(usage):
    """Record invite credit usage in technical logs, never in the UI."""
    usage = usage or {}
    app_log.event(
        'ui', 'invite_usage',
        plan_name=str(usage.get('plan_name') or ''),
        credits_used=float(usage.get('invite_credits_used') or 0.0),
        credits_limit=float(usage.get('invite_credits_limit') or 0.0),
        credits_remaining=(
            float(usage.get('invite_credits_remaining'))
            if usage.get('invite_credits_remaining') is not None else None),
        generation_exhausted=bool(usage.get('generation_exhausted')),
        expires_at=int(usage.get('invite_expires_at') or 0))


class LocalizedStringVar(tk.StringVar):
    """Tk StringVar that keeps a source string and localizes its display."""

    def __init__(self, master, translator, value=''):
        self._translator = translator
        self._source_value = str(value or '')
        super().__init__(
            master=master, value=self._translator(self._source_value))

    def set(self, value):
        self._source_value = str(value or '')
        super().set(self._translator(self._source_value))

    def source_value(self):
        return self._source_value

    def refresh_language(self):
        super().set(self._translator(self._source_value))


class VoiceApp:
    def __init__(self, root):
        global _current_ui_language
        self.root = root
        config = runtime_paths.load_config()
        self.ui_language = localization.detect_language(
            config, os.environ)
        self.ui_theme = ui_theme.detect_theme(config, os.environ)
        self._theme_palette = dict(ui_theme.THEMES[self.ui_theme])
        _current_ui_language = self.ui_language
        self._ui_text_sources = {}
        self._ui_tab_sources = []
        self._localized_vars = []
        self._log_history = []
        self._cache_counts = empty_cache_counts()
        self.compatibility_result = {}
        self.maintenance_summary = {}
        self.root.title(self._localize('活侠传云端配音'))
        self.root.geometry('1120x780')
        self.root.minsize(960, 750)

        product_mode = runtime_paths.product_mode()
        self.product_mode = product_mode
        configured_gateway = runtime_paths.configured_gateway_url()
        if product_mode:
            gateway_url = (
                os.environ.get('HUOXIA_GATEWAY_URL')
                or configured_gateway)
        else:
            gateway_url = (
                os.environ.get('HUOXIA_GATEWAY_URL')
                or config.get('gateway_url')
                or 'http://127.0.0.1:18000')
        gateway_url = gateway_url.strip().rstrip('/')
        self.gateway_url = gateway_url
        self.gateway_var = tk.StringVar(
            value=gateway_url)
        self.invite_var = tk.StringVar(
            value=config.get('gateway_invite_code') or '')
        self.game_var = tk.StringVar(value=config.get('game_path') or '')
        self.configured_output_device = str(
            config.get('output_device') or '').strip()
        self.output_device_var = tk.StringVar(
            value=self._localize('自动（系统默认）'))
        self.output_device_status_var = self._ui_var(
            value='正在使用系统默认输出')
        self.testing_output_device = False
        self.volume_var = tk.DoubleVar(
            value=runtime_paths.playback_volume_percent())
        self.volume_text_var = self._ui_var(
            value='%d%%'
            % runtime_paths.playback_volume_percent())
        self._volume_save_after = None
        speed = runtime_paths.playback_speed()
        self.playback_speed_var = tk.DoubleVar(value=speed)
        self.playback_speed_text_var = self._ui_var(
            value='%.2fx' % speed)
        self._speed_save_after = None
        self.auto_play_var = tk.BooleanVar(
            value=runtime_paths.auto_play_enabled())
        self.mod_prefetch_var = tk.BooleanVar(
            value=runtime_paths.mod_prefetch_enabled())
        self.runtime_var = self._ui_var(value='请选择游戏目录')
        self.compatibility_var = self._ui_var(
            value='兼容矩阵：等待选择游戏目录')
        self.status_var = self._ui_var(value='未连接')
        self.validity_var = self._ui_var(value='访问状态：未验证')
        self.mod_credit_var = self._ui_var(value='MOD 积分：未验证')
        self.purchase_status_var = self._ui_var(
            value='购买后复制爱发电自动回复的激活码，在“接入与运行”页兑换')
        self.friend_invite_status_var = self._ui_var(
            value='好友邀请码：使用已兑换的支持者激活码并完成连接后领取')
        self.opening_purchase = False
        self.issuing_friend_invite = False
        self.cache_status_var = self._ui_var(
            value=cache_status_text('', self._cache_counts))
        self.maintenance_var = self._ui_var(value='维护观测：尚未读取')
        self.product_version = str(
            runtime_paths.product_info().get('product_version') or 'dev')
        self.update_var = self._ui_var(
            value='客户端版本：%s' % self.product_version)
        self.available_release = {}
        self.update_token = ''
        self.access_token = ''
        self._access_token_expires_at = 0.0
        self._mod_credit_refresh_busy = False
        self._mod_credit_last_refresh = 0.0
        self._mod_credit_failure_streak = 0
        self._mod_credit_next_refresh_at = 0.0
        self._mod_credit_needs_reauth = False
        self.update_version = ''
        self.updating = False
        self.use_user_voice_var = tk.BooleanVar(
            value=bool(config.get('use_user_voice')))
        self.user_key_var = tk.StringVar(value='')
        self.user_voice_status_var = self._ui_var(
            value='个人音色库：未扫描')
        self.user_credit_var = self._ui_var(
            value=format_user_credit_status({}))
        self.project_info_cache_path = runtime_paths.runtime_file(
            'project_info_cache.json')
        self.project_info_source = (
            '本地缓存'
            if self.project_info_cache_path.is_file()
            else '内置默认')
        self.project_info_payload = (
            project_info_content.load_cached_project_info(
                self.project_info_cache_path))
        self.project_info_status_var = self._ui_var(
            value='项目说明：%s' % self.project_info_source)
        self.client_id = runtime_paths.ensure_client_id()
        self.gateway_verify = runtime_paths.gateway_verify()
        self.process = None
        self.tunnel_process = None
        self.restart_voice_after_exit = False
        self.validating = False
        self.exporting_diagnostics = False
        self.log_queue = queue.Queue()
        self.current_line_snapshot = None
        self.current_line_status_var = self._ui_var(
            value='当前台词：等待配音进程')
        self.control_command_seq = 0
        self.control_write_lock = threading.Lock()
        self.regenerating_current = False
        self.reporting_problem = False
        self.ui_language_var = tk.StringVar(
            value=localization.language_label(self.ui_language))
        self.ui_theme_var = tk.StringVar(
            value=ui_theme.theme_label(self.ui_theme))

        self._build()
        self._apply_theme_visuals()
        self._apply_interface_language()
        self._refresh_runtime_status()
        self._refresh_maintenance_status()
        self.root.after(100, self._poll_log)
        self.root.after(300, self._ensure_tunnel)
        self.root.after(MOD_CREDIT_REFRESH_MS, self._poll_mod_credits)
        self.root.protocol('WM_DELETE_WINDOW', self._close)
        self._refresh_status()

    def _localize(self, text):
        return localization.localize(text, self.ui_language)

    def _ui_var(self, value=''):
        variable = LocalizedStringVar(
            self.root, self._localize, value=value)
        self._localized_vars.append(variable)
        return variable

    def _set_widget_text(self, widget, source):
        source = str(source or '')
        self._ui_text_sources[str(widget)] = source
        widget.configure(text=self._localize(source))

    def _apply_static_localization(self):
        def visit(widget):
            key = str(widget)
            try:
                current = widget.cget('text')
            except (tk.TclError, AttributeError):
                current = ''
            if isinstance(current, str) and current:
                if key not in self._ui_text_sources:
                    self._ui_text_sources[key] = current
                try:
                    widget.configure(
                        text=self._localize(
                            self._ui_text_sources[key]))
                except (tk.TclError, AttributeError):
                    pass
            for child in widget.winfo_children():
                visit(child)

        visit(self.root)
        tab_ids = list(self.notebook.tabs())
        if not self._ui_tab_sources:
            self._ui_tab_sources[:] = [
                str(self.notebook.tab(tab_id, 'text') or '')
                for tab_id in tab_ids
            ]
        for tab_id, source in zip(tab_ids, self._ui_tab_sources):
            self.notebook.tab(tab_id, text=self._localize(source))

    def _apply_interface_language(self):
        global _current_ui_language
        _current_ui_language = self.ui_language
        self.root.title(self._localize('活侠传云端配音'))
        self._apply_static_localization()
        self._refresh_output_device_language()
        self._refresh_theme_selector_language()
        for variable in self._localized_vars:
            variable.refresh_language()
        self._render_project_info(
            self.project_info_payload, self.project_info_source)
        self._render_log_display()

    def _apply_theme_visuals(self):
        palette = ui_theme.apply_ttk_theme(self.root, self.ui_theme)
        self._theme_palette = palette
        if hasattr(self, 'log'):
            self.log.configure(
                background=palette['log_bg'],
                foreground=palette['log_fg'])
            self.log.tag_configure(
                'current',
                background=palette['log_current_bg'],
                foreground=palette['log_current_fg'],
                font=('Consolas', 9, 'bold'))
        if hasattr(self, 'project_info_text'):
            self.project_info_text.configure(
                background=palette['project_bg'],
                foreground=palette['project_fg'])
            self.project_info_text.tag_configure(
                'meta', foreground=palette['muted'], spacing3=10)
            self.project_info_text.tag_configure(
                'link', foreground=palette['link'], underline=True)
        if hasattr(self, 'invite_link'):
            self.invite_link.configure(foreground=palette['link'])
        self._refresh_theme_selector_language()

    def _refresh_theme_selector_language(self):
        if not hasattr(self, 'ui_theme_combo'):
            return
        self.ui_theme_combo.configure(values=[
            self._localize(label)
            for label, _theme in ui_theme.THEME_LABELS
        ])
        self.ui_theme_var.set(
            self._localize(ui_theme.theme_label(self.ui_theme)))

    def _change_ui_theme(self, _event=None):
        selected = self.ui_theme_var.get()
        theme = next((
            value for label, value in ui_theme.THEME_LABELS
            if self._localize(label) == selected
        ), self.ui_theme)
        if theme == self.ui_theme:
            return
        self.ui_theme = theme
        runtime_paths.save_config({'ui_theme': theme})
        self._apply_theme_visuals()

    def _change_ui_language(self, _event=None):
        language = localization.language_from_label(
            self.ui_language_var.get())
        if language == self.ui_language:
            return
        self.ui_language = language
        runtime_paths.save_config({'ui_language': language})
        self._apply_interface_language()

    def _build(self):
        outer = ttk.Frame(self.root, padding=(18, 14))
        outer.pack(fill='both', expand=True)

        header = ttk.Frame(outer, style='Header.TFrame', padding=(16, 12))
        header.pack(fill='x', pady=(0, 12))
        brand = ttk.Frame(header, style='Header.TFrame')
        brand.pack(side='left')
        ttk.Label(
            brand, text='音', style='BrandMark.TLabel').pack(
                side='left', padx=(0, 12))
        brand_text = ttk.Frame(brand, style='Header.TFrame')
        brand_text.pack(side='left')
        ttk.Label(
            brand_text, text='LOMVoiceCloud',
            style='Title.TLabel').pack(anchor='w')
        ttk.Label(
            brand_text, text='活侠传 · 云端实时配音',
            style='Subtitle.TLabel').pack(anchor='w')

        header_controls = ttk.Frame(header, style='Header.TFrame')
        header_controls.pack(side='right')
        ttk.Label(
            header_controls, text='主题：',
            style='HeaderMuted.TLabel').pack(side='left')
        self.ui_theme_combo = ttk.Combobox(
            header_controls, textvariable=self.ui_theme_var,
            values=[
                self._localize(label)
                for label, _theme in ui_theme.THEME_LABELS
            ],
            state='readonly', width=7)
        self.ui_theme_combo.pack(side='left', padx=(0, 12))
        self.ui_theme_combo.bind(
            '<<ComboboxSelected>>', self._change_ui_theme)
        ttk.Label(
            header_controls, text='语言：',
            style='HeaderMuted.TLabel').pack(side='left')
        self.ui_language_combo = ttk.Combobox(
            header_controls, textvariable=self.ui_language_var,
            values=[label for label, _value in localization.LANGUAGE_LABELS],
            state='readonly', width=10)
        self.ui_language_combo.pack(side='left')
        self.ui_language_combo.bind(
            '<<ComboboxSelected>>', self._change_ui_language)

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill='both', expand=True)
        connection_page = ttk.Frame(self.notebook, padding=8)
        user_voice_page = ttk.Frame(self.notebook, padding=8)
        log_page = ttk.Frame(self.notebook, padding=8)
        paid_page = ttk.Frame(self.notebook, padding=12)
        about_page = ttk.Frame(self.notebook, padding=14)
        self.log_page = log_page
        self.paid_page = paid_page
        self.purchase_buttons = {}

        connection_page.columnconfigure(0, weight=5)
        connection_page.columnconfigure(1, weight=4)
        connection_page.rowconfigure(0, weight=1)

        form = ttk.LabelFrame(
            connection_page, text='接入配置', padding=14,
            style='Card.TLabelframe')
        form.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        form.columnconfigure(1, weight=1)

        form_row = 0
        if not self.product_mode:
            ttk.Label(form, text='服务地址', style='Card.TLabel').grid(
                row=form_row, column=0, sticky='w',
                padx=(0, 8), pady=4)
            gateway_row = ttk.Frame(form, style='Card.TFrame')
            gateway_row.grid(
                row=form_row, column=1, sticky='ew', pady=4)
            ttk.Label(
                gateway_row,
                text=privacy.gateway_display(
                    self.gateway_var.get(), self.product_mode),
                style='Card.TLabel').pack(anchor='w')
            ttk.Label(
                gateway_row, text='开发者联调地址，仅源码模式显示',
                style='CardMuted.TLabel').pack(anchor='w')
            form_row += 1

        ttk.Label(
            form, text='邀请码 / 激活码（可选）',
            style='Card.TLabel').grid(
            row=form_row, column=0, sticky='w', padx=(0, 8), pady=4)
        ttk.Entry(form, textvariable=self.invite_var, show='*').grid(
            row=form_row, column=1, sticky='ew', pady=4)
        form_row += 1

        ttk.Label(form, text='游戏目录', style='Card.TLabel').grid(
            row=form_row, column=0, sticky='w', padx=(0, 8), pady=4)
        game_row = ttk.Frame(form, style='Card.TFrame')
        game_row.grid(row=form_row, column=1, sticky='ew', pady=4)
        game_row.columnconfigure(0, weight=1)
        ttk.Entry(game_row, textvariable=self.game_var).grid(
            row=0, column=0, sticky='ew')
        ttk.Button(game_row, text='选择', command=self._choose_game).grid(
            row=0, column=1, padx=(6, 0))
        form_row += 1

        ttk.Label(form, text='运行组件', style='Card.TLabel').grid(
            row=form_row, column=0, sticky='w', padx=(0, 8), pady=4)
        runtime_row = ttk.Frame(form, style='Card.TFrame')
        runtime_row.grid(row=form_row, column=1, sticky='ew', pady=4)
        runtime_row.columnconfigure(0, weight=1)
        ttk.Label(
            runtime_row, textvariable=self.runtime_var,
            style='CardMuted.TLabel').grid(row=0, column=0, sticky='w')
        self.runtime_button = ttk.Button(
            runtime_row, text='安装运行组件',
            command=self._install_runtime_component)
        self.runtime_button.grid(row=0, column=1, padx=(8, 0))
        form_row += 1

        ttk.Label(form, text='播放设备', style='Card.TLabel').grid(
            row=form_row, column=0, sticky='w', padx=(0, 8), pady=4)
        self.raw_output_device_values = self._output_device_choices()
        self.output_device_values = self._display_output_device_values(
            self.raw_output_device_values)
        output_row = ttk.Frame(form, style='Card.TFrame')
        output_row.grid(row=form_row, column=1, sticky='ew', pady=4)
        output_row.columnconfigure(0, weight=1)
        self.output_device_combo = ttk.Combobox(
            output_row, textvariable=self.output_device_var,
            values=self.output_device_values, state='readonly')
        self.output_device_combo.grid(
            row=0, column=0, columnspan=2, sticky='ew')
        self.test_output_button = ttk.Button(
            output_row, text='测试播放设备',
            command=self._test_output_device)
        ttk.Label(
            output_row, textvariable=self.output_device_status_var,
            style='CardMuted.TLabel').grid(
                row=1, column=0, sticky='w', pady=(4, 0))
        self.test_output_button.grid(
            row=2, column=0, columnspan=2, sticky='w', pady=(4, 0))
        self._select_initial_output_device()
        form_row += 1

        buttons = ttk.Frame(form, style='Card.TFrame')
        buttons.grid(
            row=form_row, column=0, columnspan=2,
            sticky='w', pady=(8, 0))
        ttk.Button(
            buttons, text='测试连接', command=self._test_connection,
            style='Primary.TButton').pack(side='left')
        ttk.Button(buttons, text='保存配置', command=self._save).pack(
            side='left', padx=6)
        if not self.product_mode:
            ttk.Button(
                buttons, text='重连服务',
                command=self._ensure_tunnel).pack(side='left')
        ttk.Button(
            buttons, text='启动游戏', command=self._start_game,
            style='Gold.TButton').pack(side='left', padx=6)

        status = ttk.LabelFrame(
            connection_page, text='运行状态', padding=12,
            style='Card.TLabelframe')
        status.grid(row=0, column=1, sticky='nsew', padx=(8, 0))
        ttk.Label(
            status, textvariable=self.status_var,
            style='Card.TLabel').pack(anchor='w')
        ttk.Label(
            status, textvariable=self.validity_var,
            style='CardMuted.TLabel').pack(anchor='w', pady=(3, 0))
        ttk.Label(
            status, textvariable=self.mod_credit_var,
            style='CardMuted.TLabel').pack(anchor='w')
        ttk.Label(
            status, textvariable=self.update_var,
            style='CardMuted.TLabel').pack(anchor='w')
        ttk.Label(
            status, textvariable=self.compatibility_var,
            style='CardMuted.TLabel').pack(anchor='w')
        ttk.Label(
            status, textvariable=self.cache_status_var,
            style='CardMuted.TLabel', wraplength=420, justify='left').pack(
                anchor='w', pady=(3, 0))
        volume_row = ttk.Frame(status, style='Card.TFrame')
        volume_row.pack(fill='x', pady=(8, 0))
        volume_head = ttk.Frame(volume_row, style='Card.TFrame')
        volume_head.pack(fill='x')
        ttk.Label(
            volume_head, text='整体配音音量',
            style='Card.TLabel').pack(side='left')
        ttk.Button(
            volume_head, text='恢复100%',
            command=self._reset_volume).pack(side='right')
        ttk.Label(
            volume_head, textvariable=self.volume_text_var,
            style='CardMuted.TLabel').pack(side='right', padx=(0, 6))
        self.volume_scale = ttk.Scale(
            volume_row, from_=0, to=125, variable=self.volume_var,
            command=self._on_volume_changed)
        self.volume_scale.pack(
            fill='x', expand=True, pady=(7, 0))
        speed_row = ttk.Frame(status, style='Card.TFrame')
        speed_row.pack(fill='x', pady=(6, 0))
        speed_head = ttk.Frame(speed_row, style='Card.TFrame')
        speed_head.pack(fill='x')
        ttk.Label(
            speed_head, text='整体播放语速',
            style='Card.TLabel').pack(side='left')
        ttk.Button(
            speed_head, text='恢复1.0x',
            command=self._reset_speed).pack(side='right')
        ttk.Label(
            speed_head, textvariable=self.playback_speed_text_var,
            style='CardMuted.TLabel').pack(side='right', padx=(0, 6))
        self.playback_speed_scale = ttk.Scale(
            speed_row, from_=runtime_paths.MIN_PLAYBACK_SPEED,
            to=runtime_paths.MAX_PLAYBACK_SPEED,
            variable=self.playback_speed_var,
            command=self._on_speed_changed)
        self.playback_speed_scale.pack(
            fill='x', expand=True, pady=(7, 0))
        self.auto_play_check = ttk.Checkbutton(
            status,
            text='线性剧情自动播放（读完一句后进入下一句）',
            variable=self.auto_play_var,
            command=self._toggle_auto_play)
        self.auto_play_check.pack(anchor='w', pady=(7, 0))
        self.mod_prefetch_check = ttk.Checkbutton(
            status,
            text='允许非原版剧情预读（消耗 MOD credits）',
            variable=self.mod_prefetch_var)
        self.mod_prefetch_check.pack(anchor='w', pady=(4, 0))
        controls = ttk.Frame(status, style='Card.TFrame')
        controls.pack(fill='x', pady=(8, 0))
        self.start_button = ttk.Button(
            controls, text='启动配音', command=self._start_voice,
            style='Primary.TButton')
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(
            controls, text='停止配音', command=self._stop_voice,
            state='disabled')
        self.stop_button.pack(side='left', padx=6)
        self.update_button = ttk.Button(
            controls, text='安装更新', command=self._install_update,
            state='disabled')
        self.update_button.pack(side='left', padx=(0, 6))

        user_voice_frame = ttk.LabelFrame(
            user_voice_page, text='个人音色库（可选）', padding=14,
            style='Card.TLabelframe')
        user_voice_frame.pack(fill='x')
        ttk.Checkbutton(
            user_voice_frame,
            text='优先使用同名个人 Breeze 音色（使用用户积分）',
            variable=self.use_user_voice_var).pack(anchor='w')
        key_row = ttk.Frame(user_voice_frame, style='Card.TFrame')
        key_row.pack(fill='x', pady=(8, 0))
        ttk.Label(
            key_row, text='开发者 API Key（brz_…）',
            style='Card.TLabel').pack(side='left')
        ttk.Entry(
            key_row, textvariable=self.user_key_var, show='*').pack(
                side='left', fill='x', expand=True, padx=(8, 8))
        self.scan_user_voice_button = ttk.Button(
            key_row, text='扫描同名音色',
            command=self._scan_user_voices, style='Primary.TButton')
        self.scan_user_voice_button.pack(side='right')
        ttk.Label(
            user_voice_frame, textvariable=self.user_voice_status_var,
            style='CardMuted.TLabel').pack(anchor='w', pady=(6, 0))
        ttk.Label(
            user_voice_frame, textvariable=self.user_credit_var,
            style='CardMuted.TLabel').pack(anchor='w', pady=(2, 0))
        guide_frame = ttk.LabelFrame(
            user_voice_page, text='创建与匹配规则', padding=14,
            style='Card.TLabelframe')
        guide_frame.pack(fill='x', pady=(10, 0))
        ttk.Label(
            guide_frame, text=USER_VOICE_GUIDE, justify='left',
            wraplength=900, style='Card.TLabel').pack(anchor='w')
        invite_row = ttk.Frame(guide_frame, style='Card.TFrame')
        invite_row.pack(fill='x', pady=(8, 0))
        ttk.Label(
            invite_row, text='Breeze 邀请链接：',
            style='Card.TLabel').pack(side='left')
        self.invite_link = ttk.Label(
            invite_row, text=BREEZE_INVITE_URL, cursor='hand2',
            style='Card.TLabel')
        self.invite_link.pack(side='left')
        self.invite_link.bind(
            '<Button-1>',
            lambda _event: self._open_project_link(BREEZE_INVITE_URL))

        log_tools = ttk.Frame(log_page)
        log_tools.pack(fill='x', pady=(0, 6))
        ttk.Label(
            log_tools,
            text='仅显示当前台词、预读生成和必要错误；完整诊断见 live_tts.log。',
            style='Muted.TLabel').pack(side='left')
        ttk.Button(
            log_tools, text='清空当前显示',
            command=self._clear_log_display).pack(side='right')
        self.diagnostic_button = ttk.Button(
            log_tools, text='导出诊断包',
            command=self._export_diagnostics)
        self.diagnostic_button.pack(side='right', padx=(0, 6))

        feedback_bar = ttk.Frame(
            log_page, style='Notice.TFrame', padding=(10, 7))
        feedback_bar.pack(fill='x', pady=(0, 6))
        ttk.Label(
            feedback_bar, text='需要反馈或协助？',
            style='Notice.TLabel').pack(side='left')
        self.log_qq_link = ttk.Label(
            feedback_bar,
            text='QQ群 432210965（点击复制群号）',
            cursor='hand2', style='NoticeLink.TLabel')
        self.log_qq_link.pack(side='left', padx=(7, 0))
        self.log_qq_link.bind(
            '<Button-1>', lambda _event: self._copy_qq_group())

        maintenance_row = ttk.Frame(log_page)
        maintenance_row.pack(fill='x', pady=(0, 6))
        ttk.Label(
            maintenance_row, textvariable=self.maintenance_var,
            style='Muted.TLabel', wraplength=760, justify='left').pack(
                side='left', fill='x', expand=True)
        ttk.Button(
            maintenance_row, text='刷新维护摘要',
            command=self._refresh_maintenance_status).pack(
                side='right', padx=(6, 0))

        tts_actions = ttk.Frame(log_page)
        tts_actions.pack(fill='x', pady=(0, 6))
        ttk.Label(
            tts_actions, textvariable=self.current_line_status_var,
            style='Muted.TLabel').pack(side='left')
        self.report_problem_button = ttk.Button(
            tts_actions, text='标记当前台词有问题',
            command=self._report_current_problem, state='disabled')
        self.report_problem_button.pack(side='right')
        self.regenerate_button = ttk.Button(
            tts_actions, text='重新生成当前台词',
            command=self._regenerate_current_line, state='disabled')
        self.regenerate_button.pack(side='right', padx=(0, 6))

        log_frame = ttk.LabelFrame(
            log_page, text='实时日志', padding=8,
            style='Card.TLabelframe')
        log_frame.pack(fill='both', expand=True)
        self.log = scrolledtext.ScrolledText(
            log_frame, wrap='word', state='disabled',
            font=('Consolas', 9), background='#101418', foreground='#d8e0e8')
        self.log.pack(fill='both', expand=True)
        self.log.tag_configure(
            'current', background='#ffd75e', foreground='#101418',
            font=('Consolas', 9, 'bold'))

        paid_page.columnconfigure(0, weight=1)
        paid_page.rowconfigure(1, weight=1)
        paid_intro = ttk.LabelFrame(
            paid_page, text='支持者权益', padding=(14, 10),
            style='Card.TLabelframe')
        paid_intro.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        ttk.Label(
            paid_intro,
            text='官方原版剧情免费使用；付费档位提供更深的后续预读、'
                 '月度非原版剧情 MOD credits 和好友邀请码。',
            style='Card.TLabel', justify='left',
            wraplength=980).pack(anchor='w')
        ttk.Label(
            paid_intro,
            text='数据为典型连续剧情下的体验估算，'
                 '实际受缓存命中和剧情分支影响。',
            style='CardMuted.TLabel').pack(anchor='w', pady=(4, 0))
        ttk.Label(
            paid_intro, textvariable=self.purchase_status_var,
            style='CardMuted.TLabel').pack(anchor='w', pady=(2, 0))
        friend_invite_row = ttk.Frame(
            paid_intro, style='Card.TFrame')
        friend_invite_row.pack(fill='x', pady=(8, 0))
        self.friend_invite_button = ttk.Button(
            friend_invite_row, text='领取月付好友邀请码',
            command=self._issue_friend_invite)
        self.friend_invite_button.pack(side='left')
        ttk.Label(
            friend_invite_row, textvariable=self.friend_invite_status_var,
            style='CardMuted.TLabel', justify='left',
            wraplength=760).pack(
                side='left', fill='x', expand=True, padx=(10, 0))

        paid_cards = ttk.Frame(paid_page)
        paid_cards.grid(row=1, column=0, sticky='nsew')
        for column in range(3):
            paid_cards.columnconfigure(
                column, weight=1, uniform='paid-card')
        paid_cards.rowconfigure(0, weight=1)
        for column, offer in enumerate(PAID_PLAN_OFFERS):
            card = ttk.LabelFrame(
                paid_cards, text=offer['name'], padding=(14, 8),
                style='Card.TLabelframe')
            card.grid(
                row=0, column=column, sticky='nsew',
                padx=(0 if column == 0 else 6,
                      0 if column == 2 else 6))
            card.columnconfigure(0, weight=1)
            card.rowconfigure(3, weight=1)
            ttk.Label(
                card, text=offer['tag'],
                style='PaidBadge.TLabel').grid(
                    row=0, column=0, sticky='w')
            ttk.Label(
                card, text=offer['price'],
                style='PaidPrice.TLabel').grid(
                    row=1, column=0, sticky='w', pady=(4, 6))
            audience_holder = ttk.Frame(
                card, style='Card.TFrame', height=34)
            audience_holder.grid(
                row=2, column=0, sticky='ew', pady=(0, 4))
            audience_holder.pack_propagate(False)
            ttk.Label(
                audience_holder, text=offer['audience'], justify='left',
                wraplength=290, style='CardMuted.TLabel').pack(
                    fill='both', expand=True, anchor='nw')
            feature_rows = ttk.Frame(card, style='Card.TFrame')
            feature_rows.grid(row=3, column=0, sticky='new')
            feature_rows.columnconfigure(0, weight=1)
            for feature_index, value in enumerate(offer['features']):
                row_height = (
                    PAID_FEATURE_ROW_HEIGHTS[feature_index]
                    if feature_index < len(PAID_FEATURE_ROW_HEIGHTS)
                    else 22)
                feature_row = ttk.Frame(
                    feature_rows, style='Card.TFrame',
                    height=row_height)
                feature_row.grid(
                    row=feature_index, column=0, sticky='ew')
                feature_row.pack_propagate(False)
                ttk.Label(
                    feature_row, text='• ' + value, justify='left',
                    wraplength=250, style='Card.TLabel').pack(
                        fill='both', expand=True, anchor='nw')
            if offer['button']:
                button = ttk.Button(
                    card, text=offer['button'],
                    style=offer['style'],
                    command=lambda tier=offer['tier']:
                    self._open_paid_plan(tier))
                button.grid(
                    row=4, column=0, sticky='ew', pady=(6, 0))
                self.purchase_buttons[offer['tier']] = button
            else:
                ttk.Label(
                    card, text='当前默认档位',
                    style='CardMuted.TLabel').grid(
                        row=4, column=0, sticky='w', pady=(6, 0))

        paid_footer = ttk.Frame(paid_page)
        paid_footer.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        paid_footer.columnconfigure(0, weight=3)
        paid_footer.columnconfigure(1, weight=2)
        mod_author_frame = ttk.LabelFrame(
            paid_footer, text='剧情 MOD 作者合作',
            padding=(14, 9), style='Card.TLabelframe')
        mod_author_frame.grid(
            row=0, column=0, sticky='nsew', padx=(0, 6))
        self.mod_author_link = ttk.Label(
            mod_author_frame,
            text='我是剧情MOD作者，想获得专属配音预读？',
            cursor='hand2', style='Link.TLabel')
        self.mod_author_link.pack(anchor='w')
        self.mod_author_link.bind(
            '<Button-1>', lambda _event: self._copy_qq_group())
        ttk.Label(
            mod_author_frame,
            text='点击上方链接复制 QQ 群号 432210965，'
                 '加入群聊与维护者沟通合作方式。',
            style='CardMuted.TLabel', justify='left').pack(
                anchor='w', pady=(4, 0))
        mod_credit_frame = ttk.LabelFrame(
            paid_footer, text='MOD 积分加油包',
            padding=(14, 9), style='Card.TLabelframe')
        mod_credit_frame.grid(
            row=0, column=1, sticky='nsew', padx=(6, 0))
        ttk.Label(
            mod_credit_frame,
            text='仅用于非原版剧情 MOD；'
                 '非原版角色无法生成且不扣费。',
            style='CardMuted.TLabel').pack(anchor='w')
        ttk.Button(
            mod_credit_frame, text='查看 MOD 积分加油包',
            command=self._open_credit_package_dialog,
            style='Primary.TButton').pack(
                anchor='w', pady=(7, 0))

        project_tools = ttk.Frame(about_page)
        project_tools.pack(fill='x', pady=(0, 8))
        ttk.Label(
            project_tools, textvariable=self.project_info_status_var,
            style='Muted.TLabel').pack(side='left')
        ttk.Button(
            project_tools, text='刷新项目说明',
            command=self._refresh_project_info).pack(side='right')
        self.project_info_text = scrolledtext.ScrolledText(
            about_page, wrap='word', state='disabled',
            font=('Microsoft YaHei UI', 10),
            background='#ffffff', foreground='#20242a',
            relief='flat', padx=10, pady=8)
        self.project_info_text.pack(fill='both', expand=True)
        self.project_info_text.tag_configure(
            'title', font=('Microsoft YaHei UI', 16, 'bold'),
            spacing3=8)
        self.project_info_text.tag_configure(
            'heading', font=('Microsoft YaHei UI', 12, 'bold'),
            spacing1=12, spacing3=5)
        self.project_info_text.tag_configure(
            'body', spacing3=5, lmargin1=4, lmargin2=4)
        self.project_info_text.tag_configure(
            'bullet', lmargin1=12, lmargin2=28, spacing3=3)
        self.project_info_text.tag_configure(
            'meta', foreground='#777', spacing3=10)
        self.project_info_text.tag_configure(
            'link', foreground='#1769aa', underline=True)

        self.notebook.add(connection_page, text='接入与运行')
        self.notebook.add(user_voice_page, text='个人音色库')
        self.notebook.add(log_page, text='实时日志')
        self.notebook.add(paid_page, text='付费支持')
        self.notebook.add(about_page, text='项目说明')
        self._render_project_info(
            self.project_info_payload, self.project_info_source)
        self._refresh_user_voice_status()
        self._refresh_user_credit_status()

    def _append_log(self, text, force=False):
        if not force:
            text = user_visible_log(text)
            if text is None:
                return
        text = privacy.redact_gateway_text(
            text,
            self.gateway_var.get(),
            product_mode=self.product_mode)
        source = text.rstrip()
        self._log_history.append(source)
        if len(self._log_history) > 500:
            self._log_history = self._log_history[-500:]
        self._insert_log_line(source)

    def _clear_log_display(self):
        self._log_history = []
        self._render_log_display()

    def _insert_log_line(self, source):
        current = '当前台词' in source or '當前台詞' in source
        tags = ('current',) if current else ()
        self.log.configure(state='normal')
        self.log.insert('end', self._localize(source) + '\n', tags)
        self.log.see('end')
        self.log.configure(state='disabled')

    def _render_log_display(self):
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        for source in self._log_history:
            current = '当前台词' in source or '當前台詞' in source
            tags = ('current',) if current else ()
            self.log.insert('end', self._localize(source) + '\n', tags)
        self.log.configure(state='disabled')
        self.log.see('end')

    def _refresh_maintenance_status(self):
        self.maintenance_summary = maintenance_metrics.summarize(
            runtime_paths.user_data_dir())
        self.maintenance_var.set(
            maintenance_metrics.format_summary(
                self.maintenance_summary))

    def _process_running(self):
        return (
            self.process is not None
            and self.process.poll() is None)

    def _next_control_id(self):
        self.control_command_seq += 1
        return 'ui-%d' % self.control_command_seq

    def _update_current_line_actions(self):
        running = self._process_running()
        snapshot = self.current_line_snapshot or {}
        has_line = bool(snapshot.get('id'))
        can_report = (
            running and has_line and not self.reporting_problem)
        can_regenerate = (
            running and has_line
            and bool(snapshot.get('can_regenerate_personal'))
            and not self.regenerating_current)
        self.report_problem_button.configure(
            state='normal' if can_report else 'disabled')
        self.regenerate_button.configure(
            state='normal' if can_regenerate else 'disabled')
        self.current_line_status_var.set(current_line_action_text(
            snapshot, running=running,
            regenerating=self.regenerating_current,
            reporting=self.reporting_problem))

    def _reset_current_line_actions(self, message='当前台词：等待配音进程'):
        self.current_line_snapshot = None
        self.regenerating_current = False
        self.reporting_problem = False
        try:
            self.report_problem_button.configure(state='disabled')
            self.regenerate_button.configure(state='disabled')
        except Exception:
            pass
        try:
            self.current_line_status_var.set(message)
        except Exception:
            pass

    def _send_control_command(self, command_line):
        process = self.process
        if (process is None or process.poll() is not None
                or process.stdin is None):
            self.current_line_status_var.set('当前台词：配音进程未运行')
            return False
        try:
            with self.control_write_lock:
                process.stdin.write(command_line + '\n')
                process.stdin.flush()
            return True
        except Exception as exc:
            self.current_line_status_var.set('当前台词：控制命令发送失败')
            self.log_queue.put(
                '[UI] 控制命令发送失败：%s' % str(exc)[:100])
            return False

    def _regenerate_current_line(self):
        snapshot = self.current_line_snapshot or {}
        if (not self._process_running() or not snapshot.get('id')
                or not snapshot.get('can_regenerate_personal')
                or self.regenerating_current):
            return
        credits = float(snapshot.get('estimated_credits') or 0.0)
        confirm = messagebox.askyesno(
            '重新生成当前台词',
            '将使用你的个人 Breeze 积分重新生成当前台词，'
            '仅更新本机个人音色缓存并立即播放。\n\n'
            '预计消耗约 %.2f credits。\n\n是否继续？' % credits)
        if not confirm:
            return
        payload = build_control_command(
            'regenerate_current', self._next_control_id(),
            snapshot_id=snapshot.get('id') or 0)
        if self._send_control_command(payload):
            self.regenerating_current = True
            self._update_current_line_actions()

    def _ask_problem_report(self):
        dialog = tk.Toplevel(self.root)
        dialog.title(self._localize('标记当前台词有问题'))
        dialog.transient(self.root)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill='both', expand=True)
        labels = [label for _reason_id, label in line_feedback.REASON_OPTIONS]
        display_labels = [self._localize(label) for label in labels]
        reason_by_label = {
            self._localize(label): reason_id
            for reason_id, label in line_feedback.REASON_OPTIONS
        }
        reason_var = tk.StringVar(
            value=self._localize(
                line_feedback.REASON_LABELS[line_feedback.DEFAULT_REASON]))
        note_var = tk.StringVar(value='')
        ttk.Label(frame, text=self._localize('问题类型')).grid(
            row=0, column=0, sticky='w', pady=(0, 4))
        combo = ttk.Combobox(
            frame, textvariable=reason_var, values=display_labels,
            state='readonly', width=30)
        combo.grid(row=0, column=1, sticky='ew', pady=(0, 8))
        ttk.Label(frame, text=self._localize('补充说明（可选）')).grid(
            row=1, column=0, sticky='w', pady=(0, 4))
        entry = ttk.Entry(frame, textvariable=note_var, width=34)
        entry.grid(row=1, column=1, sticky='ew', pady=(0, 10))
        result = {}

        def submit():
            reason = reason_by_label.get(reason_var.get()) or (
                line_feedback.normalize_reason(reason_var.get()))
            if not reason:
                return
            result['reason'] = reason
            result['note'] = line_feedback.normalize_note(
                note_var.get(), max_len=200)
            dialog.destroy()

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky='e')
        ttk.Button(
            buttons, text=self._localize('取消'),
            command=dialog.destroy).pack(
            side='right')
        ttk.Button(
            buttons, text=self._localize('提交标记'),
            command=submit).pack(
            side='right', padx=(0, 6))
        dialog.bind('<Return>', lambda _event: submit())
        dialog.grab_set()
        entry.focus_set()
        self.root.wait_window(dialog)
        return result or None

    def _report_current_problem(self):
        snapshot = self.current_line_snapshot or {}
        if (not self._process_running() or not snapshot.get('id')
                or self.reporting_problem):
            return
        selected = self._ask_problem_report()
        if not selected:
            return
        payload = build_control_command(
            'report_problem', self._next_control_id(),
            snapshot_id=snapshot.get('id') or 0,
            reason=selected.get('reason') or '',
            note=selected.get('note') or '')
        if self._send_control_command(payload):
            self.reporting_problem = True
            self._update_current_line_actions()

    def _handle_control_event(self, event):
        event_type = str((event or {}).get('type') or '')
        if event_type == 'current_line':
            previous_id = int(
                (self.current_line_snapshot or {}).get('id') or 0)
            self.current_line_snapshot = dict(event)
            if int(event.get('id') or 0) != previous_id:
                self._cache_counts = update_cache_counts(
                    self._cache_counts, event.get('source'))
                self.cache_status_var.set(cache_status_text(
                    event.get('source'), self._cache_counts))
                if (event.get('content_scope') == 'mod'
                        and event.get('source') == 'cloud'):
                    self._request_mod_credit_refresh()
            self._update_current_line_actions()
            return
        if event_type == 'regenerate_started':
            self.regenerating_current = True
            self._update_current_line_actions()
            return
        if event_type == 'regenerate_done':
            self.regenerating_current = False
            snapshot = self.current_line_snapshot or {}
            if (snapshot.get('id')
                    and int(snapshot.get('id') or 0)
                    == int(event.get('snapshot_id') or 0)):
                snapshot['take_revision'] = int(
                    event.get('take_revision')
                    or snapshot.get('take_revision') or 0)
                self.current_line_snapshot = snapshot
            self._update_current_line_actions()
            if event.get('stale'):
                self.current_line_status_var.set(
                    '个人音色已更新；当前台词已变化，未打断播放')
            else:
                self.current_line_status_var.set(
                    '当前台词：个人音色已重新生成并播放')
            return
        if event_type == 'regenerate_error':
            self.regenerating_current = False
            self._update_current_line_actions()
            message = str(event.get('message') or '重新生成失败')
            self.current_line_status_var.set('重新生成失败：%s' % message[:60])
            self.log_queue.put('[UI] 重新生成失败：%s' % message)
            return
        if event_type == 'feedback_done':
            self.reporting_problem = False
            self._update_current_line_actions()
            self.current_line_status_var.set(
                '问题已标记，等待后台汇总排查')
            return
        if event_type == 'feedback_error':
            self.reporting_problem = False
            self._update_current_line_actions()
            message = str(event.get('message') or '提交失败')
            self.current_line_status_var.set('问题标记失败：%s' % message[:60])
            self.log_queue.put('[UI] 问题标记失败：%s' % message)

    def _render_project_info(self, payload, source='云端动态'):
        payload = project_info_content.normalize_project_info(payload)
        self.project_info_payload = payload
        text = self.project_info_text
        text.configure(state='normal')
        text.delete('1.0', 'end')
        text.insert(
            'end',
            self._localize(payload.get('title') or '项目说明'),
            'title')
        meta = []
        if payload.get('updated_at'):
            meta.append(
                self._localize('更新于 ') + payload['updated_at'])
        if payload.get('version'):
            meta.append(
                self._localize('内容版本 %s' % payload['version']))
        meta.append(self._localize(source))
        text.insert('end', '\n' + ' · '.join(meta), 'meta')
        for index, section in enumerate(payload.get('sections') or []):
            kind = section.get('type')
            if kind == 'heading':
                text.insert(
                    'end',
                    '\n' + self._localize(section.get('text', '')),
                    'heading')
            elif kind == 'paragraph':
                text.insert(
                    'end',
                    '\n' + self._localize(section.get('text', '')),
                    'body')
            elif kind == 'bullets':
                for item in section.get('items') or []:
                    text.insert(
                        'end',
                        '\n• ' + self._localize(item), 'bullet')
            elif kind == 'link':
                url = section.get('url') or ''
                tag = 'link_%d' % index
                text.insert(
                    'end',
                    '\n' + self._localize(section.get('text', '')),
                    ('body', tag))
                text.tag_configure(
                    tag, foreground=self._theme_palette['link'],
                    underline=True)
                text.tag_bind(
                    tag, '<Button-1>',
                    lambda _event, value=url: self._open_project_link(value))
        text.configure(state='disabled')
        self.project_info_status_var.set('项目说明：%s' % source)

    def _open_project_link(self, url):
        if not url.startswith('https://'):
            return 'break'
        webbrowser.open(url, new=2)
        return 'break'

    def _copy_qq_group(self):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(QQ_FEEDBACK_GROUP)
            self.root.update_idletasks()
        except Exception:
            pass
        messagebox.showinfo(
            '加入QQ群',
            'QQ群号 %s 已复制。\n\n'
            '请打开 QQ 搜索该群号加入；MOD 作者可在群内说明'
            '专属配音预读需求。' % QQ_FEEDBACK_GROUP)
        return 'break'

    def _set_purchase_buttons(self, state):
        for button in getattr(self, 'purchase_buttons', {}).values():
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _open_paid_plan(self, tier):
        if getattr(self, 'opening_purchase', False):
            return
        base = self.gateway_var.get().strip().rstrip('/')
        if not base:
            messagebox.showerror(
                '无法获取付费版', '服务地址尚未配置，请先完成连接测试。')
            return
        self.opening_purchase = True
        self.purchase_status_var.set('正在创建爱发电购买链接...')
        self._set_purchase_buttons('disabled')
        threading.Thread(
            target=self._open_paid_plan_worker,
            args=(base, self.invite_var.get().strip(), str(tier)),
            daemon=True).start()

    def _open_paid_plan_worker(self, base, invite_code, tier):
        try:
            _data, token_payload, _payload, _usage = (
                self._verify_connection(base, invite_code))
            result = request_paid_purchase_link(
                base, token_payload.get('access_token') or '',
                tier, verify=self.gateway_verify)
        except Exception as exc:
            message = str(exc)[:160]
            self.root.after(
                0, lambda text=message:
                self._finish_paid_plan_error(text))
            return
        self.root.after(
            0, lambda value=result:
            self._finish_paid_plan_open(value))

    def _finish_paid_plan_error(self, message):
        self.opening_purchase = False
        self._set_purchase_buttons('normal')
        self.purchase_status_var.set('暂时无法创建购买链接')
        messagebox.showerror('无法获取付费版', message)

    def _issue_friend_invite(self):
        if self.issuing_friend_invite:
            return
        base = self.gateway_var.get().strip().rstrip('/')
        if not base:
            messagebox.showerror(
                '无法领取好友邀请码', '服务地址尚未配置，请先完成连接测试。')
            return
        self.issuing_friend_invite = True
        self.friend_invite_button.configure(state='disabled')
        self.friend_invite_status_var.set('好友邀请码：正在领取...')
        threading.Thread(
            target=self._issue_friend_invite_worker,
            args=(base, self.invite_var.get().strip()),
            daemon=True).start()

    def _issue_friend_invite_worker(self, base, invite_code):
        try:
            _service, token_payload, _manifest, _usage = (
                self._verify_connection(base, invite_code))
            result = issue_friend_invite(
                base, token_payload.get('access_token') or '',
                verify=self.gateway_verify)
        except FriendInviteError as exc:
            message = str(exc)[:160]
            self.root.after(
                0, lambda text=message:
                self._finish_friend_invite_error(text, no_quota=True))
            return
        except Exception as exc:
            message = str(exc)[:160]
            self.root.after(
                0, lambda text=message:
                self._finish_friend_invite_error(text, no_quota=False))
            return
        self.root.after(
            0, lambda payload=result:
            self._finish_friend_invite(payload))

    def _finish_friend_invite_error(self, message, no_quota=False):
        self.issuing_friend_invite = False
        self.friend_invite_button.configure(state='normal')
        self.friend_invite_status_var.set(
            '好友邀请码：暂无可领取额度（需先兑换月付主激活码）'
            if no_quota else '好友邀请码：领取失败，请稍后重试')
        messagebox.showinfo('好友邀请码', message)

    def _finish_friend_invite(self, payload):
        self.issuing_friend_invite = False
        remaining = (payload or {}).get('remaining_friend_invites')
        self.friend_invite_button.configure(
            state=('normal' if remaining is None or int(remaining) > 0
                   else 'disabled'))
        text = format_friend_invite_result(payload)
        code = str((payload or {}).get('code') or '').strip()
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(code)
            self.root.update_idletasks()
        except tk.TclError:
            pass
        if remaining is None:
            status = '好友邀请码已领取并复制到剪贴板（仅显示一次，请妥善保存）'
        elif int(remaining) > 0:
            status = '好友邀请码已领取并复制；本月还可再领取 %d 张' % int(
                remaining)
        else:
            status = '好友邀请码已领取并复制到剪贴板（当前额度已全部领取）'
        self.friend_invite_status_var.set(status)
        app_log.event(
            'ui', 'friend_invite_issued',
            access_hours=int((payload or {}).get('access_hours') or 0),
            mod_credits_grant=float(
                (payload or {}).get('mod_credits_grant') or 0.0))
        messagebox.showinfo(
            '好友邀请码', text + '\n\n邀请码已复制到剪贴板。')

    def _finish_paid_plan_open(self, result):
        self.opening_purchase = False
        self._set_purchase_buttons('normal')
        name = result.get('plan_name') or result.get('plan_id') or '支持者方案'
        url = result.get('url') or ''
        if not url or not webbrowser.open(url, new=2):
            self.purchase_status_var.set('浏览器未能打开爱发电页面')
            messagebox.showerror(
                '无法打开浏览器',
                '未能打开爱发电购买页面，请检查系统默认浏览器。')
            return
        self.purchase_status_var.set(
            '已打开爱发电：%s；付款后复制自动回复激活码，'
            '到“接入与运行”页兑换' % name)
        app_log.event(
            'ui', 'paid_purchase_link_opened',
            tier=str(result.get('plan_id') or ''),
            price_cny=float(result.get('price_cny') or 0.0))

    def _open_credit_package_dialog(self):
        existing = getattr(self, 'credit_package_dialog', None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_force()
                    return
            except tk.TclError:
                pass
        dialog = tk.Toplevel(self.root)
        self.credit_package_dialog = dialog
        dialog.title(self._localize('MOD 积分加油包'))
        dialog.geometry('900x500')
        dialog.minsize(850, 480)
        dialog.transient(self.root)
        dialog.configure(background=self._theme_palette['bg'])
        dialog.protocol(
            'WM_DELETE_WINDOW',
            lambda: self._close_credit_package_dialog(dialog))
        outer = ttk.Frame(dialog, padding=(18, 14))
        outer.pack(fill='both', expand=True)
        ttk.Label(
            outer, text=self._localize('MOD 积分加油包'),
            style='Title.TLabel').pack(anchor='w')
        ttk.Label(
            outer,
            text=self._localize(
                'credits 仅用于非原版剧情 MOD 配音；官方原版剧情始终免费。'
                '购买后由爱发电自动回复激活码，回到接入页兑换，credits '
                '永久计入当前账号。'),
            style='Muted.TLabel', justify='left',
            wraplength=840).pack(anchor='w', pady=(4, 12))
        cards = ttk.Frame(outer)
        cards.pack(fill='both', expand=True)
        for column in range(3):
            cards.columnconfigure(
                column, weight=1, uniform='credit-package')
        cards.rowconfigure(0, weight=1)
        for column, offer in enumerate(MOD_CREDIT_PACKAGE_OFFERS):
            card = ttk.LabelFrame(
                cards, text=self._localize(offer['name']),
                padding=(14, 12), style='Card.TLabelframe')
            card.grid(
                row=0, column=column, sticky='nsew',
                padx=(0 if column == 0 else 7,
                      0 if column == 2 else 7))
            card.columnconfigure(0, weight=1)
            card.rowconfigure(4, weight=1)
            ttk.Label(
                card, text=self._localize(offer['credits']),
                style='PaidBadge.TLabel').grid(
                    row=0, column=0, sticky='w')
            ttk.Label(
                card, text=self._localize(offer['price']),
                style='PaidPrice.TLabel').grid(
                    row=1, column=0, sticky='w', pady=(6, 3))
            ttk.Label(
                card, text=self._localize(offer['estimate']),
                style='Card.TLabel').grid(
                    row=2, column=0, sticky='w')
            ttk.Label(
                card, text=self._localize(offer['description']),
                style='CardMuted.TLabel', justify='left',
                wraplength=230).grid(
                    row=4, column=0, sticky='nw', pady=(10, 0))
            if offer.get('enabled'):
                ttk.Button(
                    card, text=self._localize('获取加油包'),
                    style='Gold.TButton',
                    command=lambda package_id=offer['id']:
                    self._open_credit_package(package_id)).grid(
                        row=5, column=0, sticky='ew', pady=(10, 0))
            else:
                ttk.Button(
                    card, text=self._localize('配置商品后开放'),
                    state='disabled').grid(
                        row=5, column=0, sticky='ew', pady=(10, 0))
        ttk.Label(
            outer,
            text=self._localize(
                '三档位于同一爱发电商品页，请在页面内选择对应档位。'
                '付款后复制自动随机回复的激活码，到接入页兑换；'
                '可生成句数为按平均台词长度的估算。'),
            style='Muted.TLabel', justify='left',
            wraplength=840).pack(anchor='w', pady=(8, 0))
        package_notice = ttk.Frame(
            outer, style='Notice.TFrame', padding=(10, 7))
        package_notice.pack(fill='x', pady=(6, 0))
        ttk.Label(
            package_notice,
            text=self._localize(
                '注意：非原版角色无法生成配音，也不会扣除 MOD credits。'),
            style='Notice.TLabel', justify='left').pack(anchor='w')
        adapt_row = ttk.Frame(
            package_notice, style='Notice.TFrame')
        adapt_row.pack(fill='x', pady=(3, 0))
        ttk.Label(
            adapt_row,
            text=self._localize('需要非原版角色适配，请加入'),
            style='Notice.TLabel').pack(side='left')
        self.package_adaptation_link = ttk.Label(
            adapt_row,
            text=self._localize('QQ群 432210965 详谈'),
            cursor='hand2', style='NoticeLink.TLabel')
        self.package_adaptation_link.pack(side='left', padx=(4, 0))
        self.package_adaptation_link.bind(
            '<Button-1>', lambda _event: self._copy_qq_group())
        self._center_dialog(dialog, 900, 500)

    def _center_dialog(self, dialog, width, height):
        try:
            self.root.update_idletasks()
            x = self.root.winfo_rootx() + max(
                0, (self.root.winfo_width() - width) // 2)
            y = self.root.winfo_rooty() + max(
                0, (self.root.winfo_height() - height) // 2)
            dialog.geometry('%dx%d+%d+%d' % (width, height, x, y))
        except tk.TclError:
            pass

    def _close_credit_package_dialog(self, dialog):
        try:
            dialog.destroy()
        finally:
            if getattr(self, 'credit_package_dialog', None) is dialog:
                self.credit_package_dialog = None

    def _open_credit_package(self, package_id):
        if getattr(self, 'opening_purchase', False):
            return
        base = self.gateway_var.get().strip().rstrip('/')
        if not base:
            messagebox.showerror(
                '无法购买加油包', '服务地址尚未配置，请先完成连接测试。')
            return
        self.opening_purchase = True
        self.purchase_status_var.set('正在创建 MOD 积分加油包购买链接...')
        threading.Thread(
            target=self._open_credit_package_worker,
            args=(base, self.invite_var.get().strip(), str(package_id)),
            daemon=True).start()

    def _open_credit_package_worker(self, base, invite_code, package_id):
        try:
            _data, token_payload, _payload, _usage = (
                self._verify_connection(base, invite_code))
            result = request_credit_package_link(
                base, token_payload.get('access_token') or '',
                package_id, verify=self.gateway_verify)
        except Exception as exc:
            message = str(exc)[:160]
            self.root.after(
                0, lambda text=message:
                self._finish_credit_package_error(text))
            return
        self.root.after(
            0, lambda value=result:
            self._finish_credit_package_open(value))

    def _finish_credit_package_error(self, message):
        self.opening_purchase = False
        self.purchase_status_var.set('暂时无法创建加油包购买链接')
        messagebox.showerror('无法购买加油包', message)

    def _finish_credit_package_open(self, result):
        self.opening_purchase = False
        url = result.get('url') or ''
        if not url or not webbrowser.open(url, new=2):
            self.purchase_status_var.set('浏览器未能打开爱发电加油包页面')
            messagebox.showerror(
                '无法打开浏览器',
                '未能打开爱发电加油包页面，请检查系统默认浏览器。')
            return
        self.purchase_status_var.set(
            '已打开爱发电：%s；付款后复制自动回复激活码，'
            '到“接入与运行”页兑换' % (
                result.get('plan_name') or 'MOD 积分加油包'))
        app_log.event(
            'ui', 'credit_package_purchase_link_opened',
            package_id=str(result.get('package_id') or ''),
            credits=float(result.get('credits') or 0.0),
            price_cny=float(result.get('price_cny') or 0.0))

    def _check_project_info(self, base, token):
        if not base or not token:
            return
        try:
            response = None
            for attempt in range(2):
                try:
                    response = requests.get(
                        base.rstrip('/') + '/test/project_info',
                        headers={'Authorization': 'Bearer ' + token},
                        timeout=15, verify=self.gateway_verify)
                    break
                except (
                        requests.exceptions.ConnectionError,
                        requests.exceptions.ConnectTimeout,
                        requests.exceptions.ChunkedEncodingError):
                    if attempt:
                        raise
                    time.sleep(0.35)
            if response is None:
                raise RuntimeError('项目说明请求未返回响应')
            if response.status_code == 429:
                self.root.after(
                    0, lambda: self.project_info_status_var.set(
                        '项目说明：刷新过于频繁，继续显示缓存'))
                return
            response.raise_for_status()
            payload = project_info_content.normalize_project_info(
                response.json())
            try:
                project_info_content.save_cached_project_info(
                    self.project_info_cache_path, payload)
            except Exception:
                pass
        except Exception as exc:
            self.root.after(
                0, lambda message=str(exc)[:70]:
                self.project_info_status_var.set(
                    '项目说明：在线加载失败，继续显示缓存（%s）'
                    % message))
            return
        self.root.after(
            0, lambda data=payload: self._render_project_info(
                data, '云端动态'))

    def _refresh_project_info(self):
        base = self.gateway_var.get().strip().rstrip('/')
        invite_code = self.invite_var.get().strip()
        if not base:
            self.project_info_status_var.set('项目说明：服务地址未配置')
            return
        self.project_info_status_var.set('项目说明：正在刷新...')
        threading.Thread(
            target=self._refresh_project_info_worker,
            args=(base, invite_code), daemon=True).start()

    def _refresh_project_info_worker(self, base, invite_code):
        try:
            _data, token_payload, _payload, _usage = (
                self._verify_connection(base, invite_code))
            token = token_payload.get('access_token') or ''
        except Exception as exc:
            message = str(exc)[:100]
            self.root.after(
                0, lambda text=message:
                self.project_info_status_var.set(
                    '项目说明：验证失败（%s）' % text))
            return
        self._check_project_info(base, token)

    def _output_device_choices(self):
        self.output_device_scan_error = ''
        try:
            devices = audio_player.list_output_devices()
        except Exception as exc:
            self.output_device_scan_error = str(exc)
            devices = []
        return ['自动（系统默认）'] + devices

    def _display_output_device_values(self, values):
        return [
            self._localize(value) if value == '自动（系统默认）' else value
            for value in values
        ]

    @staticmethod
    def _is_auto_output_device(value):
        return str(value or '') in {
            '自动（系统默认）',
            localization.localize('自动（系统默认）', 'zh-Hans'),
            localization.localize('自动（系统默认）', 'zh-Hant'),
        }

    def _refresh_output_device_language(self):
        raw = getattr(self, 'raw_output_device_values', None)
        if raw is None:
            return
        was_auto = self._is_auto_output_device(
            self.output_device_var.get())
        self.output_device_values = self._display_output_device_values(raw)
        self.output_device_combo.configure(
            values=self.output_device_values)
        if was_auto:
            self.output_device_var.set(
                self._localize('自动（系统默认）'))

    def _select_initial_output_device(self):
        values = self.raw_output_device_values
        desired = self.configured_output_device
        if desired and desired in values:
            self.output_device_var.set(desired)
            self.output_device_status_var.set('当前输出：%s' % desired)
        elif desired:
            self.output_device_var.set(
                self._localize('自动（系统默认）'))
            self.output_device_status_var.set(
                '「%s」不可用，已回退系统默认' % desired)
        elif audio_player.DEFAULT_OUTPUT_DEVICE in values:
            self.output_device_var.set(audio_player.DEFAULT_OUTPUT_DEVICE)
            self.output_device_status_var.set(
                '当前输出：%s' % audio_player.DEFAULT_OUTPUT_DEVICE)
        else:
            self.output_device_var.set(
                self._localize('自动（系统默认）'))
            self.output_device_status_var.set(
                '正在使用系统默认输出')
        self.output_device_combo.bind(
            '<<ComboboxSelected>>', self._on_output_device_changed)

    def _on_output_device_changed(self, _event=None):
        value = self.output_device_var.get()
        if self._is_auto_output_device(value):
            self.output_device_status_var.set('正在使用系统默认输出')
        else:
            self.output_device_status_var.set('当前输出：%s' % value)

    def _test_output_device(self):
        if self.testing_output_device:
            return
        self.testing_output_device = True
        self.test_output_button.configure(state='disabled')
        self.output_device_status_var.set('播放设备测试：正在播放三声提示音...')
        threading.Thread(
            target=self._test_output_device_worker,
            args=(self._selected_output_device(),),
            daemon=True).start()

    def _test_output_device_worker(self, device):
        try:
            result = audio_player.play_test_chime(device, count=3)
            text = (
                '播放设备测试完成：%s [%s]，请确认听到了三声提示音'
                % (result.get('device_name') or '系统默认',
                   result.get('host_name') or '系统接口'))
            self.root.after(0, lambda value=text:
                            self._finish_output_device_test(value))
        except Exception as exc:
            message = '播放设备测试失败：%s' % str(exc)[:120]
            self.root.after(0, lambda value=message:
                            self._finish_output_device_test(value, True))

    def _finish_output_device_test(self, message, error=False):
        self.testing_output_device = False
        self.test_output_button.configure(state='normal')
        self.output_device_status_var.set(message)
        if error:
            messagebox.showerror('播放设备测试失败', message)

    def _selected_output_device(self):
        value = self.output_device_var.get()
        return '' if self._is_auto_output_device(value) else value

    def _on_volume_changed(self, value):
        percent = max(0, min(125, int(round(float(value)))))
        self.volume_text_var.set(
            '%d%%（下一句生效）' % percent)
        if self._volume_save_after is not None:
            try:
                self.root.after_cancel(self._volume_save_after)
            except Exception:
                pass
        self._volume_save_after = self.root.after(
            350, self._persist_volume)

    def _persist_volume(self):
        self._volume_save_after = None
        percent = max(0, min(125, int(round(self.volume_var.get()))))
        runtime_paths.save_config({
            'playback_volume_percent': percent,
        })
        self.volume_text_var.set(
            '%d%%（下一句生效）' % percent)

    def _reset_volume(self):
        if self._volume_save_after is not None:
            try:
                self.root.after_cancel(self._volume_save_after)
            except Exception:
                pass
            self._volume_save_after = None
        percent = runtime_paths.DEFAULT_PLAYBACK_VOLUME_PERCENT
        self.volume_var.set(percent)
        self.volume_text_var.set(
            '%d%%（下一句生效）' % percent)
        self._persist_volume()

    def _on_speed_changed(self, value):
        speed = max(
            runtime_paths.MIN_PLAYBACK_SPEED,
            min(runtime_paths.MAX_PLAYBACK_SPEED,
                round(float(value), 2)))
        self.playback_speed_text_var.set('%.2fx' % speed)
        if self._speed_save_after is not None:
            try:
                self.root.after_cancel(self._speed_save_after)
            except Exception:
                pass
        self._speed_save_after = self.root.after(
            350, self._persist_speed)

    def _persist_speed(self):
        self._speed_save_after = None
        speed = max(
            runtime_paths.MIN_PLAYBACK_SPEED,
            min(runtime_paths.MAX_PLAYBACK_SPEED,
                round(float(self.playback_speed_var.get()), 2)))
        runtime_paths.save_config({
            'playback_speed': speed,
        })
        self.playback_speed_text_var.set('%.2fx' % speed)

    def _reset_speed(self):
        if self._speed_save_after is not None:
            try:
                self.root.after_cancel(self._speed_save_after)
            except Exception:
                pass
            self._speed_save_after = None
        speed = runtime_paths.DEFAULT_PLAYBACK_SPEED
        self.playback_speed_var.set(speed)
        self.playback_speed_text_var.set('%.2fx' % speed)
        self._persist_speed()

    def _toggle_auto_play(self):
        enabled = bool(self.auto_play_var.get())
        runtime_paths.save_config({
            'auto_play_enabled': enabled,
        })
        app_log.event(
            'ui', 'auto_play_toggle', enabled=enabled)

    def _export_diagnostics(self):
        if self.exporting_diagnostics:
            return
        initial_name = diagnostics.diagnostic_filename(
            self.product_version)
        output = filedialog.asksaveasfilename(
            title='导出诊断包',
            defaultextension='.zip',
            initialfile=initial_name,
            filetypes=[('ZIP 压缩包', '*.zip')])
        if not output:
            return
        self.exporting_diagnostics = True
        self.diagnostic_button.configure(state='disabled')
        self.status_var.set('正在生成诊断包...')
        ui_log = self.log.get('1.0', 'end-1c')
        process_running = bool(
            self.process is not None
            and self.process.poll() is None)
        args = (
            output,
            ROOT,
            runtime_paths.user_root(),
            runtime_paths.user_data_dir(),
            self.product_version,
            self.game_var.get().strip(),
            ui_log,
            process_running,
            self.gateway_var.get().strip().rstrip('/'),
            self.product_mode,
        )
        threading.Thread(
            target=self._diagnostic_worker,
            args=args,
            daemon=True).start()

    def _diagnostic_worker(
            self, output, app_root, user_root, user_data,
            product_version, game_path, ui_log, process_running,
            gateway_url, product_mode):
        try:
            path = diagnostics.export_bundle(
                output,
                app_root,
                user_root,
                user_data,
                product_version=product_version,
                game_path=game_path,
                ui_log=ui_log,
                voice_process_running=process_running,
                gateway_url=gateway_url,
                product_mode=product_mode)
        except Exception as exc:
            self.root.after(
                0, lambda message=str(exc): self._diagnostic_failed(
                    message))
            return
        self.root.after(
            0, lambda result=path: self._diagnostic_done(str(result)))

    def _diagnostic_done(self, path):
        self.exporting_diagnostics = False
        self.diagnostic_button.configure(state='normal')
        self.status_var.set('诊断包已导出')
        self._append_log('[诊断] 诊断包已导出：%s' % path)
        app_log.event('ui', 'diagnostic_export', path=path)
        messagebox.showinfo(
            '诊断包已导出',
            '诊断包已保存到：\n%s\n\n'
            '请通过 GitHub 私密安全报告或私下渠道发送。压缩包不包含 '
            'config.json、邀请码、API Key、完整台词、说话人或本机绝对路径。'
            % path)

    def _diagnostic_failed(self, message):
        message = privacy.redact_gateway_text(
            message,
            self.gateway_var.get(),
            product_mode=self.product_mode)
        self.exporting_diagnostics = False
        self.diagnostic_button.configure(state='normal')
        self.status_var.set('诊断包导出失败')
        self._append_log('[诊断] 导出失败：%s' % message[:240])
        messagebox.showerror(
            '诊断包导出失败',
            message[:500])

    def _save(self):
        values = {
            'gateway_url': self.gateway_var.get().strip().rstrip('/'),
            'gateway_invite_code': self.invite_var.get().strip(),
            'use_user_voice': bool(self.use_user_voice_var.get()),
            'output_device': self._selected_output_device(),
            'playback_volume_percent': max(
                0, min(125, int(round(self.volume_var.get())))),
            'playback_speed': max(
                runtime_paths.MIN_PLAYBACK_SPEED,
                min(runtime_paths.MAX_PLAYBACK_SPEED,
                    round(float(self.playback_speed_var.get()), 2))),
            'auto_play_enabled': bool(self.auto_play_var.get()),
            'mod_prefetch_enabled': bool(self.mod_prefetch_var.get()),
        }
        entered_key = self.user_key_var.get().strip()
        if entered_key:
            try:
                user_voice.save_api_key(entered_key)
            except ValueError as exc:
                messagebox.showerror('Breeze Key 无效', str(exc)[:300])
                return False
            self.user_key_var.set('')
            self._refresh_user_voice_status()
        game = self.game_var.get().strip()
        if game:
            values['game_path'] = game
        runtime_paths.save_config(values)
        self.status_var.set('配置已保存')
        self._append_log('[UI] 配置已保存到 %s' % runtime_paths.config_path())
        return True

    def _refresh_user_voice_status(self):
        key = user_voice.load_api_key()
        state = user_voice.load_state()
        matches = state.get('matches') or {}
        ambiguous = state.get('ambiguous_matches') or {}
        if not key:
            self.user_voice_status_var.set('个人音色库：未配置 Breeze Key')
            return
        try:
            user_voice.validate_api_key(key)
        except ValueError:
            self.user_voice_status_var.set(
                '个人音色库：Key 格式不正确，请重新填写开发者 API Key')
            return
        if matches or ambiguous:
            self.user_voice_status_var.set(
                '个人音色库：已匹配 %d 个角色，跳过 %d 个同名冲突'
                % (len(matches), len(ambiguous)))
        elif state.get('scanned_at'):
            count = int(state.get('personal_voice_count') or 0)
            if count <= 0:
                self.user_voice_status_var.set(
                    '个人音色库：已扫描，该 Breeze 账号没有个人音色')
            else:
                self.user_voice_status_var.set(
                    '个人音色库：已扫描 %d 个，但没有与角色标准名精确匹配'
                    % count)
        else:
            self.user_voice_status_var.set(
                '个人音色库：Key 已保存，请扫描同名音色')

    def _refresh_user_credit_status(self):
        status = user_credit_meter.load_status()
        if status:
            self.user_credit_var.set(format_user_credit_status(status))
        elif self.use_user_voice_var.get():
            self.user_credit_var.set('个人音色积分：本次尚无统计')
        else:
            self.user_credit_var.set('个人音色积分：未启用')

    def _scan_user_voices(self):
        entered_key = self.user_key_var.get().strip()
        try:
            if entered_key:
                user_voice.save_api_key(entered_key)
                self.user_key_var.set('')
            key = user_voice.validate_api_key(
                user_voice.load_api_key())
        except ValueError as exc:
            messagebox.showerror(
                'Breeze Key 无效',
                str(exc)[:300])
            return
        self.scan_user_voice_button.configure(state='disabled')
        self.user_voice_status_var.set('个人音色库：正在扫描...')
        thread = threading.Thread(
            target=self._scan_user_voice_worker,
            args=(key,), daemon=True)
        thread.start()

    def _scan_user_voice_worker(self, key):
        try:
            base = self.gateway_var.get().strip().rstrip('/')
            invite_code = self.invite_var.get().strip()
            if not base:
                raise RuntimeError('请先配置云端网关')
            _data, _token, payload, _usage = self._verify_connection(
                base, invite_code)
            obj = payload.get('obj_map') or {}
            if not obj:
                raise RuntimeError('网关 manifest 未返回角色映射')
            state = user_voice.discover_personal_voices(obj, key)
            user_voice.save_state(state)
            matches = state.get('matches') or {}
            runtime_paths.save_config({
                'use_user_voice': bool(matches),
            })
            self.root.after(
                0, lambda: self._scan_user_voice_done(
                    len(matches), state.get('personal_voice_count', 0),
                    len(state.get('ambiguous_matches') or {})))
        except Exception as exc:
            self.root.after(
                0, lambda message=str(exc): self._scan_user_voice_failed(
                    message))

    def _scan_user_voice_done(
            self, match_count, voice_count, ambiguous_count):
        self.scan_user_voice_button.configure(state='normal')
        self.use_user_voice_var.set(match_count > 0)
        self._refresh_user_voice_status()
        self.log_queue.put(
            '[用户音色] 扫描完成：个人音色 %d 个，唯一匹配角色 %d 个，'
            '同名冲突跳过 %d 个'
            % (voice_count, match_count, ambiguous_count))
        if match_count == 0:
            if voice_count <= 0:
                message = (
                    '当前 Breeze 账号没有个人音色。请先创建并保存个人音色，'
                    '再回到这里扫描。')
            elif ambiguous_count > 0:
                message = (
                    '扫描到 %d 个个人音色，但没有唯一匹配到角色名。'
                    '请检查音色是否使用了完全相同的角色标准中文名，'
                    '并处理同名的重复音色。' % voice_count)
            else:
                message = (
                    '扫描到 %d 个个人音色，但没有与角色标准中文名精确匹配。'
                    '音色名称不能带前后缀，例如应命名为“赵活”而不是'
                    '“赵活-新版”。' % voice_count)
            self.user_voice_status_var.set(message[:80])
            messagebox.showwarning('没有匹配到个人声线', message)
        if self.process is not None and self.process.poll() is None:
            self.user_voice_status_var.set(
                '个人音色库：已扫描 %d 个同名角色（配音进程重启后生效）'
                % match_count)
            self.log_queue.put(
                '[用户音色] 配音进程正在运行，需要重启后才能加载本次扫描结果')
            if messagebox.askyesno(
                    '个人音色已更新',
                    '新的同名音色扫描结果需要重启配音进程才能生效。'
                    '是否立即重启配音？'):
                self.restart_voice_after_exit = True
                self.status_var.set('正在重启配音以加载个人音色...')
                self._stop_voice()

    def _scan_user_voice_failed(self, message):
        message = privacy.redact_gateway_text(
            message,
            self.gateway_var.get(),
            product_mode=self.product_mode)
        self.scan_user_voice_button.configure(state='normal')
        self.user_voice_status_var.set('个人音色库：扫描失败')
        self.log_queue.put('[用户音色] 扫描失败：%s' % message[:160])
        messagebox.showerror('个人音色扫描失败', message[:200])

    def _choose_game(self):
        path = filedialog.askdirectory(
            title=self._localize('选择活侠传游戏目录'))
        if path:
            self.game_var.set(path)
            issue = game_path.path_error(path)
            if issue:
                messagebox.showwarning('游戏路径不支持', issue)
            self._refresh_runtime_status()

    def _refresh_runtime_status(self):
        game = self.game_var.get().strip()
        if not self._game_valid():
            self.runtime_var.set('请选择游戏目录')
            self.compatibility_var.set('兼容矩阵：等待选择游戏目录')
            self._set_widget_text(
                self.runtime_button, '安装运行组件')
            self.runtime_button.configure(state='disabled')
            return
        issue = game_path.path_error(game)
        if issue:
            self.runtime_var.set('游戏路径含中文，请移至纯英文路径')
            self.compatibility_var.set('兼容矩阵：路径不符合要求')
            self._set_widget_text(
                self.runtime_button, '安装运行组件')
            self.runtime_button.configure(state='disabled')
            return
        try:
            state = bepinex_install.inspect_runtime(ROOT, game)
        except Exception as exc:
            self.runtime_var.set('检查失败')
            self.compatibility_var.set('兼容矩阵：检查失败')
            self._set_widget_text(
                self.runtime_button, '修复运行组件')
            self.runtime_button.configure(state='normal')
            self._append_log('[运行组件] 检查失败：%s' % exc)
            return
        self.compatibility_result = compatibility_matrix.runtime_match(state)
        self.compatibility_var.set(
            '兼容矩阵：%s' % (
                self.compatibility_result.get('summary') or '未识别'))
        runtime_kind = str(state.get('runtime_kind') or '')
        if runtime_kind == 'bepinex6':
            if state['complete'] and state.get('plugin_supported'):
                text = (
                    '已检测到 BepInEx 6（原生加载）')
            elif state['complete']:
                text = 'BepInEx 6 需配合 LOMAssistant 使用'
            elif state.get('missing'):
                text = (
                    'BepInEx 6 不完整（缺少 %d 个核心文件）'
                    % len(state['missing']))
            else:
                text = 'BepInEx 6 不可用'
            self.runtime_var.set(text)
            self._set_widget_text(self.runtime_button, '保留现有组件')
            self.runtime_button.configure(state='disabled')
            return
        if not state['package_available']:
            self.runtime_var.set('产品未内置 BepInEx')
            self._set_widget_text(self.runtime_button, '安装运行组件')
            self.runtime_button.configure(state='disabled')
            return
        if state['complete']:
            if state['bundle_match']:
                self.runtime_var.set(
                    '已安装（BepInEx %s）'
                    % bepinex_install.BEPINEX_VERSION)
            else:
                self.runtime_var.set(
                    '已检测到 BepInEx 5，如异常可点击修复')
            self._set_widget_text(self.runtime_button, '修复运行组件')
            self.runtime_button.configure(state='normal')
        else:
            missing = len(state['missing'])
            if (runtime_kind == 'unknown'
                    or missing >= len(bepinex_install.REQUIRED_FILES)):
                text = '未安装'
            else:
                text = '不完整（缺少 %d 个核心文件）' % missing
            self.runtime_var.set(text)
            self._set_widget_text(self.runtime_button, '安装运行组件')
            self.runtime_button.configure(state='normal')

    def _install_runtime_component(self):
        if not self._game_valid():
            messagebox.showerror(
                '游戏目录无效',
                '请先选择包含 Mortal.exe 的游戏目录。')
            return False
        if plugin_install.is_game_running():
            messagebox.showwarning(
                '游戏正在运行',
                '安装或修复运行组件前，请先完全退出游戏。')
            return False
        state = bepinex_install.inspect_runtime(
            ROOT, self.game_var.get().strip())
        if state.get('runtime_kind') == 'bepinex6':
            messagebox.showinfo(
                '保留现有运行组件',
                '当前游戏使用 BepInEx 6。为避免导致 LOMAssistant 不可用，'
                '产品不会安装或覆盖 BepInEx 5。\n\n'
                '请保留现有 BepInEx 6；产品会安装原生 BepInEx 6 台词插件。')
            self._refresh_runtime_status()
            return False
        if state['complete'] and state['bundle_match']:
            detail = '当前运行组件已完整，是否重新覆盖修复？'
        elif state['complete']:
            detail = (
                '检测到已有 BepInEx。修复会覆盖内置版本涉及的核心文件，'
                '覆盖前会保存原文件备份。是否继续？')
        else:
            detail = (
                '将为游戏安装 BepInEx %s 和台词录制插件。'
                '已有同名核心文件会先备份。是否继续？'
                % bepinex_install.BEPINEX_VERSION)
        if not messagebox.askyesno('安装运行组件', detail):
            return False
        try:
            self.root.configure(cursor='watch')
            runtime_result = bepinex_install.install_runtime(
                ROOT,
                self.game_var.get().strip(),
                runtime_paths.user_root())
            plugin_result = plugin_install.install_plugin(
                ROOT,
                self.game_var.get().strip(),
                runtime_paths.user_data_dir())
            self._append_log(
                '[运行组件] BepInEx %s 已就绪，更新 %d 个文件，插件=%s'
                % (bepinex_install.BEPINEX_VERSION,
                   len(runtime_result['written']),
                   '已更新' if plugin_result['copied'] else '无变化'))
            self._refresh_runtime_status()
            return True
        except Exception as exc:
            self._append_log('[运行组件] 安装失败：%s' % exc)
            messagebox.showerror(
                '运行组件安装失败',
                '请完全退出游戏后重试。\n\n%s' % exc)
            self._refresh_runtime_status()
            return False
        finally:
            self.root.configure(cursor='')

    def _ensure_runtime_ready(self):
        game = self.game_var.get().strip()
        state = bepinex_install.inspect_runtime(ROOT, game)
        if state.get('runtime_kind') == 'bepinex6':
            if state['complete']:
                bepinex_install.register_game(
                    game, runtime_paths.user_root())
                return True
            messagebox.showerror(
                'BepInEx 6 不完整',
                '检测到 BepInEx 6，但核心文件不完整。为避免破坏'
                ' LOMAssistant，产品不会自动降级为 BepInEx 5。\n\n'
                '请先修复 BepInEx 6，再重新启动配音。')
            return False
        if state['complete']:
            bepinex_install.register_game(
                game, runtime_paths.user_root())
            return True
        if not state['package_available']:
            messagebox.showerror(
                '缺少运行组件',
                '产品包未内置 BepInEx，请重新安装或更新产品。')
            return False
        if not messagebox.askyesno(
                '缺少运行组件',
                '当前游戏没有完整的 BepInEx，台词插件无法加载。\n\n'
                '是否立即安装 BepInEx %s？'
                % bepinex_install.BEPINEX_VERSION):
            return False
        return self._install_runtime_component()

    def _ensure_tunnel(self):
        """For local test URLs, start SSH forwarding automatically."""
        if runtime_paths.product_mode():
            return
        parsed = urlparse(self.gateway_var.get().strip())
        if parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
            return
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        if port != 18000:
            return
        if self._port_open(port):
            self.status_var.set('已连接现有本地网关隧道')
            return
        if self.tunnel_process is not None and self.tunnel_process.poll() is None:
            return
        tunnel_host = os.environ.get('HUOXIA_DEV_TUNNEL_HOST', '').strip()
        tunnel_key = os.environ.get('HUOXIA_DEV_TUNNEL_KEY', '').strip()
        if not tunnel_host or not tunnel_key:
            self._append_log(
                '[UI] 未配置 HUOXIA_DEV_TUNNEL_HOST / '
                'HUOXIA_DEV_TUNNEL_KEY，无法自动连接本地测试网关。')
            self.status_var.set('本地测试隧道未配置')
            return
        key = Path(tunnel_key).expanduser()
        if not key.is_file():
            self._append_log(
                '[UI] 未找到 HUOXIA_DEV_TUNNEL_KEY 指定的 SSH 私钥。')
            self.status_var.set('缺少 SSH 私钥，无法自动连接测试网关')
            return
        ssh = shutil.which('ssh.exe') or shutil.which('ssh')
        if not ssh:
            self._append_log('[UI] 找不到 ssh.exe。')
            return
        cmd = [
            ssh, '-i', str(key),
            '-o', 'IdentitiesOnly=yes',
            '-o', 'BatchMode=yes',
            '-o', 'ExitOnForwardFailure=yes',
            '-o', 'ServerAliveInterval=30',
            '-N', '-L', '18000:127.0.0.1:8000',
            tunnel_host,
        ]
        try:
            self.tunnel_process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding='utf-8', errors='replace', bufsize=1,
                creationflags=(
                    subprocess.CREATE_NO_WINDOW
                    if os.name == 'nt' else 0))
        except Exception as exc:
            self._append_log('[UI] 自动隧道启动失败：%s' % exc)
            self.status_var.set('自动隧道启动失败')
            return
        self._append_log('[UI] 已自动建立本地 SSH 隧道。')
        self.status_var.set('正在连接本地网关...')
        threading.Thread(
            target=self._read_tunnel,
            args=(self.tunnel_process,), daemon=True).start()

    @staticmethod
    def _port_open(port):
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.4):
                return True
        except OSError:
            return False

    def _read_tunnel(self, process):
        try:
            for line in process.stdout:
                if line.strip():
                    self.log_queue.put('[隧道] ' + line.rstrip())
        finally:
            self.log_queue.put(('__TUNNEL_EXIT__', process.poll()))

    def _test_connection(self):
        if self.process is not None and self.process.poll() is None:
            messagebox.showinfo('提示', '配音已经启动。')
            return
        if not self._save():
            return
        self.status_var.set('正在测试连接...')
        threading.Thread(target=self._test_worker, daemon=True).start()

    def _test_worker(self):
        base = self.gateway_var.get().strip().rstrip('/')
        invite_code = self.invite_var.get().strip()
        if not base:
            self._ui_status('服务地址未配置')
            self.log_queue.put(
                '[UI] 测试失败：产品包未配置云端网关地址。')
            return
        try:
            data, token_payload, payload, usage = self._verify_connection(
                base, invite_code)
            self._update_invite_state(usage)
            slots = len((payload.get('voice_slots') or {}).get('slots') or [])
            self._ui_status(connection_status_text(
                data.get('provider'), slots, bool(invite_code)))
            log_connection_manifest(
                data.get('provider'), slots,
                payload.get('version', '?'),
                payload.get('sync_error', ''))
            self._check_product_update(
                base, token_payload.get('access_token') or '')
            self._check_project_info(
                base, token_payload.get('access_token') or '')
        except InviteCodeError as exc:
            label = '邀请码无效' if invite_code else '公开访问暂未开放'
            self._ui_status(label)
            self.log_queue.put('[UI] %s：%s' % (label, exc))
        except Exception as exc:
            self._ui_status('连接失败：%s' % str(exc)[:100])
            self.log_queue.put('[UI] 连接失败：%s' % exc)

    def _verify_connection(self, base, invite_code):
        result = verify_connection(
            base, invite_code, self.client_id,
            verify=self.gateway_verify)
        token_payload = result[1] if isinstance(result, tuple) else {}
        self.access_token = str(
            (token_payload or {}).get('access_token') or '')
        try:
            expires_in = int((token_payload or {}).get('expires_in') or 0)
        except (TypeError, ValueError):
            expires_in = 0
        self._access_token_expires_at = (
            time.monotonic() + expires_in if expires_in > 0 else 0.0)
        self._mod_credit_failure_streak = 0
        self._mod_credit_next_refresh_at = 0.0
        self._mod_credit_needs_reauth = False
        return result

    def _check_product_update(self, base, token):
        if not self.product_mode or not token:
            return
        try:
            response = requests.get(
                base.rstrip('/') + '/test/product',
                headers={'Authorization': 'Bearer ' + token},
                timeout=15, verify=self.gateway_verify)
            if response.status_code == 404:
                return
            response.raise_for_status()
            release = response.json()
        except Exception:
            return
        current = version_tuple(self.product_version)
        latest = version_tuple(release.get('version'))
        if latest <= current:
            return
        self.available_release = release
        self.update_token = token
        self.update_version = str(release.get('version') or '')

        def apply_update():
            self.update_var.set(
                '客户端版本：%s → %s（服务端有更新）'
                % (self.product_version, release.get('version')))
            if self.update_version != getattr(
                    self, '_announced_update_version', ''):
                self._announced_update_version = self.update_version
                self.log_queue.put(
                    '[更新] 发现新版本 %s，当前版本 %s；%s'
                    % (release.get('version'), self.product_version,
                       release.get('notes') or '可点击“安装更新”自动升级'))
            self.status_var.set(
                '发现新版本 %s，可继续当前测试或安装更新'
                % release.get('version'))
            self.update_button.configure(state='normal')
        self.root.after(0, apply_update)

    def _install_update(self):
        if self.updating or not self.available_release:
            return
        version = str(self.available_release.get('version') or '')
        try:
            incremental = updater.incremental_metadata(
                self.available_release, self.product_version)
        except Exception:
            incremental = None
        mode = '增量更新' if incremental else '完整安装包'
        size = (
            int(incremental.get('file_size') or 0)
            if incremental else int(
                self.available_release.get('file_size') or 0))
        size_text = (
            '，约 %.1f MB' % (size / 1048576.0)
            if size else '')
        if not messagebox.askyesno(
                '安装更新',
                '将通过%s下载并安装版本 %s%s。\n\n'
                '安装前会停止当前配音，用户配置和本地配音缓存会保留。'
                '是否继续？' % (mode, version, size_text)):
            return
        self.update_button.configure(state='disabled')
        self.status_var.set('正在下载更新 %s...' % version)
        self.log_queue.put(
            '[更新] 开始下载版本 %s（%s）' % (version, mode))
        args = (
            self.gateway_var.get().strip().rstrip('/'),
            self.update_token,
            dict(self.available_release),
            runtime_paths.user_root() / 'updates',
            self.product_version,
        )
        threading.Thread(
            target=self._download_update_worker,
            args=args,
            daemon=True).start()

    def _download_update_worker(
            self, base, token, release, destination_dir,
            current_version):
        last_report = [0.0]

        def progress(received, total, percent):
            now = time.time()
            if percent not in (-1, 100) and now - last_report[0] < 0.5:
                return
            last_report[0] = now
            if total:
                message = '[更新] 已下载 %.1f / %.1f MB（%d%%）' % (
                    received / 1048576.0, total / 1048576.0, percent)
                status = '正在下载更新：%d%%' % percent
            else:
                message = '[更新] 已下载 %.1f MB' % (
                    received / 1048576.0)
                status = '正在下载更新...'
            self.root.after(0, lambda: self.status_var.set(status))
            self.log_queue.put(message)

        try:
            incremental = updater.incremental_metadata(
                release, current_version)
            if incremental:
                target = updater.download_incremental(
                    base, token, release, current_version,
                    destination_dir,
                    verify=self.gateway_verify,
                    progress=progress)
                kind = 'incremental'
            else:
                target = updater.download_update(
                    base, token, release, destination_dir,
                    verify=self.gateway_verify,
                    progress=progress)
                kind = 'full'
        except Exception as exc:
            self.root.after(
                0, lambda message=str(exc): self._update_failed(message))
            return
        self.root.after(
            0, lambda path=target, mode=kind:
            self._apply_downloaded_update(path, mode))

    def _update_failed(self, message):
        message = privacy.redact_gateway_text(
            message,
            self.gateway_var.get(),
            product_mode=self.product_mode)
        self.status_var.set('更新失败')
        self.log_queue.put('[更新] 失败：%s' % message[:240])
        self.update_button.configure(
            state='normal' if self.available_release else 'disabled')
        messagebox.showerror('更新失败', message[:400])

    def _apply_downloaded_update(self, package_path, kind='full'):
        version = str(self.available_release.get('version') or '')
        self.status_var.set('正在安装更新 %s...' % version)
        package_label = '增量补丁' if kind == 'incremental' else '安装包'
        self.log_queue.put(
            '[更新] %s校验通过，准备重启并安装' % package_label)
        if self.process is not None and self.process.poll() is None:
            self._stop_voice(wait=True)
        if (self.tunnel_process is not None
                and self.tunnel_process.poll() is None):
            try:
                self.tunnel_process.terminate()
            except Exception:
                pass
        try:
            release = self.available_release or {}
            app_log.event(
                'ui', 'update_install', version=version,
                installer=str(package_path), update_kind=kind)
            if kind == 'incremental':
                incremental = updater.incremental_metadata(
                    release, self.product_version)
                if incremental is None:
                    raise updater.UpdateError('增量更新基线已失效')
                updater.launch_incremental_update(
                    package_path,
                    ROOT.parent,
                    os.getpid(),
                    incremental['base_version'],
                    incremental['version'])
            else:
                updater.launch_update(
                    package_path,
                    ROOT.parent,
                    os.getpid(),
                    expected_sha256=str(release.get('sha256') or ''),
                    expected_size=int(release.get('file_size') or 0))
        except Exception as exc:
            self._update_failed(str(exc))
            return
        self.updating = True
        self.root.destroy()

    def _update_invite_state(self, usage):
        usage = usage or {}
        plan_name = str(usage.get('plan_name') or '体验券')
        if usage.get('access_type') == 'public':
            self.validity_var.set('访问状态：公开账号')
        else:
            self.validity_var.set(format_invite_validity(
                usage.get('invite_expires_at') or 0))
        self._apply_mod_credit_balance(usage)
        if 'friend_invites_available' in usage:
            available = max(
                0, int(usage.get('friend_invites_available') or 0))
            issued = max(0, int(usage.get('friend_invites_issued') or 0))
            button = getattr(self, 'friend_invite_button', None)
            if available > 0:
                if button is not None:
                    button.configure(state='normal')
                self.friend_invite_status_var.set(
                    '好友邀请码：可领取 %d 张，点击左侧按钮获取' % available)
            elif issued > 0:
                if button is not None:
                    button.configure(state='disabled')
                self.friend_invite_status_var.set(
                    '好友邀请码：当前额度已领取（邀请码仅显示一次）')
            else:
                if button is not None:
                    button.configure(state='disabled')
                self.friend_invite_status_var.set(
                    '好友邀请码：暂无可领取额度（需先兑换月付主激活码）')
        log_invite_usage(dict(usage, plan_name=plan_name))

    def _apply_mod_credit_balance(self, usage):
        mod_var = getattr(self, 'mod_credit_var', None)
        text = mod_credit_text(usage)
        if mod_var is not None and text is not None:
            mod_var.set(text)

    def _poll_mod_credits(self):
        try:
            self._request_mod_credit_refresh()
        finally:
            try:
                self.root.after(
                    MOD_CREDIT_REFRESH_MS, self._poll_mod_credits)
            except tk.TclError:
                pass

    def _request_mod_credit_refresh(self, force=False):
        """Refresh MOD credits without blocking the Tk event loop."""
        if getattr(self, '_mod_credit_refresh_busy', False):
            return False
        token = str(getattr(self, 'access_token', '') or '')
        needs_reauth = bool(getattr(
            self, '_mod_credit_needs_reauth', False))
        process = getattr(self, 'process', None)
        if (not token and not needs_reauth) or process is None:
            return False
        try:
            if process.poll() is not None:
                return False
        except Exception:
            return False
        base = str(self.gateway_var.get() or '').strip().rstrip('/')
        if not base:
            return False
        now = time.monotonic()
        next_refresh = float(getattr(
            self, '_mod_credit_next_refresh_at', 0.0) or 0.0)
        if not force and now < next_refresh:
            return False
        last = float(getattr(self, '_mod_credit_last_refresh', 0.0) or 0.0)
        if not force and now - last < MOD_CREDIT_REFRESH_MIN_INTERVAL:
            return False
        expires_at = float(getattr(
            self, '_access_token_expires_at', 0.0) or 0.0)
        refresh_first = bool(
            needs_reauth
            or not token
            or (expires_at > 0 and now >= (
                expires_at - MOD_CREDIT_TOKEN_REFRESH_SKEW_SECONDS)))
        invite_var = getattr(self, 'invite_var', None)
        invite_code = (
            str(invite_var.get() or '').strip()
            if invite_var is not None else '')
        client_id = str(getattr(self, 'client_id', '') or '')
        self._mod_credit_refresh_busy = True
        self._mod_credit_last_refresh = now
        threading.Thread(
            target=self._refresh_mod_credits_worker,
            args=(
                base,
                '' if refresh_first else token,
                invite_code,
                client_id,
            ),
            daemon=True).start()
        return True

    def _schedule_mod_credit_retry(self):
        streak = min(
            int(getattr(self, '_mod_credit_failure_streak', 0) or 0) + 1,
            5)
        self._mod_credit_failure_streak = streak
        delay = min(
            MOD_CREDIT_RETRY_MAX_SECONDS,
            MOD_CREDIT_RETRY_BASE_SECONDS * (2 ** (streak - 1)))
        self._mod_credit_next_refresh_at = time.monotonic() + delay

    def _refresh_mod_credits_worker(
            self, base, token, invite_code='', client_id=''):
        def exchange_token():
            payload = exchange_access(
                base, invite_code,
                client_id or str(getattr(self, 'client_id', '') or ''),
                verify=self.gateway_verify)
            fresh = str((payload or {}).get('access_token') or '')
            if not fresh:
                raise InviteCodeError('服务端没有返回 access_token')
            try:
                expires_in = int(
                    (payload or {}).get('expires_in') or 0)
            except (TypeError, ValueError):
                expires_in = 0
            self.access_token = fresh
            self._access_token_expires_at = (
                time.monotonic() + expires_in
                if expires_in > 0 else 0.0)
            self._mod_credit_needs_reauth = False
            return fresh

        try:
            current_token = str(token or '')
            if not current_token:
                current_token = exchange_token()
            try:
                usage = fetch_usage(
                    base, current_token, verify=self.gateway_verify)
            except UsageTokenError:
                self._mod_credit_needs_reauth = True
                current_token = exchange_token()
                usage = fetch_usage(
                    base, current_token, verify=self.gateway_verify)
        except Exception:
            self._mod_credit_needs_reauth = True
            self._schedule_mod_credit_retry()
            return
        finally:
            self._mod_credit_refresh_busy = False
        self._mod_credit_failure_streak = 0
        self._mod_credit_next_refresh_at = 0.0
        try:
            self.root.after(
                0, lambda payload=usage:
                self._apply_mod_credit_balance(payload))
        except (tk.TclError, RuntimeError):
            pass

    def _ui_status(self, text):
        self.root.after(0, lambda: self.status_var.set(text))

    def _show_live_log(self):
        notebook = getattr(self, 'notebook', None)
        page = getattr(self, 'log_page', None)
        if notebook is not None and page is not None:
            notebook.select(page)

    def _start_voice(self):
        if self.process is not None and self.process.poll() is None:
            messagebox.showinfo('提示', '配音已经在运行。')
            return
        if self.validating:
            return
        if not self._game_valid():
            messagebox.showerror(
                '游戏目录无效',
                '请先选择包含 Mortal.exe 的游戏目录。')
            return
        issue = game_path.path_error(self.game_var.get().strip())
        if issue:
            messagebox.showerror('游戏路径不支持', issue)
            return
        if not self._ensure_plugin_installed():
            return
        if not self._save():
            return
        invite_code = self.invite_var.get().strip()
        if not self.gateway_var.get().strip():
            messagebox.showerror(
                '服务地址未配置',
                '产品包未配置云端网关地址，请联系发布者更新软件。')
            return
        if self.use_user_voice_var.get():
            state = user_voice.load_state()
            if not user_voice.load_api_key() or not (state.get('matches') or {}):
                messagebox.showerror(
                    '个人音色库未准备',
                    '已启用个人音色，但还没有有效的同名音色扫描结果。'
                    '请先填写 Breeze API Key 并点击“扫描同名音色”。')
                return
        self._show_live_log()
        self.validating = True
        self.start_button.configure(state='disabled')
        self.status_var.set('正在验证访问权限...')
        self.log_queue.put('[UI] 启动前验证访问权限...')
        threading.Thread(
            target=self._preflight_worker,
            args=(self.gateway_var.get().strip().rstrip('/'), invite_code),
            daemon=True).start()

    def _preflight_worker(self, base, invite_code):
        try:
            data, token_payload, payload, usage = self._verify_connection(
                base, invite_code)
        except InviteCodeError as exc:
            self.root.after(
                0, lambda message=str(exc): self._preflight_failed(message))
            return
        except Exception as exc:
            self.root.after(
                0, lambda message=str(exc): self._preflight_failed(
                    '无法连接配音网关：%s' % message[:120]))
            return
        self.root.after(
            0, lambda usage_payload=usage: self._preflight_ready(
                usage_payload))
        self._check_product_update(
            base, token_payload.get('access_token') or '')
        self._check_project_info(
            base, token_payload.get('access_token') or '')

    def _preflight_ready(self, usage):
        self.validating = False
        self._update_invite_state(usage)
        self._launch_voice_process()

    def _preflight_failed(self, message):
        message = privacy.redact_gateway_text(
            message,
            self.gateway_var.get(),
            product_mode=self.product_mode)
        self.validating = False
        self.start_button.configure(
            state='normal' if self._game_valid() else 'disabled')
        self.status_var.set('未启动：访问权限或网关不可用')
        self._append_log('[UI] 启动已取消：%s' % message)
        messagebox.showerror('无法启动配音', message)

    def _launch_voice_process(self):
        self.validating = False
        self._cache_counts = empty_cache_counts()
        self.cache_status_var.set(cache_status_text('', self._cache_counts))
        user_credit_meter.clear_status()
        self.user_credit_var.set(
            '个人音色积分：等待会话启动'
            if self.use_user_voice_var.get()
            else '个人音色积分：未启用')
        device = self._selected_output_device()
        cmd = build_voice_command(
            sys.executable,
            ROOT / 'engine' / 'live_tts.py',
            device)
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        env['PYTHONIOENCODING'] = 'utf-8'
        env['NO_COLOR'] = '1'
        env['HUOXIA_UI_MODE'] = '1'
        env['HUOXIA_UI_CONTROL'] = '1'
        try:
            self.process = subprocess.Popen(
                cmd, cwd=str(ROOT), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace',
                bufsize=1,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    if os.name == 'nt' else 0))
        except Exception as exc:
            self.start_button.configure(state='normal')
            messagebox.showerror('启动失败', str(exc))
            return
        self.start_button.configure(state='disabled')
        self.stop_button.configure(state='normal')
        self.status_var.set('配音进程中...')
        app_log.event('ui', 'voice_process_start', pid=self.process.pid)
        self._reset_current_line_actions('当前台词：等待配音进程读取台词')
        threading.Thread(
            target=self._read_process, args=(self.process,),
            daemon=True).start()
        threading.Thread(
            target=self._read_control, args=(self.process,),
            daemon=True).start()

    def _read_process(self, process):
        try:
            for line in process.stdout:
                app_log.write_line(
                    'live_tts',
                    privacy.redact_gateway_text(
                        line.rstrip(),
                        self.gateway_url,
                        product_mode=self.product_mode))
                visible = user_visible_log(line)
                if visible is not None:
                    self.log_queue.put(visible)
        finally:
            self.log_queue.put(('__EXIT__', process.poll()))

    def _read_control(self, process):
        try:
            for line in process.stderr:
                event = playback_control.parse_event(line)
                if event:
                    self.log_queue.put(('__CONTROL__', event))
                else:
                    app_log.write_line(
                        'live_tts_control',
                        privacy.redact_gateway_text(
                            line.rstrip(),
                            self.gateway_url,
                            product_mode=self.product_mode))
        except Exception:
            pass

    def _poll_log(self):
        try:
            while True:
                item = self.log_queue.get_nowait()
                if (isinstance(item, tuple)
                        and item[0] == '__CONTROL__'):
                    self._handle_control_event(item[1])
                    continue
                if isinstance(item, tuple) and item[0] == '__EXIT__':
                    self._append_log('[UI] 配音进程已退出，代码=%s' % item[1])
                    self.process = None
                    self.access_token = ''
                    self._access_token_expires_at = 0.0
                    self._mod_credit_failure_streak = 0
                    self._mod_credit_next_refresh_at = 0.0
                    self._mod_credit_needs_reauth = False
                    self._refresh_maintenance_status()
                    self.start_button.configure(state='normal')
                    self.stop_button.configure(state='disabled')
                    self._reset_current_line_actions()
                    self.status_var.set('配音已停止')
                    if self.restart_voice_after_exit:
                        self.restart_voice_after_exit = False
                        self.status_var.set('正在重启配音以加载个人音色...')
                        self.root.after(250, self._start_voice)
                elif (isinstance(item, tuple)
                      and item[0] == '__TUNNEL_EXIT__'):
                    self._append_log('[UI] SSH 隧道已退出，代码=%s' % item[1])
                else:
                    self._append_log(item)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_log)

    def _stop_voice(self, wait=False):
        if self.process is not None and self.process.poll() is None:
            app_log.event('ui', 'voice_process_stop', pid=self.process.pid)
            self._reset_current_line_actions('当前台词：正在停止配音进程')
            try:
                self.process.terminate()
            except Exception:
                pass
            self.status_var.set('正在停止...')
            if wait:
                try:
                    self.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    try:
                        self.process.kill()
                        self.process.wait(timeout=3)
                    except Exception:
                        pass

    def _start_game(self):
        game = self.game_var.get().strip()
        exe = Path(game) / 'Mortal.exe'
        if not exe.is_file():
            messagebox.showerror('游戏目录无效', '找不到：%s' % exe)
            return
        issue = game_path.path_error(game)
        if issue:
            messagebox.showerror('游戏路径不支持', issue)
            return
        if plugin_install.is_game_running():
            messagebox.showinfo(
                '游戏正在运行',
                '当前已经有 Mortal.exe 在运行，请直接切换到游戏窗口。\n\n'
                '如果看不到窗口，请先从任务管理器确认是否需要结束旧进程。')
            return
        if not self._ensure_plugin_installed():
            return
        try:
            launch_game_via_steam()
            self._append_log(
                '[UI] 已请求 Steam 启动游戏：AppID %s'
                % STEAM_GAME_APP_ID)
        except Exception as exc:
            messagebox.showerror(
                '启动游戏失败',
                '无法通过 Steam 启动游戏。\n\n'
                '请确认 Steam 已安装并保持运行。\n%s' % exc)

    def _ensure_plugin_installed(self):
        game = self.game_var.get().strip()
        try:
            if not self._ensure_runtime_ready():
                return False
            runtime_state = bepinex_install.inspect_runtime(ROOT, game)
            install = plugin_install.install_plugin(
                ROOT, game, runtime_paths.user_data_dir(),
                runtime_kind=runtime_state.get('runtime_kind') or '')
            if install['copied']:
                self._append_log(
                    '[插件] 已安装/更新录制插件：%s'
                    % install['plugin_path'])
            elif install['path_updated']:
                self._append_log(
                    '[插件] 已更新录制插件数据路径：%s'
                    % install['plugin_path'])
            runtime_status = plugin_install.loaded_plugin_status(
                runtime_paths.user_data_dir())
            if (runtime_status['game_pids']
                    and not runtime_status['valid']):
                self._append_log(
                    '[插件] 当前游戏进程未加载插件：游戏PID=%s，'
                    '插件PID=%s，原因=%s'
                    % (runtime_status['game_pids'],
                       runtime_status['runtime_pid'],
                       runtime_status['reason']))
                messagebox.showwarning(
                    '需要重启游戏',
                    '当前运行的游戏进程没有加载录制插件。\n\n'
                    '请完全退出游戏，再从 UI 点击“启动游戏”。\n'
                    '只重新开始剧情或重新启动配音进程都不够。')
                return False
            return True
        except Exception as exc:
            messagebox.showerror(
                '插件安装失败',
                '请先完全退出游戏，再重试。\n\n%s' % exc)
            return False

    def _game_valid(self):
        game = self.game_var.get().strip()
        return bool(game) and (Path(game) / 'Mortal.exe').is_file()

    def _refresh_status(self):
        if self.process is None or self.process.poll() is not None:
            game = self.game_var.get().strip()
            path_ready = bool(game) and not game_path.path_error(game)
            start_state = (
                'disabled' if self.validating
                else ('normal' if self._game_valid() and path_ready
                      else 'disabled'))
            self.start_button.configure(
                state=start_state)
            self.stop_button.configure(state='disabled')
        self._refresh_user_credit_status()
        self.root.after(1000, self._refresh_status)

    def _close(self):
        if self.updating:
            self.root.destroy()
            return
        self.restart_voice_after_exit = False
        if self.process is not None and self.process.poll() is None:
            if not messagebox.askyesno('退出', '配音仍在运行，是否停止并退出？'):
                return
            self._stop_voice()
        if (self.tunnel_process is not None
                and self.tunnel_process.poll() is None):
            try:
                self.tunnel_process.terminate()
            except Exception:
                pass
        self.root.destroy()


def main():
    global _current_ui_language
    app_log.install_exception_hooks('ui')
    app_log.event('ui', 'app_start')
    _current_ui_language = localization.detect_language(
        runtime_paths.load_config(), os.environ)
    lock = single_instance.acquire('HuoxiaPeiyin.UI')
    if lock is None:
        messagebox.showinfo(
            '活侠传云端配音',
            '程序已经在运行，请切换到现有窗口。')
        return
    try:
        root = tk.Tk()
        VoiceApp(root)
        root.mainloop()
    finally:
        single_instance.release(lock, 'HuoxiaPeiyin.UI')
        app_log.event('ui', 'app_exit')


if __name__ == '__main__':
    main()
