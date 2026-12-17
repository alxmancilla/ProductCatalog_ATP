import re

from catalog_demo.experience import is_question, suggest_filters
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import rank_fusion_pipeline


# ---------------- product titles and families ----------------

def test_every_sku_has_family_shared_title(masters):
    by_family = {}
    for p in generate_catalog(masters)['products']:
        assert p['title'] and len(p['title']) < len(p['name']), p['sku']
        by_family.setdefault(p['productId'], p['title'])
        assert by_family[p['productId']] == p['title'], f"family {p['productId']} has mixed titles"


async def test_family_page_axes(ux):
    f = await ux.family('MPP-01081')
    assert len(f['variants']) > 1 and all(v['productId'] == 'MPP-01081' for v in f['variants'])
    keys = [a['key'] for a in f['axes']]
    assert 'attributes.packageDescription' in keys and 'manufacturer' in keys
    assert 'attributes.packageType' not in keys, 'package type is implied by package description'
    assert 'attributes.strength' not in keys, 'strength does not vary within a family'
    assert f['documents'] and f['icon']


async def test_family_access_boundary_and_in_stock(ux):
    pub = await ux.family('MPP-01081', persona='public')
    assert all('account' not in v for v in pub['variants'])
    assert pub['inStockAlternatives'] == []
    buyer = await ux.family('MPP-01081', persona='riverbend')
    assert all(v['account']['price'] > 0 for v in buyer['variants'])
    by_sku = {v['sku']: v for v in buyer['variants']}
    # Alternatives come from ATP (the buy box's source), not from the static offer status.
    assert all(by_sku[s]['stock']['promisable'] and by_sku[s]['stock']['atp'] > 0 for s in buyer['inStockAlternatives'])
    assert {s for s, v in by_sku.items() if v['stock']['promisable']} == set(buyer['inStockAlternatives'])
    assert all('stock' not in v for v in pub['variants'])  # stock levels are restricted on Masters
    assert buyer['ordering']['enabled'] is True and buyer['ordering']['label'] == 'Add to order'


async def test_keyword_results_grouped_into_families(ux):
    r = await ux.find(q='atorvastatin')
    assert r['strategy']['id'] == 'keyword'
    assert r['familyTotal'] == r['total'] == len(r['items'])  # totals are per family
    assert len({i['productId'] for i in r['items']}) == len(r['items'])
    assert any((i.get('variantCount') or 0) > 1 for i in r['items'])


# ---------------- unified search box routing ----------------

async def test_identifier_routing(ux):
    assert (await ux.find(q='MP-100001'))['strategy']['id'] == 'identifier'
    assert (await ux.find(q='4100001'))['items'][0]['sku'] == 'MP-100001'


async def test_routing_strategies(ux):
    assert (await ux.find(q='insulin syringe'))['strategy']['id'] == 'keyword'
    assert (await ux.find(q='single doses sealed separately for medication carts'))['strategy']['id'] == 'hybrid'
    a = await ux.find(q='Do you carry atorvastatin in bulk bottles?')
    assert a['strategy']['id'] == 'answer'
    assert a['answer'] and a['citations']
    z = await ux.find(q='zzqx')
    assert z['strategy']['id'] == 'fallback'
    assert 'No products contain' in z['note']


async def test_clinical_question_refused(ux):
    r = await ux.find(q='What treats a headache?')
    assert r['blocked'] is True and r['items'] == []


def test_is_question():
    assert is_question('Which syringes are latex-free?')
    assert is_question('do you have 1000 count bottles')
    assert not is_question('unit dose atorvastatin')


# ---------------- query → filter suggestions ----------------

async def test_suggestions_before_category(ux):
    r = await ux.find(q='large bulk bottles for high-volume counting')
    s = [f"{x['path']}={x['value']}" for x in r['suggestions']]
    assert 'attributes.packageType=Bottle' in s, s
    assert 'handlingFlags=Bulk pack' in s, s


def test_handling_phrases_and_active_filters(masters):
    facets = [{'path': 'handlingFlags', 'label': 'Handling', 'buckets': [{'value': 'Cold chain', 'count': 9}, {'value': 'Prefilled', 'count': 4}]}]
    assert [x['value'] for x in suggest_filters(masters, 'products that stay refrigerated', facets, {})] == ['Cold chain']
    assert [x['value'] for x in suggest_filters(masters, 'refrigerated prefilled', facets, {'handlingFlags': ['Cold chain']})] == ['Prefilled']


# ---------------- reorder list ----------------

async def test_reorder_lists(ux):
    r = await ux.reorder(persona='riverbend')
    assert len(r['items']) == 12
    assert all(i['account']['price'] > 0 and i['history']['timesOrdered'] > 0 for i in r['items'])
    s = await ux.reorder(persona='summit')
    assert sorted(i['sku'] for i in r['items']) != sorted(i['sku'] for i in s['items'])
    for persona_id in ['public', 'pending', None]:
        x = await ux.reorder(persona=persona_id)
        assert x['available'] is False and x['items'] == []


async def test_reorder_not_exposed_via_http(http):
    prof = (await http.get('/api/profile')).text
    assert 'accountPriceFactors' not in prof and 'ACCT-1001:reorder' not in prof
    assert (await http.get('/api/reorder')).json()['available'] is False
    fam = (await http.get('/api/families/MPP-01081', headers={'x-demo-persona': 'riverbend'})).json()
    assert fam['variants'][0]['account']['price'] > 0
    assert (await http.get('/api/families/NOPE')).status_code == 404


# ---------------- recognised attributes as a hybrid signal ----------------

def test_rank_fusion_attributes_input_only_with_intents(masters):
    base = dict(q='x', query_vector=[0.1], limit=6, plan={}, weights={'vector': 0.6, 'keyword': 0.2, 'attributes': 0.25})
    without = rank_fusion_pipeline(masters, **base)[0]['$rankFusion']
    assert sorted(without['input']['pipelines']) == ['keyword', 'vector']
    assert 'attributes' not in without['combination']['weights']
    with_i = rank_fusion_pipeline(masters, **base, intents=[{'path': 'attributes.packageType', 'value': 'Bottle'}])[0]['$rankFusion']
    attr = with_i['input']['pipelines']['attributes']
    assert attr[0]['$search']['compound']['should'] == [{'equals': {'path': 'attributes.packageType', 'value': 'Bottle'}}]
    assert attr[1]['$limit']
    assert with_i['combination']['weights']['attributes'] == 0.25


async def test_smart_search_fixes_pure_vector_misses(ux):
    bulk = await ux.find(q='large bulk bottles for high-volume counting')
    assert bulk['strategy']['id'] == 'hybrid'
    assert bulk['items'][0]['attributes']['packageType'] == 'Bottle', bulk['items'][0]['title']
    assert re.search('attributes recognised', bulk['note'])
    pf = await ux.find(q='ready-to-use prefilled syringe presentation')
    assert 'Prefilled' in pf['items'][0]['handlingFlags'], pf['items'][0]['title']


async def test_attributes_signal_is_soft(ux):
    r = await ux.find(q='ready-to-use prefilled syringe presentation')
    assert len(r['items']) > 10
    assert any('Prefilled' not in i['handlingFlags'] for i in r['items'])
