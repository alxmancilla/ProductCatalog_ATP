"""Backfill fictional NDCs on an existing catalog (profiles with `catalog.ndc`), without reseeding.

Usage: uv run scripts/backfill_ndc.py [--profile masters-pharma]

Sets `ndc` on products that don't have one (the same value the generator produces: labeler from the manufacturer,
product + package from the SKU number), updates the products validator, creates the partial unique `ndc` index and
rebuilds the product families (they carry identifiers for search). Run create_indexes.py afterwards: the search index
maps identifiers for exact match and autocomplete. Orders, carts and stock are untouched.
"""
import asyncio
import os
import sys

from _common import arg, writer_uri

from catalog_demo.engines.atlas import db_name_for
from catalog_demo.families import FAMILIES_COLLECTION, build_family_docs
from catalog_demo.generate import ndc_for
from catalog_demo.pipelines import product_indexes
from catalog_demo.profile import load_profile
from catalog_demo.schema import build_json_schema


async def main():
    profile = load_profile(arg('profile', os.environ.get('PROFILE')))
    field = (profile['catalog'].get('ndc') or {}).get('field')
    if not field:
        sys.exit(f"Profile {profile['id']} has no catalog.ndc section.")
    from pymongo import AsyncMongoClient, IndexModel, UpdateOne
    client = AsyncMongoClient(writer_uri(), appname='catalog-backfill-ndc')
    db = client[db_name_for(profile, os.environ)]
    try:
        prefix = profile['catalog']['skuPrefix']
        ops = []
        async for p in db.products.find({field: {'$exists': False}}, {'sku': 1, 'manufacturer': 1}):
            n = int(p['sku'].removeprefix(f'{prefix}-')) - 100000
            ops.append(UpdateOne({'_id': p['_id']}, {'$set': {field: ndc_for(profile, n, p.get('manufacturer'))}}))
        if ops:
            await db.products.bulk_write(ops, ordered=False)
        print(f'{field}: set on {len(ops)} products.')
        await db.command({'collMod': 'products', 'validator': build_json_schema(profile), 'validationLevel': 'strict'})
        idx = next(i for i in product_indexes(profile) if i['name'] == field)
        existing = {i['name']: i async for i in await db.products.list_indexes()}
        if field in existing and {k: existing[field].get(k) for k in ('sparse', 'partialFilterExpression')} != {
                'sparse': idx.get('sparse'), 'partialFilterExpression': idx.get('partialFilterExpression')}:
            await db.products.drop_index(field)  # options changed (e.g. partial → sparse): rebuild it
        await db.products.create_indexes([IndexModel(list(idx['key'].items()), **{k: v for k, v in idx.items() if k != 'key'})])
        print(f'Validator updated; index {field} ({"unique, sparse" if idx.get("sparse") else "plain"}) in place.')
        products = await db.products.find({'status': 'active'}, projection={'embedding': 0}).to_list()
        families = build_family_docs(profile, products)
        await db[FAMILIES_COLLECTION].delete_many({})
        if families:
            await db[FAMILIES_COLLECTION].insert_many(families, ordered=False)
        print(f'Rebuilt {len(families)} product families. Next: uv run scripts/create_indexes.py')
    finally:
        await client.close()


asyncio.run(main())
