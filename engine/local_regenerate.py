# -*- coding: utf-8 -*-
"""Safe local-only replacement for a regenerated personal voice take."""
import os
from pathlib import Path
import re

import soundfile as sf


def next_take_revision(record=None):
    try:
        return max(0, int((record or {}).get('local_take_revision') or 0)) + 1
    except (TypeError, ValueError):
        return 1


def _archive_name(key):
    value = re.sub(r'[^0-9a-zA-Z_-]+', '_', str(key or 'audio')).strip('_')
    return (value or 'audio')[:48] + '.previous.wav'


def replace_audio_file(audio_dir, archive_dir, filename, samples, sample_rate,
                       key=''):
    """Atomically replace active WAV and keep the previous take as one backup."""
    audio_path = Path(audio_dir)
    audio_path.mkdir(parents=True, exist_ok=True)
    final_path = audio_path / str(filename)
    temp_path = audio_path / (str(filename) + '.regenerate.tmp')
    sf.write(
        str(temp_path), samples, sample_rate,
        format='WAV', subtype='PCM_16')
    if not temp_path.is_file() or temp_path.stat().st_size <= 44:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise RuntimeError('重新生成音频为空')
    if final_path.is_file():
        archive = Path(archive_dir)
        archive.mkdir(parents=True, exist_ok=True)
        backup_path = archive / _archive_name(key)
        temp_backup = archive / (_archive_name(key) + '.tmp')
        try:
            temp_backup.write_bytes(final_path.read_bytes())
            os.replace(str(temp_backup), str(backup_path))
        except OSError:
            try:
                temp_backup.unlink()
            except OSError:
                pass
    os.replace(str(temp_path), str(final_path))
    return str(final_path)
