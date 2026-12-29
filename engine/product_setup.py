# -*- coding: utf-8 -*-
"""First-run configuration for the packaged product."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys


ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import runtime_paths


def _mask(value):
    value = str(value or '')
    if len(value) <= 8:
        return '*' * len(value)
    return value[:4] + '*' * max(4, len(value) - 8) + value[-4:]


def _validate_game_dir(path):
    path = Path(path).expanduser().resolve()
    if not path.is_dir():
        raise SystemExit('游戏目录不存在：%s' % path)
    if not (path / 'Mortal.exe').is_file():
        raise SystemExit('目录中找不到 Mortal.exe：%s' % path)
    if not str(path).isascii():
        raise SystemExit(
            'BepInEx 5 无法可靠加载包含中文或其他非英文字符的游戏路径，'
            '请把游戏移动到纯英文路径后重试：%s' % path)
    return path


def _plugin_source():
    candidates = [
        runtime_paths.static_root() / 'plugin' / 'bin' / 'LomVoiceSpy.dll',
        runtime_paths.static_root() / 'app' / 'plugin' / 'bin' / 'LomVoiceSpy.dll',
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _install_plugin(game_dir):
    source = _plugin_source()
    if source is None:
        raise SystemExit('找不到 LomVoiceSpy.dll，请先把插件编译到 plugin\\bin')
    target_dir = game_dir / 'BepInEx' / 'plugins'
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    shutil.copy2(str(source), str(target))
    return target


def _print_status(config):
    print('配置文件：%s' % runtime_paths.config_path())
    print('游戏目录：%s' % (config.get('game_path') or '未配置'))
    print('用户数据：%s' % runtime_paths.user_data_dir())
    if config.get('breeze_api_key'):
        print('API Key ：%s' % _mask(config.get('breeze_api_key')))
    print('配音网关：%s'
          % (config.get('gateway_url')
             or runtime_paths.configured_gateway_url()
             or '直连 Breeze'))
    if config.get('gateway_invite_code'):
        print('网关邀请码：%s' % _mask(config.get('gateway_invite_code')))


def _interactive(config, gateway_url=''):
    game_value = (
        os.environ.get('HUOXIA_GAME_PATH')
        or config.get('game_path')
        or ''
    )
    prompt = '游戏安装目录'
    if game_value:
        prompt += ' [%s]' % game_value
    entered = input('%s：' % prompt).strip()
    game_value = entered or game_value
    game_dir = _validate_game_dir(game_value)

    user_data = runtime_paths.user_root() / 'data'
    values = {
        'product_version': 1,
        'game_path': str(game_dir),
        'user_data_dir': str(user_data),
    }
    if gateway_url:
        invite_value = config.get('gateway_invite_code') or ''
        prompt = '网关邀请码（可选，直接回车使用公开账号）'
        if invite_value:
            prompt += ' [保留现有配置]'
        entered = input('%s：' % prompt).strip()
        invite_value = entered or invite_value
        values.update({
            'gateway_url': gateway_url.rstrip('/'),
            'gateway_invite_code': invite_value,
            'client_id': runtime_paths.ensure_client_id(),
        })
    else:
        key_value = config.get('breeze_api_key') or ''
        prompt = 'Breeze API Key'
        if key_value:
            prompt += ' [保留现有配置]'
        entered = input('%s：' % prompt).strip()
        key_value = entered or key_value
        if not key_value:
            raise SystemExit('API Key 不能为空')
        values['breeze_api_key'] = key_value
    runtime_paths.save_config(values)
    runtime_paths.ensure_runtime_layout()
    target = _install_plugin(game_dir)
    print('配置已保存。')
    print('插件已安装：%s' % target)
    return values


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--game-path', default='')
    ap.add_argument('--api-key', default='')
    ap.add_argument('--gateway-url', default='')
    ap.add_argument('--gateway-invite-code', default='')
    ap.add_argument('--disable-gateway', action='store_true')
    ap.add_argument('--install-plugin', action='store_true')
    ap.add_argument('--show', action='store_true')
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--print-game-path', action='store_true')
    ap.add_argument('--launch-game', action='store_true')
    args = ap.parse_args()

    config = runtime_paths.load_config()
    gateway_url = (
        args.gateway_url
        or os.environ.get('HUOXIA_GATEWAY_URL')
        or runtime_paths.configured_gateway_url()
        or config.get('gateway_url')
        or '').strip()
    if args.print_game_path:
        value = args.game_path or config.get('game_path') or ''
        if value:
            print(value)
        return
    if args.launch_game:
        game = config.get('game_path') or ''
        if not game:
            raise SystemExit('尚未配置游戏目录，请先运行配置产品')
        game_dir = _validate_game_dir(game)
        subprocess.Popen(
            [str(game_dir / 'Mortal.exe')],
            cwd=str(game_dir),
            close_fds=True)
        return
    if args.show:
        _print_status(config)
        return
    if args.check:
        _print_status(config)
        gateway_ready = bool(config.get('gateway_url'))
        if (not config.get('game_path')
                or (not gateway_ready and not config.get('breeze_api_key'))):
            raise SystemExit('配置不完整')
        _validate_game_dir(config['game_path'])
        print('配置检查通过')
        return

    changed = {}
    if args.game_path:
        changed['game_path'] = str(_validate_game_dir(args.game_path))
    if args.api_key:
        changed['breeze_api_key'] = args.api_key.strip()
    if args.gateway_url:
        changed['gateway_url'] = args.gateway_url.strip().rstrip('/')
    if args.gateway_invite_code:
        changed['gateway_invite_code'] = args.gateway_invite_code.strip()
    if args.disable_gateway:
        changed['gateway_url'] = ''
        changed['gateway_invite_code'] = ''
    if gateway_url and not args.disable_gateway:
        changed.setdefault('gateway_url', gateway_url.rstrip('/'))
    if changed:
        changed.setdefault('product_version', 1)
        changed.setdefault(
            'user_data_dir', str(runtime_paths.user_root() / 'data'))
        if gateway_url and not args.disable_gateway:
            changed.setdefault(
                'client_id', 'client-' + secrets.token_hex(12))
        config.update(changed)
        runtime_paths.save_config(config)
        runtime_paths.ensure_runtime_layout()
        if args.install_plugin:
            _install_plugin(Path(config['game_path']))
        _print_status(runtime_paths.load_config())
        return

    if (not config.get('game_path')
            or (not gateway_url and not config.get('breeze_api_key'))):
        _interactive(config, gateway_url)
        _print_status(runtime_paths.load_config())
        return
    _print_status(config)


if __name__ == '__main__':
    main()
