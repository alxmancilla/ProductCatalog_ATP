"""
Product-family search documents (computed pattern).

Keyword search and browse show one card per product FAMILY (all SKUs sharing `search.collapseField`,
e.g. productId). Grouping SKUs at query time only works over a bounded window of hits, so families
ranked below that window could never be reached by paging. Instead, one document per family is
maintained in `product_families` holding the union of its active variants' searchable values; Atlas
Search pages, counts and facets over families directly, and the card shows the variant that best
matches the active filters.

Family documents are derived data: rebuild them from `products` whenever SKUs change (seed, SAP sync).
"""
from __future__ import annotations

from typing import Iterable

from .jsutil import get_path, set_path
from .profile import all_facet_paths, autocomplete_paths, search_paths

FAMILIES_COLLECTION = 'product_families'


def family_key(profile: dict) -> str | None:
    return (profile.get('search') or {}).get('collapseField')


def _family_paths(profile: dict) -> list[str]:
    """Every path the search index maps (lexical, autocomplete, facets, identifiers)."""
    paths = [*(p['path'] for p in search_paths(profile)), *autocomplete_paths(profile), *all_facet_paths(profile),
             *profile['identifierFields']]
    return [p for p in dict.fromkeys(paths) if p not in ('category', 'status', 'title')]


def _values(doc: dict, path: str) -> list:
    v = get_path(doc, path)
    return [] if v is None else v if isinstance(v, list) else [v]


def build_family_doc(profile: dict, key_value: str, variants: list[dict]) -> dict:
    """One family document from its ACTIVE variants (sorted by SKU; the first is the lead)."""
    variants = sorted(variants, key=lambda d: d['_id'])
    lead = variants[0]
    doc: dict = {
        '_id': key_value,
        'category': lead['category'],
        'title': lead.get('title') or lead.get('name'),
        'status': 'active',
        'leadSku': lead['_id'],
        'variantCount': len(variants),
        'variantManufacturers': sorted({v['manufacturer'] for v in variants if v.get('manufacturer')}),
    }
    for path in _family_paths(profile):
        vals = list(dict.fromkeys(x for v in variants for x in _values(v, path)))
        if vals:
            set_path(doc, path, vals[0] if len(vals) == 1 else vals)
    return doc


def build_family_docs(profile: dict, products: Iterable[dict]) -> list[dict]:
    key = family_key(profile)
    if not key:
        return []
    groups: dict[str, list[dict]] = {}
    for d in products:
        if d.get('status') == 'active' and d.get(key):
            groups.setdefault(d[key], []).append(d)
    return [build_family_doc(profile, k, v) for k, v in sorted(groups.items())]


async def refresh_families(profile: dict, db, keys: Iterable[str]) -> dict:
    """Rebuild the family documents for the given family keys from `products` (writer connection)."""
    key = family_key(profile)
    keys = sorted(set(k for k in keys if k))
    if not key or not keys:
        return {'upserted': 0, 'deleted': 0}
    from pymongo import DeleteOne, ReplaceOne
    variants: dict[str, list[dict]] = {k: [] for k in keys}
    async for d in db.products.find({key: {'$in': keys}, 'status': 'active'}, projection={'embedding': 0}):
        variants[d[key]].append(d)
    ops = [ReplaceOne({'_id': k}, build_family_doc(profile, k, v), upsert=True) if v else DeleteOne({'_id': k})
           for k, v in variants.items()]
    r = await db[FAMILIES_COLLECTION].bulk_write(ops, ordered=False)
    return {'upserted': r.upserted_count + r.modified_count, 'deleted': r.deleted_count}
