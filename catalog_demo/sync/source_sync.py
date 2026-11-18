"""
Source-of-record sync (e.g. SAP S/4HANA material master → Atlas `products`).
Pure planning logic: maps delta records with the profile's fieldMap, merges onto the existing
document, validates, and decides which products need re-embedding. The caller applies the plan
(bulk_write in Atlas; printed in dry-run). Nothing here talks to SAP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Awaitable, Callable

from ..jsutil import json_default, set_path
from ..schema import SCHEMA_VERSION, validate_product
from ..text import embedding_text, sha1


def map_source_record(profile: dict, rec: dict) -> dict:
    sor = profile.get('sourceOfRecord')
    if not sor:
        raise ValueError(f"Profile {profile['id']} has no sourceOfRecord")
    ext = sor['externalId']
    out: dict = {}
    for src, target in sor['fieldMap'].items():
        if rec.get(src) is None or rec.get(src) == '':
            continue
        path, _, typ = target.partition(':')
        v = rec[src]
        if typ == 'number':
            v = float(v)
            v = int(v) if v.is_integer() else v
        elif typ == 'list':
            v = [s.strip() for s in str(v).split('|') if s.strip()]
        else:
            v = str(v).strip()
        set_path(out, path, v)
    if out.get(ext['field']):
        out[ext['field']] = out[ext['field']].rjust(ext['padTo'], '0')
    if out.get('sku'):
        out['sku'] = out['sku'].upper()
    return {'patch': out, 'key': out.get(ext['field']), 'deleted': str(rec.get(sor['deletionFlagField']) or '').upper() == 'X'}


def _deep_merge(base: dict | None, patch: dict) -> dict:
    out = dict(base or {})
    for k, v in patch.items():
        out[k] = _deep_merge((base or {}).get(k) or {}, v) if isinstance(v, dict) else v
    return out


def _same(a, b) -> bool:
    return json.dumps(a, default=json_default) == json.dumps(b, default=json_default)


async def plan_source_sync(profile: dict, records: list[dict], get_existing: Callable[[str], Awaitable[dict | None]],
                           now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    sor = profile['sourceOfRecord']
    ext = sor['externalId']
    plan: dict = {'upserts': [], 'deactivations': [], 'rejected': [], 'unchanged': [], 'reembed': []}
    for rec in records:
        m = map_source_record(profile, rec)
        patch, key, deleted = m['patch'], m['key'], m['deleted']
        if not key:
            src = next((k for k, v in sor['fieldMap'].items() if v == ext['field']), ext['field'])
            plan['rejected'].append({'record': rec, 'problems': [f'missing {src}']})
            continue
        existing = await get_existing(key)
        if deleted:
            if existing:
                plan['deactivations'].append({'_id': existing['_id'], ext['field']: key,
                                              'set': {'status': 'discontinued', 'updatedAt': now, f"sources.{sor['key']}.syncedAt": now}})
            else:
                plan['rejected'].append({'record': rec, 'problems': ['deletion flag for a material that is not in the catalog']})
            continue
        base = existing or {
            'schemaVersion': SCHEMA_VERSION, 'retailerId': profile['id'], 'status': 'active', 'attributes': {}, 'handlingFlags': [],
            'productId': f"{profile['catalog']['productIdPrefix']}-9{key[-6:]}",
        }
        doc = _deep_merge(base, patch)
        doc['_id'] = (existing or {}).get('_id') or doc.get('sku')
        # Shopper-facing title drives browse sort; source systems usually send only a description.
        if not doc.get('title') and doc.get('name'):
            doc['title'] = doc['name']
        prev_sources = (existing or {}).get('sources') or {}
        doc['sources'] = {**prev_sources, sor['key']: {**(prev_sources.get(sor['key']) or {}), 'system': sor['label'], 'materialNumber': key,
                                                       'materialType': rec.get('MTART') or sor.get('materialType'), 'plant': sor.get('plant'),
                                                       'salesOrg': sor.get('salesOrg'), 'syncedAt': now}}
        doc['updatedAt'] = now
        doc['embeddingText'] = embedding_text(profile, doc)
        for_validation = {k: v for k, v in doc.items() if k not in ('embedding', 'embeddingMeta')}
        problems = validate_product(profile, for_validation)
        if problems:
            plan['rejected'].append({'record': rec, 'sku': doc.get('sku'), 'problems': problems})
            continue
        h = sha1(doc['embeddingText'])
        content_changed = not existing or (existing.get('embeddingMeta') or {}).get('sourceHash') != h
        fields_changed = not existing or any(not _same(existing.get(k), doc.get(k)) for k in patch)
        if not fields_changed:
            plan['unchanged'].append(doc['sku'])
            continue
        plan['upserts'].append({'doc': doc, 'op': 'update' if existing else 'insert', 'reembed': content_changed})
        if content_changed:
            plan['reembed'].append(doc['sku'])
    return plan
