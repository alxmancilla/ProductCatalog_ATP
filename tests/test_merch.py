import copy

import httpx

from catalog_demo.catalog import create_catalog_service
from catalog_demo.merch import MerchService, parse_terms, rule_key
from catalog_demo.pipelines import PIN_SCORE, search_operator
from catalog_demo.server import create_app

NW_ENV = {'DATA_MODE': 'mock', 'EMBEDDING_PROVIDER': 'local', 'PROFILE': 'northwind-outdoor'}


async def _setup(northwind):
    profile = copy.deepcopy(northwind)  # synonym edits change the profile in memory: keep them out of other tests
    svc = await create_catalog_service(profile, NW_ENV)
    m = MerchService(profile, svc.engine)
    await m.sync_profile()
    return svc, m


def test_rule_key_and_terms():
    assert rule_key('  Tent  ') == rule_key('tent') == 'tent'
    assert parse_terms('Flashlight, Headlamp, headlamp') == (['flashlight', 'headlamp'], None)
    assert parse_terms('only one')[1] and parse_terms('a, <script>')[1]


def test_pins_are_a_constant_score_clause(northwind):
    op = search_operator(northwind, q='tent', pins=['NWP-01011'])
    assert {'in': {'path': 'productId', 'value': ['NWP-01011'], 'score': {'constant': {'value': PIN_SCORE}}}} in op['compound']['should']
    assert op['compound']['filter']  # filters still decide what may appear
    assert not any('in' in clause for clause in search_operator(northwind, q='tent')['compound']['should'])


async def test_synonym_edit_changes_search_live(northwind):
    svc, m = await _setup(northwind)
    assert (await svc.search(q='flashlight'))['total'] == 0
    r = await m.add_synonym('flashlight, headlamp')
    assert r['ok'] and r['operation']['insertOne']['collection'] == 'synonyms'
    hits = await svc.search(q='flashlight')
    assert hits['total'] > 0 and all(i['category'] == 'lighting' for i in hits['items'])
    syn = next(d for d in (await m.state())['synonyms'] if d['synonyms'] == ['flashlight', 'headlamp'])
    assert (await m.remove_synonym(syn['_id']))['ok']
    assert (await svc.search(q='flashlight'))['total'] == 0
    assert not (await m.add_synonym('just one'))['ok']


async def test_pin_leads_results_and_respects_filters(northwind):
    svc, m = await _setup(northwind)
    before = await svc.search(q='tent')
    last = before['items'][-1]['productId']
    assert before['items'][0]['productId'] != last
    assert (await m.pin('Tent', last))['ok']  # rules are per normalised query
    after = await svc.search(q='tent')
    assert after['items'][0]['productId'] == last and after['items'][0]['pinned'] and after['debug']['merchandising']['pins'] == [last]
    assert all(i['productId'] != last for i in (await svc.search(q='tent', category='footwear'))['items'])  # filters still apply
    bag = next(i['productId'] for i in (await svc.search(q='sleeping bag'))['items'])
    assert (await m.pin('tent', bag))['ok']  # a pin can add a product the words don't match (merchandising choice)
    assert [i['productId'] for i in (await svc.search(q='tent'))['items'][:2]] == [bag, last]
    st = await m.state()
    assert [p['productId'] for p in st['rules'][0]['pinned']] == [bag, last]
    await m.pin('tent', bag, pin=False)
    await m.pin('tent', last, pin=False)
    assert (await m.state())['rules'] == [] and 'pinned' not in (await svc.search(q='tent'))['items'][0]
    assert not (await m.pin('tent', 'NWP-NOPE'))['ok'] and not (await m.pin('', last))['ok']


async def test_http_merch_endpoints_and_gating():
    bundle = await create_app(NW_ENV)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bundle['app']), base_url='http://test') as c:
        assert (await c.get('/api/merch')).status_code == 200
        r = await c.post('/api/merch/synonyms/add', params={'terms': 'fire maker, stove'})
        assert r.status_code == 200
        assert (await c.post('/api/merch/synonyms/add', params={'terms': 'x'})).status_code == 400
        syn = next(d['_id'] for d in (await c.get('/api/merch')).json()['synonyms'] if d['synonyms'] == ['fire maker', 'stove'])
        assert (await c.post('/api/merch/synonyms/remove', params={'id': syn})).status_code == 200
    from tests.test_assessment_items import _Jwks
    oidc = {**NW_ENV, 'AUTH_MODE': 'oidc', 'OIDC_ISSUER': 'https://idp.example', 'OIDC_AUDIENCE': 'catalog-api'}
    off = await create_app(oidc, jwks_client=_Jwks())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off['app']), base_url='http://test') as c:
        assert (await c.post('/api/merch/synonyms/add', params={'terms': 'a, b'})).status_code == 405
        assert (await c.get('/api/merch')).status_code == 404
