# -*- coding: utf-8 -*-
"""Validation helpers for game installation paths."""
from pathlib import Path


def is_ascii_path(path):
    return str(Path(path or '').resolve()).isascii()


def path_error(path):
    if is_ascii_path(path):
        return ''
    return (
        '游戏目录包含中文或其他非英文字符。BepInEx 5 无法可靠加载插件，'
        '请将游戏移动到纯英文路径后重新选择，例如 D:\\LegendOfMortal。'
    )
