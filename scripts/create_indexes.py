"""Blue/green deployment of the Atlas Search + Vector Search indexes.

  uv run scripts/create_indexes.py               # create/verify versioned indexes, cut over when READY, keep N-1
  uv run scripts/create_indexes.py --prune       # also drop every non-active version (after the app has switched)
  uv run scripts/create_indexes.py --rollback    # point the app back to the previous versions (no rebuild)
  uv run scripts/create_indexes.py --status      # show versions, status and the active pointer

Managed indexes (pointer key → collection):
  search        products          Atlas Search (identifier/hybrid/autocomplete/RAG lexical retrieval)
  vector        products          Vector Search
  familySearch  product_families  Atlas Search for keyword search & browse (one document per family)

Index names are content-addressed (`<base>_<sha1(definition)[0:8]>`): an unchanged definition keeps its name.
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

from _common import flag, writer_uri

from catalog_demo.embed import create_embedder
from catalog_demo.engines.atlas import db_name_for
from catalog_demo.families import FAMILIES_COLLECTION, family_key
from catalog_demo.pipelines import (EMBEDDING_MODE, FAMILY_SEARCH_INDEX_BASE, SEARCH_INDEX_BASE, VECTOR_INDEX_BASE,
                                    search_index_definition, vector_index_definition, versioned_index_name)
from catalog_demo.profile import load_profile


async def main():
    uri = writer_uri()
    profile = load_profile()
    if not uri:
        sys.exit('MONGODB_URI_WRITER (or MONGODB_URI) is not set.')
    embedder = create_embedder(profile)
    from pymongo import AsyncMongoClient
    from pymongo.operations import SearchIndexModel
    client = AsyncMongoClient(uri, appname='catalog-discovery-indexes')
    db = client[db_name_for(profile, os.environ)]
    meta = db.catalog_meta
    defs = {
        'search': {'base': SEARCH_INDEX_BASE, 'type': 'search', 'coll': 'products', 'definition': search_index_definition(profile)},
        'vector': {'base': VECTOR_INDEX_BASE, 'type': 'vectorSearch', 'coll': 'products',
                   'definition': vector_index_definition(profile, embedder.dims)},
    }
    if family_key(profile):
        defs['familySearch'] = {'base': FAMILY_SEARCH_INDEX_BASE, 'type': 'search', 'coll': FAMILIES_COLLECTION,
                                'definition': search_index_definition(profile)}
    for d in defs.values():
        d['name'] = versioned_index_name(d['base'], d['definition'])
    roles = list(defs)

    async def lst(coll_name):
        return await (await db[coll_name].list_search_indexes()).to_list()

    async def all_indexes():
        out = {}
        for c in {d['coll'] for d in defs.values()}:
            out[c] = await lst(c)
        return out

    def versions_of(indexes, base):
        return [i for i in indexes if i['name'] == base or i['name'].startswith(f'{base}_')]

    async def print_status():
        by_coll = await all_indexes()
        active = await meta.find_one({'_id': 'activeIndexes'}) or {}
        prev = active.get('previous') or {}
        print('Active pointer: ' + ' '.join(f"{r}={active.get(r, '(none)')}" for r in roles)
              + (f" · previous: {', '.join(str(prev.get(r)) for r in roles)}" if prev else ''))
        for c, indexes in by_coll.items():
            for i in indexes:
                mark = '  ← active' if i['name'] in [active.get(r) for r in roles] else ''
                print(f"  {c:<17} {i['name']:<36} {i.get('type', ''):<12} {i.get('status', ''):<9} queryable={i.get('queryable')}{mark}")

    try:
        if flag('status'):
            return await print_status()

        if flag('rollback'):
            active = await meta.find_one({'_id': 'activeIndexes'})
            prev = (active or {}).get('previous')
            if not prev:
                raise RuntimeError('No previous index versions recorded; nothing to roll back to.')
            by_coll = await all_indexes()
            for r in roles:
                n = prev.get(r)
                if n and not any(i['name'] == n and i.get('queryable') for i in by_coll[defs[r]['coll']]):
                    raise RuntimeError(f'Previous index {n} is not present/queryable (was it pruned?).')
            target = {r: prev.get(r) or active.get(r) for r in roles}
            await meta.replace_one({'_id': 'activeIndexes'}, {
                '_id': 'activeIndexes', **target, 'activatedAt': datetime.now(timezone.utc),
                'previous': {r: active.get(r) for r in roles}, 'reason': 'rollback',
                'vectorMode': active.get('previousVectorMode') or 'app', 'vectorModel': active.get('previousVectorModel'),
                'previousVectorMode': active.get('vectorMode') or 'app', 'previousVectorModel': active.get('vectorModel'),
                'embeddingModel': active.get('embeddingModel'), 'dims': active.get('dims')}, upsert=True)
            print(f"Rolled back to {', '.join(f'{r}={n}' for r, n in target.items())}. App instances switch within the pointer refresh interval.")
            return await print_status()

        # 1) Build any missing versions next to the live ones.
        by_coll = await all_indexes()
        for d in defs.values():
            if any(i['name'] == d['name'] for i in by_coll[d['coll']]):
                print(f"✔ {d['type']} {d['name']} on {d['coll']} already exists (definition unchanged)")
            else:
                await db[d['coll']].create_search_index(SearchIndexModel(definition=d['definition'], name=d['name'], type=d['type']))
                print(f"+ creating {d['type']} {d['name']} on {d['coll']} (live index keeps serving meanwhile)")

        # 2) Wait until every target version is READY and queryable.
        print('Waiting for new versions to be READY', end='', flush=True)
        for i in range(10_000):
            by_coll = await all_indexes()
            by_name = {x['name']: x for xs in by_coll.values() for x in xs}
            if all(by_name.get(d['name'], {}).get('queryable') and by_name[d['name']].get('status') == 'READY' for d in defs.values()):
                break
            failed = next((d for d in defs.values() if by_name.get(d['name'], {}).get('status') == 'FAILED'), None)
            if failed:
                raise RuntimeError(f"Index {failed['name']} FAILED to build — pointer NOT switched; live indexes unchanged.")
            if i > 180:
                raise RuntimeError('Timed out waiting for indexes — pointer NOT switched.')
            print('.', end='', flush=True)
            await asyncio.sleep(5)
        print(' ready.')

        # 3) Atomically switch the pointer (single-document write).
        current = await meta.find_one({'_id': 'activeIndexes'})
        target = {r: defs[r]['name'] for r in roles}
        if current and all(current.get(r) == target[r] for r in roles):
            print('Pointer already targets these versions — no cutover needed.')
        else:
            previous = {r: current.get(r) for r in roles} if current else None
            vector_field = defs['vector']['definition']['fields'][0]
            await meta.replace_one({'_id': 'activeIndexes'}, {
                '_id': 'activeIndexes', **target, 'activatedAt': datetime.now(timezone.utc), 'previous': previous,
                # vectorMode tells running apps how to query the active vector index (queryVector vs query text).
                'vectorMode': EMBEDDING_MODE, 'vectorModel': vector_field.get('model') or embedder.model,
                'previousVectorMode': (current or {}).get('vectorMode') or 'app', 'previousVectorModel': (current or {}).get('vectorModel'),
                'embeddingModel': embedder.id, 'dims': embedder.dims}, upsert=True)
            print(f"Cutover: pointer → {', '.join(f'{r}={n}' for r, n in target.items())}"
                  + (' (previous versions kept for rollback)' if previous else ''))

        # 4) Retention: keep active + previous (N-1) unless --prune; never drop the active versions.
        active = await meta.find_one({'_id': 'activeIndexes'})
        prev = active.get('previous') or {}
        keep = {*(active.get(r) for r in roles), *([] if flag('prune') else [prev.get(r) for r in roles])}
        for d in defs.values():
            for i in versions_of(by_coll[d['coll']], d['base']):
                if i['name'] not in keep:
                    await db[d['coll']].drop_search_index(i['name'])
                    print(f"- dropped old version {i['name']} on {d['coll']}")
        await print_status()
    finally:
        await client.close()


asyncio.run(main())
