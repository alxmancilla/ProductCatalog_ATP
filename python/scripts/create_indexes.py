"""Blue/green deployment of the Atlas Search + Vector Search indexes.

  uv run scripts/create_indexes.py               # create/verify versioned indexes, cut over when READY, keep N-1
  uv run scripts/create_indexes.py --prune       # also drop every non-active version (after the app has switched)
  uv run scripts/create_indexes.py --rollback    # point the app back to the previous versions (no rebuild)
  uv run scripts/create_indexes.py --status      # show versions, status and the active pointer

Index names are content-addressed (`<base>_<sha1(definition)[0:8]>`) and identical to the Node.js version's,
so both implementations share the same deployed indexes and `catalog_meta.activeIndexes` pointer.
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

from _common import flag, writer_uri

from catalog_demo.embed import create_embedder
from catalog_demo.engines.atlas import db_name_for
from catalog_demo.pipelines import (SEARCH_INDEX_BASE, VECTOR_INDEX_BASE, search_index_definition, vector_index_definition,
                                    versioned_index_name)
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
    coll, meta = db.products, db.catalog_meta
    defs = {
        'search': {'base': SEARCH_INDEX_BASE, 'type': 'search', 'definition': search_index_definition(profile)},
        'vector': {'base': VECTOR_INDEX_BASE, 'type': 'vectorSearch', 'definition': vector_index_definition(profile, embedder.dims)},
    }
    for d in defs.values():
        d['name'] = versioned_index_name(d['base'], d['definition'])

    async def lst():
        return await (await coll.list_search_indexes()).to_list()

    def versions_of(all_, base):
        return [i for i in all_ if i['name'] == base or i['name'].startswith(f'{base}_')]

    async def print_status():
        all_ = await lst()
        active = await meta.find_one({'_id': 'activeIndexes'}) or {}
        prev = active.get('previous')
        prev_txt = f" · previous: {prev['search']}, {prev['vector']}" if prev else ''
        print(f"Active pointer: search={active.get('search', '(none — app uses base names)')} vector={active.get('vector', '(none)')}{prev_txt}")
        for i in all_:
            mark = '  ← active' if i['name'] in (active.get('search'), active.get('vector')) else ''
            print(f"  {i['name']:<28} {i.get('type', ''):<12} {i.get('status', ''):<9} queryable={i.get('queryable')}{mark}")

    try:
        if flag('status'):
            return await print_status()

        if flag('rollback'):
            active = await meta.find_one({'_id': 'activeIndexes'})
            if not (active or {}).get('previous'):
                raise RuntimeError('No previous index versions recorded; nothing to roll back to.')
            all_ = await lst()
            for n in (active['previous']['search'], active['previous']['vector']):
                if not any(i['name'] == n and i.get('queryable') for i in all_):
                    raise RuntimeError(f'Previous index {n} is not present/queryable (was it pruned?).')
            await meta.replace_one({'_id': 'activeIndexes'}, {
                '_id': 'activeIndexes', 'search': active['previous']['search'], 'vector': active['previous']['vector'],
                'activatedAt': datetime.now(timezone.utc), 'previous': {'search': active['search'], 'vector': active['vector']},
                'reason': 'rollback'}, upsert=True)
            print(f"Rolled back to {active['previous']['search']} / {active['previous']['vector']}. "
                  'App instances switch within the pointer refresh interval.')
            return await print_status()

        # 1) Build any missing versions next to the live ones.
        all_ = await lst()
        for d in defs.values():
            if any(i['name'] == d['name'] for i in all_):
                print(f"✔ {d['type']} {d['name']} already exists (definition unchanged)")
            else:
                await coll.create_search_index(SearchIndexModel(definition=d['definition'], name=d['name'], type=d['type']))
                print(f"+ creating {d['type']} {d['name']} (live index keeps serving meanwhile)")

        # 2) Wait until both new versions are READY and queryable.
        print('Waiting for new versions to be READY', end='', flush=True)
        for i in range(10_000):
            all_ = await lst()
            by_name = {x['name']: x for x in all_}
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
        target = {'search': defs['search']['name'], 'vector': defs['vector']['name']}
        if current and current.get('search') == target['search'] and current.get('vector') == target['vector']:
            print('Pointer already targets these versions — no cutover needed.')
        else:
            if current:
                previous = {'search': current['search'], 'vector': current['vector']}
            elif any(i['name'] == SEARCH_INDEX_BASE for i in all_):
                previous = {'search': SEARCH_INDEX_BASE, 'vector': VECTOR_INDEX_BASE}
            else:
                previous = None
            await meta.replace_one({'_id': 'activeIndexes'}, {'_id': 'activeIndexes', **target, 'activatedAt': datetime.now(timezone.utc),
                                                              'previous': previous, 'embeddingModel': embedder.id, 'dims': embedder.dims}, upsert=True)
            kept = f" (previous kept for rollback: {previous['search']} / {previous['vector']})" if previous else ''
            print(f"Cutover: pointer → {target['search']} / {target['vector']}{kept}")

        # 4) Retention: keep active + previous (N-1) unless --prune; never drop the active versions.
        active = await meta.find_one({'_id': 'activeIndexes'})
        prev = active.get('previous') or {}
        keep = {active['search'], active['vector'], *([] if flag('prune') else [prev.get('search'), prev.get('vector')])}
        for base in (SEARCH_INDEX_BASE, VECTOR_INDEX_BASE):
            for i in versions_of(all_, base):
                if i['name'] not in keep:
                    await coll.drop_search_index(i['name'])
                    print(f"- dropped old version {i['name']}")
        await print_status()
    finally:
        await client.close()


asyncio.run(main())
