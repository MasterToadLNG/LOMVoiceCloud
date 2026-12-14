# -*- coding: utf-8 -*-
"""线程/进程安全的音频缓存索引（SQLite WAL）。"""
import datetime
import io
import json
import os
import sqlite3

import runtime_paths

ROOT = str(runtime_paths.static_root())
AUDIO_DIR = str(runtime_paths.audio_dir())
DB_PATH = os.path.join(AUDIO_DIR, 'cache.sqlite3')
LEGACY_MANIFEST = os.path.join(AUDIO_DIR, 'manifest.jsonl')


def _now():
    return datetime.datetime.now().isoformat(timespec='seconds')


class CacheStore:
    def __init__(self, path=DB_PATH, legacy_manifest=LEGACY_MANIFEST):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.legacy_manifest = legacy_manifest
        self._init_db()
        self.import_legacy_if_empty()

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=30000')
        conn.execute('PRAGMA synchronous=NORMAL')
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS cache (
                    key TEXT PRIMARY KEY,
                    file TEXT NOT NULL,
                    speaker TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    style TEXT NOT NULL DEFAULT '',
                    duration REAL NOT NULL DEFAULT 0,
                    role_id TEXT NOT NULL DEFAULT '',
                    art_id TEXT NOT NULL DEFAULT '',
                    voice_id TEXT NOT NULL DEFAULT '',
                    generation_tag TEXT NOT NULL DEFAULT '',
                    performance_mode TEXT NOT NULL DEFAULT '',
                    record_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cache_text
                    ON cache(text, style, speaker);
                CREATE INDEX IF NOT EXISTS idx_cache_role
                    ON cache(role_id);
                CREATE INDEX IF NOT EXISTS idx_cache_voice
                    ON cache(voice_id);
                CREATE TABLE IF NOT EXISTS cache_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                INSERT OR IGNORE INTO cache_meta(key, value)
                    VALUES ('revision', '0');
            """)

    @staticmethod
    def _bump(conn):
        conn.execute(
            "UPDATE cache_meta SET value=CAST(CAST(value AS INTEGER)+1 AS TEXT) "
            "WHERE key='revision'")

    def _row_values(self, key, record, created_at=None, last_used_at=None):
        now = _now()
        return (
            key,
            str(record.get('f') or ''),
            str(record.get('spk') or ''),
            str(record.get('t') or ''),
            str(record.get('s') or ''),
            float(record.get('dur') or 0.0),
            str(record.get('oid') or ''),
            str(record.get('art') or ''),
            str(record.get('ref') or ''),
            str(record.get('generation_tag') or ''),
            str(record.get('performance_mode') or ''),
            json.dumps(record, ensure_ascii=False),
            created_at or now,
            last_used_at or now,
        )

    def import_legacy_if_empty(self):
        if not os.path.exists(self.legacy_manifest):
            return 0
        with self._connect() as conn:
            count = conn.execute('SELECT COUNT(*) FROM cache').fetchone()[0]
            if count:
                return 0
            rows = []
            with io.open(self.legacy_manifest, encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    key = str(rec.get('k') or '')
                    if key:
                        rows.append(self._row_values(key, rec))
            conn.executemany("""
                INSERT OR IGNORE INTO cache (
                    key, file, speaker, text, style, duration, role_id, art_id,
                    voice_id, generation_tag, performance_mode, record_json,
                    created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, rows)
            if rows:
                self._bump(conn)
        return len(rows)

    def get(self, key, touch=True):
        with self._connect() as conn:
            row = conn.execute(
                'SELECT record_json FROM cache WHERE key=?', (key,)).fetchone()
            if not row:
                return None
            if touch:
                conn.execute(
                    'UPDATE cache SET last_used_at=? WHERE key=?',
                    (_now(), key))
            return json.loads(row['record_json'])

    def put(self, key, record):
        values = self._row_values(key, record)
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO cache (
                    key, file, speaker, text, style, duration, role_id, art_id,
                    voice_id, generation_tag, performance_mode, record_json,
                    created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    file=excluded.file,
                    speaker=excluded.speaker,
                    text=excluded.text,
                    style=excluded.style,
                    duration=excluded.duration,
                    role_id=excluded.role_id,
                    art_id=excluded.art_id,
                    voice_id=excluded.voice_id,
                    generation_tag=excluded.generation_tag,
                    performance_mode=excluded.performance_mode,
                    record_json=excluded.record_json,
                    last_used_at=excluded.last_used_at,
                    created_at=cache.created_at
            """, values)
            self._bump(conn)

    def delete(self, key):
        with self._connect() as conn:
            conn.execute('DELETE FROM cache WHERE key=?', (key,))
            self._bump(conn)

    def delete_keys(self, keys):
        keys = [str(k) for k in keys or [] if k]
        if not keys:
            return 0
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany('DELETE FROM cache WHERE key=?',
                             [(k,) for k in keys])
            changed = conn.total_changes - before
            if changed:
                self._bump(conn)
            return changed

    def all_records(self):
        with self._connect() as conn:
            rows = conn.execute(
                'SELECT record_json FROM cache ORDER BY created_at, key'
            ).fetchall()
        return [json.loads(row['record_json']) for row in rows]

    def count(self):
        with self._connect() as conn:
            return int(conn.execute('SELECT COUNT(*) FROM cache').fetchone()[0])

    def revision(self):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM cache_meta WHERE key='revision'").fetchone()
            return int(row['value']) if row else 0

    def export_manifest(self, path=None):
        path = path or self.legacy_manifest
        tmp = path + '.tmp'
        with io.open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            for rec in self.all_records():
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        os.replace(tmp, path)
        return path
