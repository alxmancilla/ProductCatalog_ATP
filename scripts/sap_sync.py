"""Apply a source-of-record delta (e.g. SAP S/4HANA material master extract) to the catalog.

Usage: uv run scripts/sap_sync.py [--file profiles/masters-pharma/sap-delta.sample.json] [--dry-run]
Mock mode (DATA_MODE != atlas) always runs as a dry run against the generated catalog.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

from _common import arg, flag, writer_uri

from catalog_demo.atp import collection_name as atp_collection, fulfillment, stock_for_synced
from catalog_demo.families import family_key, refresh_families
from catalog_demo.catalog import embed_products
from catalog_demo.embed import create_embedder
from catalog_demo.engines.atlas import db_name_for
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import EMBEDDING_MODE
from catalog_demo.profile import load_profile
from catalog_demo.sync.source_sync import plan_source_sync
from catalog_demo.vectors import to_stored_vectors


async def main():
    profile = load_profile(arg('profile', os.environ.get('PROFILE')))
    sor = profile.get('sourceOfRecord')
    if not sor:
        sys.exit(f"Profile {profile['id']} defines no sourceOfRecord: the SAP sync belongs to the Masters profile. "
                 "Run it with PROFILE=masters-pharma (and MONGODB_DB unset or pointing to the Masters database).")
    file = arg('file', str(Path(profile['_dir']) / 'sap-delta.sample.json'))
    records = json.loads(Path(file).read_text(encoding='utf-8'))['records']
    atlas = (os.environ.get('DATA_MODE') or 'mock') == 'atlas'
    dry_run = flag('dry-run') or not atlas
    field = sor['externalId']['field']
    embedder = create_embedder(profile)

    client = coll = None
    if atlas:
        from pymongo import AsyncMongoClient
        client = AsyncMongoClient(writer_uri(), appname='catalog-source-sync', tz_aware=True)
        coll = client[db_name_for(profile, os.environ)].products

        async def get_existing(i):
            return await coll.find_one({field: i})
    else:
        products = generate_catalog(profile)['products']
        await embed_products(profile, embedder, products)
        by_id = {p[field]: p for p in products}

        async def get_existing(i):
            return by_id.get(i)

    try:
        print(f"{sor['label']} → Atlas products | {len(records)} delta records from {file}")
        plan = await plan_source_sync(profile, records, get_existing)
        for u in plan['upserts']:
            print(f"  {u['op'].upper():<10} {u['doc']['sku']}  {u['doc'][field]}  re-embed={str(u['reembed']).lower()}  \"{u['doc']['name']}\"")
        for d in plan['deactivations']:
            print(f"  DISCONTINUE {d['_id']}  {d[field]}  (SAP deletion flag)")
        for r in plan['rejected']:
            print(f"  REJECTED   {r.get('sku') or r['record'].get('MATNR')}: {'; '.join(r['problems'])}")
        for s in plan['unchanged']:
            print(f'  UNCHANGED  {s}')

        if dry_run:
            print(f"\nDry run{'' if atlas else ' (mock mode)'} — no writes. Set DATA_MODE=atlas and omit --dry-run to apply.")
            return
        from pymongo import ReplaceOne, UpdateOne
        to_embed = [u['doc'] for u in plan['upserts'] if u['reembed']]
        if EMBEDDING_MODE != 'atlas':  # with Automated Embedding, Atlas re-embeds changed embeddingText itself
            await embed_products(profile, embedder, to_embed)
            to_stored_vectors(to_embed)
        # Stock (ATP profiles): a replaced product keeps its availability summary; a new SKU gets starting inventory.
        new_inventory = []
        if fulfillment(profile) and plan['upserts']:
            docs = [u['doc'] for u in plan['upserts']]
            existing = await coll.database[atp_collection(profile)].find({'sku': {'$in': [d['sku'] for d in docs]}}).to_list()
            new_inventory = stock_for_synced(profile, docs, existing)
        ops = [*(ReplaceOne({'_id': u['doc']['_id']}, u['doc'], upsert=True) for u in plan['upserts']),
               *(UpdateOne({'_id': d['_id']}, {'$set': d['set']}) for d in plan['deactivations'])]
        if ops:
            r = await coll.bulk_write(ops, ordered=False)
            if new_inventory:
                await coll.database[atp_collection(profile)].bulk_write(
                    [UpdateOne({'_id': d['_id']}, {'$setOnInsert': d}, upsert=True) for d in new_inventory], ordered=False)
                print(f"Inventory: {len(new_inventory)} location × SKU documents created for new SKUs (existing stock untouched).")
            print(f'\nApplied: {r.upserted_count} inserted, {r.modified_count} modified, {len(to_embed)} re-embedded. '
                  'Atlas Search & Vector indexes update automatically from the collection.')
            # Keep the derived family search documents in step with the SKUs that changed.
            key = family_key(profile)
            if key:
                changed = [u['doc']['_id'] for u in plan['upserts']] + [d['_id'] for d in plan['deactivations']]
                keys = [d[key] async for d in coll.find({'_id': {'$in': changed}}, projection={key: 1}) if d.get(key)]
                f = await refresh_families(profile, coll.database, keys)
                print(f"Refreshed {f['upserted']} product families ({f['deleted']} removed).")
    finally:
        if client:
            await client.close()


asyncio.run(main())
