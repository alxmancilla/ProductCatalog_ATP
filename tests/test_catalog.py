import copy
import json
import re

import pytest

from catalog_demo.evaluate import matches_expectation
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import (identifier_query, keyword_pipeline, product_indexes, search_index_definition,
                                    search_operator, vector_index_definition, vector_pipeline)
from catalog_demo.profile import all_facet_paths, facet_fields_for, search_paths, validate_profile
from catalog_demo.schema import build_offers_json_schema, validate_product


def as_list(x):
    return x if isinstance(x, list) else [x]


# ---------------- retailer profiles ----------------

def test_profiles_valid_and_independent(masters, northwind):
    assert validate_profile(masters) == []
    assert validate_profile(northwind) == []
    assert len(masters['categories']) == 7
    ids = {c['id'] for c in masters['categories']}
    assert not any(c['id'] in ids for c in northwind['categories'])


def test_profile_validation_catches_restricted_public_field(masters):
    bad = copy.deepcopy(masters)
    bad['visibility']['publicProductFields'].append('price')
    assert 'restricted field price' in ','.join(validate_profile(bad))


# ---------------- synthetic data ----------------

def test_synthetic_deterministic_and_valid(masters):
    a, b = generate_catalog(masters), generate_catalog(masters)
    assert [p['sku'] for p in a['products']] == [p['sku'] for p in b['products']]
    for c in masters['categories']:
        assert any(p['category'] == c['id'] for p in a['products']), c['id']
    for p in a['products']:
        assert validate_product(masters, p) == []


def test_products_never_contain_restricted_fields(masters):
    products = generate_catalog(masters)['products']
    for f in masters['visibility']['restrictedFields']:
        assert all(f['key'] not in p for p in products), f['key']


def test_supports_15000_skus(masters):
    r = generate_catalog(masters, count=15000)
    assert len(r['products']) == 15000
    assert len({p['sku'] for p in r['products']}) == 15000


def test_validator_rejects_missing_category_attribute(masters):
    p = next(x for x in generate_catalog(masters)['products'] if x['category'] == 'ancillary-supplies')
    bad = {**p, 'attributes': {k: v for k, v in p['attributes'].items() if k != 'supplyType'}}
    assert 'requires attributes.supplyType' in ','.join(validate_product(masters, bad))


# ---------------- keyword search, autocomplete, facets ----------------

async def test_ranks_ingredient_matches_first(svc):
    r = await svc.search(q='atorvastatin')
    assert r['kind'] == 'keyword'
    assert all(re.search('atorvastatin', i.get('activeIngredient', ''), re.I) for i in r['items'][:10])


async def test_unit_dose_ranks_first(svc):
    r = await svc.search(q='unit dose')
    assert all('Unit dose' in i['handlingFlags'] for i in r['items'][:10])


async def test_synonym_ud(svc):
    r = await svc.search(q='ud')
    assert all('Unit dose' in i['handlingFlags'] for i in r['items'][:5])


async def test_autocomplete_prefix(svc):
    r = await svc.autocomplete('ator')
    assert r['items'] and all(re.search('atorvastatin', i['name'], re.I) for i in r['items'])


async def test_filters_are_authoritative(svc):
    r = await svc.search(q='', category='generic-drugs', filters={'attributes.packageType': ['Unit-dose blister']})
    assert r['total'] > 0
    assert all(i['category'] == 'generic-drugs' and i['attributes']['packageType'] == 'Unit-dose blister' for i in r['items'])


async def test_facets_adapt_to_category(svc, masters):
    def paths(cat):
        return [f['path'] for f in facet_fields_for(masters, cat)]
    assert 'attributes.dosageForm' in paths('generic-drugs')
    assert 'attributes.supplyType' in paths('ancillary-supplies')
    assert not any(p.startswith('attributes.') for p in paths(None))
    r = await svc.search(q='', category='ancillary-supplies')
    f = next(f for f in r['facets'] if f['path'] == 'attributes.supplyType')
    assert any(b['value'] == 'Syringe' for b in f['buckets'])


# ---------------- exact identifier lookup ----------------

async def test_sku_exact_case_insensitive(svc):
    for q in ['MP-100001', 'mp-100001', '  MP-100001 ']:
        r = await svc.search(q=q)
        assert r['kind'] == 'identifier'
        assert [i['sku'] for i in r['items']] == ['MP-100001']


async def test_unknown_sku_no_results(svc):
    r = await svc.search(q='MP-999999')
    assert r['kind'] == 'identifier' and r['items'] == []


async def test_identifier_in_semantic_uses_lookup(svc):
    assert (await svc.semantic(q='MP-100001'))['kind'] == 'identifier'


# ---------------- public vs authorized boundary ----------------

async def test_public_personas_get_no_restricted_values(svc):
    for persona_id in ['public', 'pending', None, 'nonexistent']:
        r = await svc.search(q='syringe', persona=persona_id)
        assert all('account' not in i for i in r['items']), persona_id
        assert all(not f['visible'] for i in r['items'] for f in i['restricted'])
        assert '"price":' not in json.dumps(r['items'], separators=(',', ':'), default=str)
        d = await svc.product('MP-100001', persona_id)
        assert 'account' not in d['product']


async def test_buyers_see_configured_fields_only(svc, masters):
    restricted_keys = [f['key'] for f in masters['visibility']['restrictedFields']]
    a = await svc.product('MP-100001', 'riverbend')
    b = await svc.product('MP-100001', 'summit')
    assert sorted(a['product']['account']) == sorted(['accountId', 'currency', *restricted_keys])
    assert a['product']['account']['accountId'] == 'ACCT-1001'
    assert a['product']['account']['price'] != b['product']['account']['price']
    rest = {k: v for k, v in a['product'].items() if k not in ('account', 'restricted')}
    s = json.dumps(rest, separators=(',', ':'), default=str)
    assert not re.search(f'"({"|".join(restricted_keys)})":(?!"[a-zA-Z]+")', s)


async def test_other_profile_restricted_fields(nw_svc):
    pub = await nw_svc.product('NW-100001', 'public')
    mem = await nw_svc.product('NW-100001', 'member')
    assert 'account' not in pub['product']
    assert sorted(mem['product']['account']) == ['accountId', 'currency', 'inventoryStatus', 'price']


# ---------------- semantic discovery ----------------

def _semantic_examples():
    from catalog_demo.profile import load_profile
    return load_profile('masters-pharma')['discoveryExamples']['semantic']


@pytest.mark.parametrize('ex', _semantic_examples(), ids=lambda e: e['query'][:40])
async def test_semantic_examples(svc, masters, ex):
    r = await svc.semantic(q=ex['query'], limit=5)
    rel = [matches_expectation(i, ex['expect']) for i in r['items']]
    assert rel[0], f"top result should match; got {r['items'][0]['name'] if r['items'] else None}"
    # Results are grouped into product families, so relevance is counted per family.
    available = len({p['productId'] for p in generate_catalog(masters)['products'] if matches_expectation(p, ex['expect'])})
    assert sum(rel) >= min(3, available), f'P@5 too low; got {rel} (relevant families {available})'
    assert all(isinstance(i['why']['similarity'], float) for i in r['items'])


async def test_northwind_semantic_examples(nw_svc, northwind):
    for ex in northwind['discoveryExamples']['semantic']:
        r = await nw_svc.semantic(q=ex['query'], limit=5)
        assert matches_expectation(r['items'][0], ex['expect']), ex['query']


async def test_vector_results_respect_prefilters(svc):
    r = await svc.semantic(q='individually sealed single doses', category='otc')
    assert r['items'] and all(i['category'] == 'otc' for i in r['items'])


async def test_clinical_queries_refused(svc):
    for q in ['what treats a headache', 'substitute for Lipravex', 'is this safe for children', 'symptoms of flu']:
        r = await svc.semantic(q=q)
        assert r['blocked'] is True, q
        assert r['items'] == []


async def test_disclaimer_and_simulated_label(svc):
    r = await svc.semantic(q='refrigerated products')
    assert 'does not establish equivalence' in r['note']
    assert 'SIMULATED' in svc.status['vectorLabel']


# ---------------- Atlas definitions ----------------

def test_search_index_maps_every_facet_as_token(masters):
    d = search_index_definition(masters)

    def lookup(path):
        parts = path.split('.')
        o = d['mappings']['fields']
        for p in parts[:-1]:
            o = o[p]['fields']
        return o[parts[-1]]
    for p in all_facet_paths(masters):
        assert any(x['type'] == 'token' for x in as_list(lookup(p))), p
    assert d['mappings']['dynamic'] is False


def test_vector_pipeline_first_stage_indexed_filters_only(masters):
    pipe = vector_pipeline(masters, [0.1], 12, None, 'otc', {'attributes.packageType': ['Bottle'], 'attributes.strength': ['10 mg']})
    vs = pipe[0]['$vectorSearch']
    assert vs['limit'] <= vs['numCandidates'] <= 10000
    assert 'attributes.strength' not in json.dumps(vs['filter'])
    assert vector_index_definition(masters, 1024)['fields'][0]['numDimensions'] == 1024


def test_keyword_pipeline_one_round_trip(masters):
    pipe = keyword_pipeline(masters, q='syringe')
    assert len(pipe) == 3
    assert len(pipe[0]['$search']['facet']['operator']['compound']['should']) <= 8
    facet = pipe[-1]['$facet']
    assert facet['meta'][0] == {'$replaceWith': '$$SEARCH_META'}
    # Runs on product_families (one doc per family): no $group window; the card's variant comes from a $lookup.
    assert pipe[0]['$search']['index'].startswith('catalog_family_search')
    assert not any('$group' in st for st in facet['docs'])
    lookup = next(st['$lookup'] for st in facet['docs'] if '$lookup' in st)
    assert (lookup['from'], lookup['localField'], lookup['foreignField']) == ('products', '_id', 'productId')
    proj = lookup['pipeline'][-1]['$project']
    for f in masters['visibility']['restrictedFields']:
        assert f['key'] not in proj
    assert 'embedding' not in proj


# ---------------- B-tree indexes and validators ----------------

def test_identifier_or_branches_indexed(masters):
    q = identifier_query(masters, 'X')
    idx = product_indexes(masters)
    indexed = {'_id', *(next(iter(i['key'])) for i in idx)}
    for branch in q['$or']:
        assert next(iter(branch)) in indexed, branch
    assert any('_id' in b for b in q['$or']) and not any('sku' in b for b in q['$or'])
    assert not any('sku' in i['key'] for i in idx)
    assert next(i for i in idx if 'sapMaterialNumber' in i['key'])['unique'] is True


def test_text_clauses_cover_every_path_once(masters):
    op = [c for c in search_operator(masters, q='x')['compound']['should'] if 'text' in c and c['text'].get('synonyms')]
    covered = [p for c in op for p in as_list(c['text']['path'])]
    assert sorted(covered) == sorted(p['path'] for p in search_paths(masters))


def test_offers_validator(masters):
    schema = build_offers_json_schema(masters)['$jsonSchema']
    offers = generate_catalog(masters)['offers']

    def ok(o):
        return (all(k in o for k in schema['required']) and re.search(schema['properties']['sku']['pattern'], o['sku'])
                and o['inventoryStatus'] in schema['properties']['inventoryStatus']['enum'] and o['price'] >= 0)
    assert all(ok(o) for o in offers)
    assert not ok({**offers[0], 'inventoryStatus': 'Maybe'})


# ---------------- HTTP API ----------------

async def test_http_persona_header_and_filter_allowlist(http):
    assert '"price":' not in (await http.get('/api/search?q=syringe')).text
    buyer = (await http.get('/api/search?q=syringe', headers={'x-demo-persona': 'riverbend'})).json()
    assert buyer['items'][0]['account']['price'] > 0
    evil = (await http.get('/api/search?q=&f.%24where=1&f.attributes.dosageForm=Tablet')).json()
    assert all(i['attributes']['dosageForm'] == 'Tablet' for i in evil['items'])
    assert (await http.get('/api/products/NOPE-1')).status_code == 404
    assert (await http.post('/api/search')).status_code == 405


async def test_static_files_and_errors(http):
    index = await http.get('/')
    assert index.status_code == 200 and index.headers['content-type'].startswith('text/html')
    assert (await http.get('/app.js')).headers['content-type'] == 'text/javascript'
    missing = await http.get('/nope.txt')
    assert missing.status_code == 404 and missing.json() == {'error': 'Not found'}
    for path in ['/../.env', '/%2e%2e/.env', '/..%2f.env', '/%2e%2e%2fpyproject.toml']:
        r = await http.get(path)
        assert r.status_code == 404 and r.json() == {'error': 'Not found'}, path


def test_fuzzy_one_edit():
    from catalog_demo.engines.mock import _fuzzy_match
    from catalog_demo.pipelines import FUZZY
    assert FUZZY == {'maxEdits': 1, 'prefixLength': 1}
    assert all(_fuzzy_match(q, 'tent') for q in ['tnet', 'tentt', 'tant', 'tet'])
    assert not any(_fuzzy_match(q, 'tent') for q in ['tent', 'rent', 'etnt', 'tnte', 'tentss'])


@pytest.mark.asyncio
async def test_fuzzy_keyword_search(nw_svc):
    exact = await nw_svc.search('tent')
    assert exact['total'] and (await nw_svc.search('tnet'))['total'] and (await nw_svc.search('tentt'))['total']
