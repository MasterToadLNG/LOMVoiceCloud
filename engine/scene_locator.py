# -*- coding: utf-8 -*-
"""剧本位置定位与置信度。

台词文本可能跨剧本重复。定位层只返回候选和置信度，是否允许场景身份
覆盖当前事件由 IdentityResolver 决定。
"""
from dataclasses import dataclass
import difflib
import re

import text_normalizer

EQUIVALENT_LOOKAHEAD_ROWS = 8
MIN_EQUIVALENT_LOOKAHEAD_ROWS = 4
PREFIX_TEXT_MIN_RATIO = 0.90


def script_family(name):
    return re.sub(r'_\d+$', '', name or '')


@dataclass(frozen=True)
class SceneLocation:
    script: str
    index: int
    key: str = ''
    speaker: str = ''
    text: str = ''
    confidence: float = 0.0
    source: str = ''
    ambiguous: bool = False
    safe_lookahead: int = 0


class SceneLocator:
    def __init__(self, by_script=None, by_text=None, by_pfx=None):
        self.by_script = by_script or {}
        self.by_text = {}
        for raw_text, spots in (by_text or {}).items():
            key = self._lookup_key(raw_text)
            if key:
                self.by_text.setdefault(key, []).extend(
                    list(spots or ()))
        self.by_pfx = {}
        for raw_prefix, spots in (by_pfx or {}).items():
            key = self._lookup_key(raw_prefix)
            if key:
                self.by_pfx.setdefault(key, []).extend(
                    list(spots or ()))
        self._plain_rows_cache = {}
        self._plain_texts_cache = {}
        self._plain_position_cache = {}

    @staticmethod
    def _lookup_key(text):
        return str(text or '').replace('妳', '你')

    @staticmethod
    def _canonical_text(text):
        text = re.sub(r'\{[^{}]*\}', '', str(text or ''))
        text = re.sub(r'\s+', ' ', text).strip()
        return text_normalizer.simplify(text).replace('妳', '你')

    def _script_rows(self, script, role_resolver=None):
        rows = []
        source_rows = sorted(
            self.by_script.get(script) or [],
            key=lambda row: int(row[0]))
        for index, speaker, text in source_rows:
            canonical_text = self._canonical_text(text)
            if not canonical_text:
                continue
            identity = speaker
            if role_resolver:
                try:
                    identity = role_resolver(speaker) or speaker
                except Exception:
                    identity = speaker
            rows.append((int(index), canonical_text, identity))
        return rows

    def _plain_rows(self, script):
        """Return cached text-only rows without repeating normalization."""
        rows = self._plain_rows_cache.get(script)
        if rows is None:
            rows = self._script_rows(script)
            self._plain_rows_cache[script] = rows
            self._plain_texts_cache[script] = tuple(
                row[1] for row in rows)
        return rows

    def _plain_texts(self, script):
        self._plain_rows(script)
        return self._plain_texts_cache.get(script) or ()

    def _plain_positions(self, script):
        """Map source line indexes to positions in the filtered row list."""
        positions = self._plain_position_cache.get(script)
        if positions is None:
            positions = {
                row[0]: position
                for position, row in enumerate(self._plain_rows(script))
            }
            self._plain_position_cache[script] = positions
        return positions

    def _sequence_candidates(self, last_text):
        """Use the exact-text index to limit sequence checks to real candidates."""
        candidates = []
        seen = set()
        for spot in self.by_text.get(last_text) or ():
            script = str(spot.get('s') or '')
            if not script:
                continue
            position = self._plain_positions(script).get(
                int(spot.get('i') or 0))
            if position is None:
                continue
            key = (script, position)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(key)
        return candidates

    def _script_signature(self, script, role_resolver=None):
        """用句号、文本和角色身份描述一个剧本的可定位序列。

        同一段剧情可能同时存在于导出文本和游戏内部脚本中，两个剧本的
        文本完全相同，但说话人分别写成角色 ID 和中文姓名。只比较文本
        会把这种情况误判为歧义；有身份解析器时，应把双方归一为角色 ID。
        """
        rows = []
        for ordinal, (_index, canonical_text, identity) in enumerate(
                self._script_rows(script, role_resolver)):
            # 有的导出脚本前面会多一条仅含字号标记的标题行。空文本行不
            # 参与序列比较，避免同一剧情因为额外一行而错判为歧义。
            rows.append((ordinal, canonical_text, identity))
        return tuple(rows)

    def _equivalent_scripts(self, scripts, role_resolver=None):
        scripts = [script for script in scripts if script]
        if not scripts:
            return False
        # 文本序列不同就不可能是等价剧本，先做便宜的拒绝，避免为几百个
        # 重复短句候选重复解析角色身份。
        first_texts = self._plain_texts(scripts[0])
        if not first_texts or any(
                self._plain_texts(script) != first_texts
                for script in scripts[1:]):
            return False
        signatures = {
            self._script_signature(script, role_resolver)
            for script in scripts
        }
        return len(signatures) == 1 and bool(next(iter(signatures), ()))

    @staticmethod
    def _spot_rank(spot):
        """优先使用带外部文本键的剧本，避免误选 INL_ 内部脚本。

        两种来源的剧情文本和分镜可以完全一致时，选择哪一个都不影响
        预读内容；优先 D_/T_/N_ 键能让日志与游戏导出文本保持一致。
        """
        key = str(spot.get('k') or '')
        if key.startswith(('D_', 'T_', 'N_')):
            rank = 0
        elif key.startswith('INL_'):
            rank = 2
        else:
            rank = 1
        return (rank, key, str(spot.get('s') or ''))

    def _spots(self, text):
        text = self._lookup_key(text)
        exact = self.by_text.get(text) or []
        if exact:
            return exact, True
        candidates = []
        seen = set()
        for length in (8, 6, 4):
            for spot in self.by_pfx.get(text[:length]) or []:
                key = (str(spot.get('s') or ''), int(spot.get('i') or 0))
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(spot)
        target = self._canonical_text(text)
        scored = []
        for spot in candidates:
            candidate = self._canonical_text(self._text_at(
                spot.get('s') or '', int(spot.get('i') or 0)))
            if not candidate or not target:
                continue
            ratio = (
                1.0 if candidate == target
                else difflib.SequenceMatcher(
                    None, target, candidate).ratio()
            )
            if ratio >= PREFIX_TEXT_MIN_RATIO:
                scored.append((ratio, spot))
        if not scored:
            return [], False
        best = max(score for score, _spot in scored)
        return [
            spot for score, spot in scored
            if abs(score - best) < 1e-9
        ], False

    def _text_at(self, script, index, fallback=''):
        for row_index, _speaker, text in self.by_script.get(script) or []:
            if row_index == index:
                return text
        return fallback

    def _location(self, spot, text, confidence, source, ambiguous=False,
                  safe_lookahead=0):
        script = spot.get('s') or ''
        index = int(spot.get('i') or 0)
        return SceneLocation(
            script=script,
            index=index,
            key=str(spot.get('k') or ''),
            speaker=spot.get('spk') or '',
            text=self._text_at(script, index, text),
            confidence=confidence,
            source=source,
            ambiguous=ambiguous,
            safe_lookahead=max(0, int(safe_lookahead or 0)),
        )

    @staticmethod
    def _nearest(spots, current_index):
        return min(spots, key=lambda x: (
            abs(int(x.get('i') or 0) - current_index),
            int(x.get('i') or 0)))

    @staticmethod
    def _nearest_ambiguous(spots, current_index):
        """Only an equal-distance tie is ambiguous in a known scene."""
        locations = {}
        for spot in spots:
            key = (str(spot.get('s') or ''), int(spot.get('i') or 0))
            locations.setdefault(
                key, abs(key[1] - int(current_index or 0)))
        if len(locations) < 2:
            return False
        distances = sorted(locations.values())
        return distances[0] == distances[1]

    def _equivalent_lookahead(self, spots, role_resolver=None):
        """Return a safe candidate when duplicate scripts share the prefetch window."""
        if not spots:
            return None
        tails = []
        remaining = {}
        for spot in spots:
            script = spot.get('s') or ''
            index = int(spot.get('i') or 0)
            rows = self._script_rows(script, role_resolver)
            position = next(
                (i for i, row in enumerate(rows) if row[0] == index), None)
            if position is None:
                return None
            tail = rows[position:position + EQUIVALENT_LOOKAHEAD_ROWS]
            if len(tail) < MIN_EQUIVALENT_LOOKAHEAD_ROWS:
                return None
            tails.append(tail)
            remaining[script] = max(
                remaining.get(script, 0), len(rows) - position)
        common_rows = 0
        for row_index in range(min(len(tail) for tail in tails)):
            values = {
                (tail[row_index][1], tail[row_index][2])
                for tail in tails
            }
            if len(values) != 1:
                break
            common_rows += 1
        if common_rows < MIN_EQUIVALENT_LOOKAHEAD_ROWS:
            return None
        spot = min(
            spots,
            key=lambda spot: (
                -remaining.get(spot.get('s') or '', 0),
                self._spot_rank(spot),
                int(spot.get('i') or 0)))
        return spot, common_rows - 1

    def locate(self, text, current_script='', current_index=-1,
               role_hint='', role_resolver=None):
        text = text or ''
        spots, exact = self._spots(text)
        if not spots:
            return None

        if current_script:
            same = [x for x in spots
                    if x.get('s') == current_script
                    and int(x.get('i') or 0) >= current_index - 3]
            if same:
                if role_hint and role_resolver:
                    hinted = []
                    for spot in same:
                        try:
                            spot_role = role_resolver(spot.get('spk') or '')
                        except Exception:
                            spot_role = None
                        if spot_role == role_hint:
                            hinted.append(spot)
                    if hinted:
                        spot = self._nearest(hinted, max(0, current_index))
                        return self._location(
                            spot, text, 1.0 if exact else 0.68,
                            'current_scene_role_hint',
                            ambiguous=self._nearest_ambiguous(
                                hinted, max(0, current_index)))
                spot = self._nearest(same, max(0, current_index))
                return self._location(
                    spot, text, 1.0 if exact else 0.68,
                    'current_scene')
            in_current = [x for x in spots if x.get('s') == current_script]
            if in_current:
                spot = self._nearest(in_current, max(0, current_index))
                return self._location(
                    spot, text, 0.94 if exact else 0.62,
                    'current_script')

        exact_spots = self.by_text.get(text) or []
        exact_scripts = {x.get('s') for x in exact_spots if x.get('s')}
        if len(exact_scripts) == 1:
            candidates = exact_spots
            if role_hint and role_resolver:
                hinted = []
                for spot in exact_spots:
                    try:
                        spot_role = role_resolver(spot.get('spk') or '')
                    except Exception:
                        spot_role = None
                    if spot_role == role_hint:
                        hinted.append(spot)
                if hinted:
                    candidates = hinted
            spot = self._nearest(candidates, max(0, current_index))
            return self._location(spot, text, 0.90, 'unique_exact')

        # 导出文本和内部脚本可能保存同一段剧情。若剧本序列、句号和归一化
        # 后的角色身份完全一致，位置实际上是唯一的，不能继续判为歧义。
        if (len(exact_scripts) > 1
                and self._equivalent_scripts(exact_scripts, role_resolver)):
            spot = min(exact_spots, key=self._spot_rank)
            return self._location(spot, text, 0.82, 'equivalent_exact')

        # 有的内部短剧本与正式章节剧本是“同一段剧情的前缀”，还会在开头
        # 多一条标题/特效文本。全序列不相同，但当前位置及整个预读窗口
        # 完全一致；此时可安全选择续篇更长的剧本，避免整段剧情失去预读。
        if len(exact_scripts) > 1:
            equivalent = self._equivalent_lookahead(
                exact_spots, role_resolver)
            if equivalent:
                spot, safe_lookahead = equivalent
                return self._location(
                    spot, text, 0.80, 'equivalent_lookahead',
                    safe_lookahead=safe_lookahead)

        if role_hint and role_resolver:
            role_spots = []
            role_scripts = set()
            for spot in spots:
                try:
                    spot_role = role_resolver(spot.get('spk') or '')
                except Exception:
                    spot_role = None
                if spot_role == role_hint:
                    role_spots.append(spot)
                    role_scripts.add(spot.get('s') or '')
            if role_spots and len(role_scripts) == 1:
                spot = self._nearest(role_spots, max(0, current_index))
                return self._location(
                    spot, text, 0.84, 'role_hint',
                    ambiguous=len(role_spots) > 1)

        if current_script:
            family = script_family(current_script)
            siblings = [x for x in spots
                        if script_family(x.get('s')) == family]
            if siblings:
                spot = self._nearest(siblings, max(0, current_index))
                return self._location(spot, text, 0.70, 'script_family')

            candidates = [x for x in self.by_script.get(current_script, [])
                          if current_index < x[0] <= current_index + 6]
            scored = []
            for index, speaker, candidate_text in candidates:
                ratio = difflib.SequenceMatcher(
                    None, text, candidate_text).ratio()
                scored.append((ratio, -index, index, speaker))
            if scored:
                ratio, _neg_index, index, speaker = max(scored)
                if ratio >= 0.55:
                    return SceneLocation(
                        script=current_script,
                        index=index,
                        speaker=speaker,
                        text=self._text_at(current_script, index, text),
                        confidence=round(0.55 + min(0.10, ratio * 0.10), 3),
                        source='sequence_similarity',
                    )

        return SceneLocation(
            script='',
            index=-1,
            text=text,
            confidence=0.0,
            source='ambiguous',
            ambiguous=True,
        )

    def locate_sequence(self, texts, min_context=2):
        """定位以当前句结尾的唯一连续实际台词序列。

        进程刚启动或只在当前句开始监听时，``current_script`` 仍为空。
        对“是！”这类跨剧本重复短句，单句文本无法唯一定位，但最近两三句
        实际台词通常已经形成唯一序列。只在完整后缀唯一匹配时返回位置，
        不按相似度猜测。
        """
        canonical = []
        for text in texts or ():
            value = self._canonical_text(text)
            if value:
                canonical.append(value)
        min_context = max(2, int(min_context or 2))
        if len(canonical) < min_context:
            return None

        # 所有匹配都必须包含最后一句；先借助现有台词索引定位少量候选，
        # 无需为每个后缀长度重新扫描全部剧本。
        candidates = self._sequence_candidates(canonical[-1])
        if not candidates:
            return None
        for length in range(len(canonical), min_context - 1, -1):
            suffix = canonical[-length:]
            matches = []
            for script, end_position in candidates:
                start = end_position - length + 1
                if start < 0:
                    continue
                end = end_position + 1
                if self._plain_texts(script)[start:end] != tuple(suffix):
                    continue
                rows = self._plain_rows(script)
                index, text, speaker = rows[end_position]
                matches.append((script, index, speaker, text))
            if len(matches) == 1:
                script, index, speaker, text = matches[0]
                return SceneLocation(
                    script=script,
                    index=index,
                    speaker=speaker,
                    text=text,
                    confidence=0.99,
                    source='recent_sequence',
                )
            # 最长后缀已经有多个候选时，缩短后缀只会增加歧义，不能猜。
            if matches:
                return None
        return None
