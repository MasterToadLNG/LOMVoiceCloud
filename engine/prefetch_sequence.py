# -*- coding: utf-8 -*-
"""Pure helpers for merging, localizing and switching prefetch plans."""
import text_normalizer


def branch_budget_allows(used, estimate, budget):
    """Return whether another estimated branch-head generation fits."""
    budget = max(0.0, float(budget or 0.0))
    if budget <= 0:
        return True
    return float(used or 0.0) + max(0.0, float(estimate or 0.0)) <= (
        budget + 1e-9)


def server_prefetch_candidates(remote_plan):
    """Return authoritative server candidates, or ``None`` when unavailable."""
    if not isinstance(remote_plan, dict) or not remote_plan.get('available'):
        return None
    candidates = remote_plan.get('candidates')
    if not isinstance(candidates, list):
        return None
    result = {}
    for row in candidates:
        if not isinstance(row, dict) or row.get('index') is None:
            continue
        try:
            index = int(row.get('index'))
        except (TypeError, ValueError):
            continue
        result[index] = row
    return result


def merge_prefetch_sequence_rows(seqs, remote_by_index):
    """Merge authoritative server candidates into the local sparse row view."""
    rows = list(seqs or ())
    known_indices = {int(row[0]) for row in rows}
    for candidate_index, candidate in (remote_by_index or {}).items():
        index = int(candidate_index)
        if index in known_indices:
            continue
        rows.append((
            index,
            str(candidate.get('speaker') or ''),
            str(candidate.get('text') or ''),
        ))
        known_indices.add(index)
    rows.sort(key=lambda row: int(row[0]))
    return rows


def localize_prefetch_plan(remote_plan, script_variant):
    """Fill variant text when talking to a server predating prefetch v7."""
    if (not isinstance(remote_plan, dict)
            or text_normalizer.normalize_variant(script_variant)
            != text_normalizer.ZH_HANT
            or text_normalizer.normalize_variant(
                remote_plan.get('script_variant'), '')
            == text_normalizer.ZH_HANT):
        return remote_plan
    for key in ('candidates', 'branch_heads', 'selection_heads'):
        for row in remote_plan.get(key) or ():
            if not isinstance(row, dict):
                continue
            for field in ('text', 'prev_text'):
                if row.get(field):
                    row[field] = text_normalizer.traditionalize(
                        row.get(field) or '')
    remote_plan['script_variant'] = text_normalizer.ZH_HANT
    return remote_plan


def prefetch_transition_action(changed_scene, rewound, branch_jump):
    """Keep compatible tasks for same-script branch jumps."""
    if changed_scene or rewound:
        return 'clear'
    return 'prune'
