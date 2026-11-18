from catalog_demo.catalog import create_catalog_service
from catalog_demo.families import build_family_docs

from .conftest import ENV


async def test_paging_reaches_every_family(masters):
    svc = await create_catalog_service(masters, {**ENV, 'SEED_COUNT': '3000'})
    first = await svc.search(q='')
    total = first['familyTotal']
    assert total > 24 * 2, 'enough families to exceed the old 400-SKU grouping window'
    seen, page = [], 1
    while True:
        r = await svc.search(q='', page=page)
        if not r['items']:
            break
        seen += [i['productId'] for i in r['items']]
        page += 1
    assert len(seen) == len(set(seen)) == total, 'every family appears exactly once across pages'


async def test_family_docs_union_variant_values(masters):
    svc = await create_catalog_service(masters, ENV)
    products = svc.engine.docs
    fams = build_family_docs(masters, products)
    multi = next(f for f in fams if f['variantCount'] > 1)
    variants = [p for p in products if p['productId'] == multi['_id']]
    assert multi['leadSku'] == min(v['_id'] for v in variants)
    skus = multi['sku'] if isinstance(multi['sku'], list) else [multi['sku']]
    assert sorted(skus) == sorted(v['_id'] for v in variants)
    assert 'embedding' not in multi and 'price' not in multi


async def test_card_variant_matches_filters(masters):
    svc = await create_catalog_service(masters, ENV)
    r = await svc.search(q='', category='generic-drugs', filters={'attributes.packageType': ['Bottle']})
    assert r['items']
    assert all(i['attributes'].get('packageType') == 'Bottle' for i in r['items']), 'card shows a variant matching the filter'


async def test_query_card_variant_is_most_relevant(svc):
    r = await svc.search(q='unit dose')
    assert all('Unit dose' in i['handlingFlags'] for i in r['items'][:10])
