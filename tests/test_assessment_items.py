import copy
import json
import re

import pytest

from catalog_demo import pipelines as P
from catalog_demo.catalog import create_catalog_service
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import family_pipeline, identifier_query, keyword_pipeline, product_indexes, search_index_definition
from catalog_demo.schema import (SCHEMA_VERSION, build_account_lists_json_schema, build_json_schema, build_offers_json_schema,
                                 validate_product)

from .conftest import ENV


def as_list(x):
    return x if isinstance(x, list) else [x]


# schema versioning + bounded account lists
def test_schema_version_everywhere(masters):
    g = generate_catalog(masters)
    for d in [*g['products'], *g['offers'], *g['accountLists']]:
        assert d['schemaVersion'] == SCHEMA_VERSION
    for v in [build_json_schema(masters), build_offers_json_schema(masters), build_account_lists_json_schema(masters)]:
        assert 'schemaVersion' in v['$jsonSchema']['required']
        assert v['$jsonSchema']['properties']['schemaVersion']['bsonType'] == 'int'
    no_version = {k: v for k, v in g['products'][0].items() if k != 'schemaVersion'}
    assert 'missing schemaVersion' in ','.join(validate_product(masters, no_version))


def test_account_list_items_bounded(masters):
    s = build_account_lists_json_schema(masters)['$jsonSchema']
    assert s['properties']['items']['maxItems'] >= masters['accountData']['reorder']['itemsPerAccount']
    assert isinstance(s['properties']['items']['maxItems'], int)
    assert s['properties']['items']['items']['properties']['sku']['pattern'] == masters['catalog']['skuPattern']


# family page in one query
def test_lookup_only_for_entitled_account(masters):
    pub = family_pipeline(masters, 'MPP-01081')
    assert not any('$lookup' in s for s in pub)
    buyer = family_pipeline(masters, 'MPP-01081', 'ACCT-1001')
    lk = next(s for s in buyer if '$lookup' in s)['$lookup']
    assert lk['from'] == 'offers'
    assert lk['localField'] == 'sku' and lk['foreignField'] == 'sku'
    assert lk['pipeline'][0] == {'$match': {'accountId': 'ACCT-1001'}}
    assert buyer[0] == {'$match': {'productId': 'MPP-01081', 'status': 'active'}}
    assert buyer[1] == {'$sort': {'_id': 1}}


def test_product_id_index_serves_family(masters):
    idx = product_indexes(masters)
    assert next(i for i in idx if i['name'] == 'productId_id')['key'] == {'productId': 1, '_id': 1}
    first = {'_id', *(next(iter(i['key'])) for i in idx)}
    for b in identifier_query(masters, 'X')['$or']:
        assert next(iter(b)) in first


async def test_family_endpoint_prices(ux):
    b = await ux.family('MPP-01081', persona_id='riverbend')
    assert all(v['account']['price'] > 0 for v in b['variants'])
    assert b['debug']['roundTrips'] == 1
    p = await ux.family('MPP-01081', persona_id='pending')
    assert all('account' not in v for v in p['variants'])


# browse sorted by title
def test_browse_sort_by_title(masters):
    assert keyword_pipeline(masters, q='')[0]['$search']['sort'] == {'title': 1}
    assert any(d['type'] == 'token' for d in as_list(search_index_definition(masters)['mappings']['fields']['title']))


# parallel descriptive path
async def test_hybrid_accepts_precomputed_vector(app_bundle):
    svc = app_bundle['svc']
    calls = 0
    orig = svc.embedder.embed_query

    async def counting(q):
        nonlocal calls
        calls += 1
        return await orig(q)
    v = await orig('bulk bottles')
    svc.embedder.embed_query = counting
    try:
        await svc.hybrid(q='bulk bottles', limit=5, query_vector=v)
    finally:
        del svc.embedder.embed_query
    assert calls == 0


# blue/green versioned search indexes
def test_content_addressed_index_names(masters):
    d = P.search_index_definition(masters)
    a = P.versioned_index_name('catalog_search', d)
    assert re.fullmatch(r'catalog_search_[0-9a-f]{8}', a)
    assert P.versioned_index_name('catalog_search', copy.deepcopy(d)) == a
    changed = copy.deepcopy(d)
    changed['mappings']['fields']['newField'] = {'type': 'token'}
    assert P.versioned_index_name('catalog_search', changed) != a


def test_active_pointer_changes_every_stage(masters):
    before = dict(P.INDEX)
    try:
        P.set_active_indexes('catalog_search_v2', 'catalog_vector_v2', 'catalog_family_search_v2')
        s = json.dumps([
            P.keyword_pipeline(masters, q='x'), P.keyword_results_pipeline(masters, q='x'), P.autocomplete_pipeline(masters, 'x'),
            P.vector_pipeline(masters, [0]),
            P.rank_fusion_pipeline(masters, q='x', query_vector=[0], intents=[{'path': 'category', 'value': 'otc'}]),
        ], separators=(',', ':'))
        assert not re.search(r'"index":"catalog_(search|vector|family_search)"', s)
        assert s.count('catalog_family_search_v2') == 1  # keyword/browse runs on product_families
        assert s.count('catalog_search_v2') == 4
        assert s.count('catalog_vector_v2') == 2
    finally:
        P.set_active_indexes(**before)


# least-privilege access model
async def test_access_model_reporting(masters):
    svc = await create_catalog_service(masters, ENV)
    assert 'mock' in svc.status['accessModel']
    from catalog_demo.engines.atlas import create_atlas_engine
    with pytest.raises(ValueError, match='MONGODB_URI_PUBLIC'):
        await create_atlas_engine(masters, {})
