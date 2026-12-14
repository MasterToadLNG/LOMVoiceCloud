# -*- coding: utf-8 -*-
"""内心独白位置索引。

部分 T_ 台词在场景索引里没有对应 key，只能通过同一文本在普通剧本中的
唯一位置反推内心独白位置。重复到多个位置时不做猜测。
"""


def collect_thought_spots(texts, scene_keys, by_text, normalize):
    result = set()
    thought_texts = set()

    for key, value in (texts or {}).items():
        if str(key).startswith('T_'):
            text = normalize(value)
            if text:
                thought_texts.add(text)

    # T_ key 自身存在于 scene_index 时，直接采用它记录的精确位置。
    for key, spots in (scene_keys or {}).items():
        if not str(key).startswith('T_'):
            continue
        for spot in spots or []:
            result.add((spot.get('s'), int(spot.get('i') or 0)))

    # 某些导出的 T_ 文本没有进入 scene_index；仅在其文本对应唯一位置时
    # 才把该位置标记为内心独白，避免跨剧本重复句被误判。
    for text in thought_texts:
        positions = {
            (spot.get('s'), int(spot.get('i') or 0))
            for spot in (by_text or {}).get(text, [])
        }
        if len(positions) == 1:
            result.update(positions)
    return result
