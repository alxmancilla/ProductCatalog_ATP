"""Seed MongoDB Atlas with synthetic catalog data generated from the selected retailer profile.

Usage: uv run scripts/seed.py [--count 15000] [--profile masters-pharma] [--dry-run]
"""
import asyncio
import os
import sys
import time

from _common import arg, flag, writer_uri

from catalog_demo.atp import CAPACITY_COLLECTION, RELEASES_COLLECTION, RESERVATIONS_COLLECTION, collection_name as atp_collection, fulfillment
from catalog_demo.cart import CART_COLLECTION, ORDERS_COLLECTION, cart_enabled
from catalog_demo.catalog import embed_products, set_embedding_text
from catalog_demo.embed import create_embedder
from catalog_demo.engines.atlas import db_name_for
from catalog_demo.families import FAMILIES_COLLECTION, build_family_docs
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import EMBEDDING_MODE, product_indexes, synonym_docs
from catalog_demo.profile import load_profile
from catalog_demo.schema import (build_account_lists_json_schema, build_capacity_json_schema, build_cart_json_schema, build_inventory_json_schema,
                                 build_json_schema, build_offers_json_schema, build_orders_json_schema, build_reservations_json_schema)
from catalog_demo.vectors import storage_format, to_stored_vectors


async def main():
    profile = load_profile(arg('profile', os.environ.get('PROFILE')))
    count = int(arg('count', os.environ.get('SEED_COUNT') or str(profile['catalog']['defaultSeedCount'])))
    t0 = time.monotonic()
    g = generate_catalog(profile, count=count)
    products, offers, account_lists = g['products'], g['offers'], g['accountLists']
    print(f"Generated {g['stats']['generated']} products ({g['stats']['perCategory']}) and {len(offers)} account offers.")
    if EMBEDDING_MODE == 'atlas':
        set_embedding_text(profile, products)
        print('EMBEDDING_MODE=atlas: storing embeddingText only; Atlas Automated Embedding generates the vectors.')
    else:
        embedder = create_embedder(profile)
        print(f'Embedding with: {embedder.label}')
        await embed_products(profile, embedder, products)
        print(f'Embedded in {time.monotonic() - t0:.1f}s')
    if flag('dry-run'):
        print('Dry run: nothing written.')
        return
    uri = writer_uri()
    if not uri:
        sys.exit('MONGODB_URI is not set. Copy .env.example to .env (mock mode does not need seeding).')

    from pymongo import AsyncMongoClient
    from pymongo.errors import OperationFailure
    client = AsyncMongoClient(uri, appname='catalog-discovery-seed')
    to_stored_vectors(products)
    print(f'Embedding storage: {storage_format()}')
    db = client[db_name_for(profile, os.environ)]
    try:
        existing = set(await db.list_collection_names())

        async def ensure_validated(name, validator):
            if name in existing:
                await db.command({'collMod': name, 'validator': validator, 'validationLevel': 'strict', 'validationAction': 'error'})
            else:
                await db.create_collection(name, validator=validator, validationLevel='strict', validationAction='error')

        offers_name = (profile.get('accountData') or {}).get('collection') or 'offers'
        await ensure_validated('products', build_json_schema(profile))
        await ensure_validated(offers_name, build_offers_json_schema(profile))
        await ensure_validated('account_lists', build_account_lists_json_schema(profile))

        await db.products.delete_many({'retailerId': profile['id']})
        await db[offers_name].delete_many({})
        await db.synonyms.delete_many({})
        for i in range(0, len(products), 1000):
            await db.products.insert_many(products[i:i + 1000], ordered=False)
        for i in range(0, len(offers), 5000):
            await db[offers_name].insert_many(offers[i:i + 5000], ordered=False)
        await db.account_lists.delete_many({})
        if account_lists:
            await db.account_lists.insert_many(account_lists)
        await db.account_lists.create_index([('accountId', 1), ('type', 1)], unique=True, name='account_type')
        syn = synonym_docs(profile)
        if syn:
            await db.synonyms.insert_many(syn)
        await db.search_rules.delete_many({})  # merchandiser pins: a reseed starts clean, like the synonyms above
        # One search document per product family (keyword search/browse pages over these; see families.py).
        families = build_family_docs(profile, products)
        await db[FAMILIES_COLLECTION].delete_many({})
        if families:
            await db[FAMILIES_COLLECTION].insert_many(families, ordered=False)
        print(f'Built {len(families)} product families in {FAMILIES_COLLECTION}.')

        # _id is the SKU, so no separate sku index (it would duplicate the built-in _id index).
        current = [i['name'] for i in await (await db.products.list_indexes()).to_list()]
        for old in ['sku_unique', 'productId']:
            if old in current:
                await db.products.drop_index(old)
        from pymongo import IndexModel
        await db.products.create_indexes([IndexModel(list(i['key'].items()), **{k: v for k, v in i.items() if k != 'key'})
                                          for i in product_indexes(profile)])
        await db[offers_name].create_index([('accountId', 1), ('sku', 1)], unique=True, name='account_sku')

        # Available to promise: one document per location × SKU (profiles with a `fulfillment` section only).
        inventory = g.get('inventory') or []
        if fulfillment(profile):
            inv_name = atp_collection(profile)
            await ensure_validated(inv_name, build_inventory_json_schema(profile))
            await db[inv_name].delete_many({})
            for i in range(0, len(inventory), 5000):
                await db[inv_name].insert_many(inventory[i:i + 5000], ordered=False)
            await db[inv_name].create_index([('sku', 1), ('locationId', 1)], name='sku_location')
            print(f'Inventory: {len(inventory)} location × SKU documents in {inv_name} (validator: no negative quantities).')
            # Daily pickup capacity: validator (used ≤ limit) + TTL so past days delete themselves.
            await ensure_validated(CAPACITY_COLLECTION, build_capacity_json_schema(profile))
            await db[CAPACITY_COLLECTION].delete_many({})
            await db[CAPACITY_COLLECTION].create_index('expiresAt', expireAfterSeconds=0, name='ttl_expiresAt')
            print(f'{CAPACITY_COLLECTION}: validator (used ≤ limit) and TTL index on expiresAt.')
            # Holds: TTL deletes them when they expire; pre-images let the change stream see WHICH hold was deleted.
            await ensure_validated(RESERVATIONS_COLLECTION, build_reservations_json_schema(profile))
            await db.command({'collMod': RESERVATIONS_COLLECTION, 'changeStreamPreAndPostImages': {'enabled': True}})
            await db[RESERVATIONS_COLLECTION].delete_many({})
            await db[RESERVATIONS_COLLECTION].create_index('expiresAt', expireAfterSeconds=0, name='ttl_expiresAt')
            await db[RESERVATIONS_COLLECTION].create_index('sku', name='sku')
            # One marker per released hold (makes the release idempotent); kept 7 days.
            await db[RELEASES_COLLECTION].delete_many({})
            await db[RELEASES_COLLECTION].create_index('expiresAt', expireAfterSeconds=0, name='ttl_expiresAt')
            await db.catalog_meta.delete_many({'_id': {'$regex': '^resumeToken:'}})
            print(f'{RESERVATIONS_COLLECTION}: validator, TTL on expiresAt, change-stream pre-images; {RELEASES_COLLECTION}: TTL 7 days.')

        # Cart and checkout: one bounded cart per account (TTL removes abandoned carts), and the orders checkout writes.
        if cart_enabled(profile):
            await ensure_validated(CART_COLLECTION, build_cart_json_schema(profile))
            await db[CART_COLLECTION].delete_many({})
            await db[CART_COLLECTION].create_index('expiresAt', expireAfterSeconds=0, name='ttl_expiresAt')
            await ensure_validated(ORDERS_COLLECTION, build_orders_json_schema(profile))
            await db[ORDERS_COLLECTION].delete_many({})
            await db[ORDERS_COLLECTION].create_index([('accountId', 1), ('placedAt', -1)], name='account_placedAt')
            print(f'{CART_COLLECTION}: validator (bounded lines) + TTL on expiresAt; {ORDERS_COLLECTION}: validator + {{accountId, placedAt}} index.')

        # Show the validator protecting core fields.
        try:
            await db.products.insert_one({'_id': 'BAD-1', 'sku': 'not-a-sku', 'category': profile['categories'][0]['id'], 'name': 'Invalid demo record'})
            print('WARNING: invalid document was accepted — check validator.')
        except OperationFailure as e:
            print(f"Validator check OK — invalid product rejected ({'DocumentValidationFailure' if e.code == 121 else e})." )
        print(f'Seeded db "{db.name}" in {time.monotonic() - t0:.1f}s. Next: uv run scripts/create_indexes.py')
    finally:
        await client.close()


asyncio.run(main())
