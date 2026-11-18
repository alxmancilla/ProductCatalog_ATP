"""Reciprocal-rank fusion and near-duplicate collapsing in application code."""
from __future__ import annotations

import math

RRF_K = 60  # same formula as $rankFusion
COLLAPSE = 4  # over-fetch factor when collapsing near-duplicates (keep in sync with pipelines.COLLAPSE_OVERFETCH)


def _key(item: dict):
    if item.get('sku') is not None:
        return item['sku']
    return (item.get('doc') or {}).get('sku')


def fuse(lists: list[dict], top_k: int) -> list[dict]:
    score: dict = {}
    for lst in lists:
        weight = lst.get('weight', 1)
        for rank, item in enumerate(lst['items']):
            cur = score.setdefault(_key(item), {'item': item, 'rrf': 0.0, 'via': []})
            cur['rrf'] += weight / (RRF_K + rank + 1)
            cur['via'].append(f"{lst['name']} #{rank + 1}")
    return sorted(score.values(), key=lambda x: -x['rrf'])[:top_k]


def collapse_items(items: list[dict], key: str, limit: float) -> list[dict]:
    """
    Collapse near-duplicates (e.g. the same item from several labelers) keeping the best-ranked one.
    Mirrors the $group stage used in Atlas pipelines. Items are {doc, score, ...} in rank order.
    """
    seen: dict = {}
    for it in items:
        k = it['doc'].get(key)
        if k not in seen:
            seen[k] = {**it, 'doc': {**it['doc'], 'variantCount': 1, 'variantManufacturers': [it['doc'].get('manufacturer')]}}
        else:
            top = seen[k]['doc']
            top['variantCount'] += 1
            if it['doc'].get('manufacturer') not in top['variantManufacturers']:
                top['variantManufacturers'].append(it['doc'].get('manufacturer'))
    out = list(seen.values())
    return out if limit == math.inf else out[:int(limit)]
