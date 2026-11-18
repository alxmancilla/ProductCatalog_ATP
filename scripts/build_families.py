"""Rebuild `product_families` (one search document per product family) from the active SKUs in `products`.

Usage: uv run scripts/build_families.py [--profile masters-pharma]

seed.py and sap_sync.py keep families up to date; run this after loading products some other way.
"""
import asyncio
import os
import sys

from _common import arg, writer_uri

from catalog_demo.engines.atlas import db_name_for
from catalog_demo.families import FAMILIES_COLLECTION, build_family_docs, family_key
from catalog_demo.profile import load_profile


async def main():
    profile = load_profile(arg('profile', os.environ.get('PROFILE')))
    if not family_key(profile):
        sys.exit(f"Profile {profile['id']} has no search.collapseField; keyword search runs on products directly.")
    uri = writer_uri()
    if not uri:
        sys.exit('MONGODB_URI_WRITER (or MONGODB_URI) is not set.')
    from pymongo import AsyncMongoClient
    client = AsyncMongoClient(uri, appname='catalog-build-families')
    db = client[db_name_for(profile, os.environ)]
    try:
        products = await (db.products.find({'status': 'active'}, projection={'embedding': 0})).to_list()
        families = build_family_docs(profile, products)
        await db[FAMILIES_COLLECTION].delete_many({})
        if families:
            await db[FAMILIES_COLLECTION].insert_many(families, ordered=False)
        print(f'Built {len(families)} families from {len(products)} active SKUs in {db.name}.{FAMILIES_COLLECTION}.')
    finally:
        await client.close()


asyncio.run(main())
