"""Store `embeddingText` (the public text that gets embedded) on every product, for Atlas Automated Embedding.

Usage: uv run scripts/backfill_embedding_text.py [--profile masters-pharma]

seed.py and sap_sync.py already write it; run this once on data loaded before EMBEDDING_MODE=atlas existed.
Only documents whose text changed are written, so Atlas re-embeds just those.
"""
import asyncio
import os
import sys

from _common import arg, writer_uri

from catalog_demo.engines.atlas import db_name_for
from catalog_demo.profile import load_profile
from catalog_demo.schema import build_json_schema
from catalog_demo.text import embedding_text


async def main():
    profile = load_profile(arg('profile', os.environ.get('PROFILE')))
    uri = writer_uri()
    if not uri:
        sys.exit('MONGODB_URI_WRITER (or MONGODB_URI) is not set.')
    from pymongo import AsyncMongoClient, UpdateOne
    client = AsyncMongoClient(uri, appname='catalog-backfill-embedding-text')
    db = client[db_name_for(profile, os.environ)]
    try:
        await db.command({'collMod': 'products', 'validator': build_json_schema(profile), 'validationLevel': 'strict',
                          'validationAction': 'error'})
        ops = []
        async for d in db.products.find({}, projection={'embedding': 0}):
            text = embedding_text(profile, d)
            if d.get('embeddingText') != text:
                ops.append(UpdateOne({'_id': d['_id']}, {'$set': {'embeddingText': text}}))
        if ops:
            await db.products.bulk_write(ops, ordered=False)
        print(f'embeddingText set on {len(ops)} products in {db.name}.products (validator updated).')
    finally:
        await client.close()


asyncio.run(main())
