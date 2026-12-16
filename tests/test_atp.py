import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from catalog_demo.access import resolve_persona
from catalog_demo.atp import (AtpService, availability_summary, compute_atp, inventory_for_sku, local_now, pickup_window, promise,
                              ship_window)
from catalog_demo.catalog import create_catalog_service
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import search_index_definition, vector_index_definition
from catalog_demo.server import create_app

NW_ENV = {'DATA_MODE': 'mock', 'EMBEDDING_PROVIDER': 'local', 'PROFILE': 'northwind-outdoor'}
MON_10AM = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo('America/Denver'))


@pytest.fixture
async def atp(northwind):
    svc = await create_catalog_service(northwind, NW_ENV)
    return svc, AtpService(northwind, svc.engine)


def _sku_with(northwind, pred):
    """First generated SKU whose per-location inventory satisfies `pred(by_location)`."""
    for p in generate_catalog(northwind)['products']:
        by_loc = {d['locationId']: d for d in inventory_for_sku(northwind, p['sku'], p['productId'])}
        if pred(by_loc):
            return p['sku']
    raise AssertionError('no SKU matches')


def test_atp_rule():
    assert compute_atp(5, 1, 2, True) == 2  # the article's example
    assert compute_atp(5, 1, 2, False) == 0  # store not in online selling
    assert compute_atp(1, 1, 2, True) == 0  # never negative


def test_generation_is_deterministic_and_summarised(northwind):
    a, b = generate_catalog(northwind), generate_catalog(northwind)
    assert a['inventory'] == b['inventory'] and len(a['inventory']) == len(a['products']) * 4
    inv = {}
    for d in a['inventory']:
        assert d['atp'] == compute_atp(d['onHand'], d['reserved'], d['safetyStock'], d['onlineEnabled'])
        inv.setdefault(d['sku'], []).append(d)
    for p in a['products']:
        assert p['availability'] == availability_summary(northwind, inv[p['sku']])
        assert 'Fort Collins' not in p['availability']['pickupStores']  # not online-enabled: never promised


def test_masters_stock_is_delivery_only(masters):
    g = generate_catalog(masters, count=50)
    assert len(g['inventory']) == 50 * 2 and {d['locationId'] for d in g['inventory']} == {'CMH', 'RNO'}
    assert all(p['availability']['pickupStores'] == [] for p in g['products'])
    assert 'availability' not in masters['visibility']['publicProductFields']  # stored for sync, never shown publicly
    inv = inventory_for_sku(masters, g['products'][0]['sku'], 'X')
    p = promise(masters, inv, resolve_persona(masters, 'riverbend'), True, MON_10AM)
    assert p['pickupLabel'] is None and p['stores'] == []
    assert p['ship'] is None or p['shipLabel'].startswith('Delivery — arrives')


def test_indexes_include_the_summary(northwind):
    s = str(search_index_definition(northwind))
    assert 'pickupStores' in s
    assert {'type': 'filter', 'path': 'availability.pickupStores'} in vector_index_definition(northwind, 512)['fields']


def test_promise_counts_only_for_members(northwind):
    sku = _sku_with(northwind, lambda L: L['BOU']['atp'] > 0)
    inv = inventory_for_sku(northwind, sku, 'X')
    guest = promise(northwind, inv, resolve_persona(northwind, 'public'), False, MON_10AM)
    member = promise(northwind, inv, resolve_persona(northwind, 'member'), True, MON_10AM)
    assert all('atp' not in s for s in guest['stores'])
    assert member['stores'][0]['home'] and member['stores'][0]['name'] == 'Boulder' and member['stores'][0]['atp'] > 0
    assert member['pickupLabel'].startswith('Pickup today at Boulder — ') and 'order within 8 h 0 min' in member['pickupLabel']
    assert member['ship'] is None or member['ship']['earliest'] > '2026-12-14'


def test_cutoffs_and_weekends(northwind):
    slc = next(x for x in northwind['fulfillment']['locations'] if x['id'] == 'SLC')  # ships same day before 14:00, 2–4 days
    before = ship_window(slc, local_now(northwind, MON_10AM))
    assert before['shipDate'] == '2026-12-14' and before['earliest'] == '2026-12-16' and before['orderWithin'] == '4 h 0 min'
    after = ship_window(slc, local_now(northwind, MON_10AM + timedelta(hours=5)))  # 15:00, past the cut-off
    assert after['shipDate'] == '2026-12-15' and after['earliest'] == '2026-12-17' and after['orderWithin'] is None
    saturday = ship_window(slc, local_now(northwind, MON_10AM - timedelta(days=2)))
    assert saturday['shipDate'] == '2026-12-14'  # weekend orders ship Monday
    bou = next(x for x in northwind['fulfillment']['locations'] if x['id'] == 'BOU')
    late = pickup_window(bou, {'atp': 2}, local_now(northwind, MON_10AM + timedelta(hours=9)), {})
    assert late['when'] == 'tomorrow' and 'cut-off' in late['reason']


async def test_pickup_capacity_is_taken_with_the_stock(northwind):
    svc = await create_catalog_service(northwind, NW_ENV)
    a = AtpService(northwind, svc.engine, clock=lambda: MON_10AM)
    limit = next(x for x in northwind['fulfillment']['locations'] if x['id'] == 'BOU')['pickupCapacity']
    skus = [p['sku'] for p in generate_catalog(northwind)['products']
            if inventory_for_sku(northwind, p['sku'], p['productId'])[0]['atp'] > 0][:limit + 1]
    for sku in skus[:limit]:
        r = await a.reserve(sku, 'BOU', 1)
        assert r['ok'] and r['slot']['limit'] == limit and 'transaction' in r['operation'] and 'today' in r['message']
    p = (await a.availability(skus[limit], resolve_persona(northwind, 'member')))['promise']
    assert p['pickupLabel'].startswith('Pickup tomorrow at Boulder') and 'full' in p['pickupLabel']
    # Today is full, so the next order is promised tomorrow and takes tomorrow's slot (not today's).
    nxt = await a.reserve(skus[limit], 'BOU', 1)
    assert nxt['ok'] and 'tomorrow' in nxt['message'] and (await svc.engine.get_holds(skus[limit]))[0]['slotId'] == 'BOU:2026-12-15'
    await a.reset(skus[0])
    assert (await a.availability(skus[1], resolve_persona(northwind, 'member')))['promise']['pickupLabel'].startswith('Pickup today')


async def test_card_badges(northwind):
    svc = await create_catalog_service(northwind, NW_ENV)
    a = AtpService(northwind, svc.engine, clock=lambda: MON_10AM)
    skus = [p['sku'] for p in generate_catalog(northwind)['products'][:24]]
    member = (await a.badges(skus, resolve_persona(northwind, 'member')))['items']
    guest = (await a.badges(skus, resolve_persona(northwind, 'public')))['items']
    assert set(member) == set(skus) and all('pickup' not in b for b in guest.values())
    assert any(b['delivery'] == 'Arrives Wed Dec 16' for b in member.values())
    assert any(b['pickup'] == 'Pickup today at Boulder' for b in member.values())


async def test_race_for_last_units_one_winner(atp, northwind):
    svc, a = atp
    sku = _sku_with(northwind, lambda L: L['DEN']['atp'] > 0)
    n = next(b for b in (await a.availability(sku, resolve_persona(northwind, 'member')))['breakdown'] if b['locationId'] == 'DEN')['atp']
    results = await asyncio.gather(a.reserve(sku, 'DEN', n), a.reserve(sku, 'DEN', n))
    assert sorted(r['ok'] for r in results) == [False, True]
    assert 'another order got there first' in next(r for r in results if not r['ok'])['message']
    after = await a.availability(sku, resolve_persona(northwind, 'member'))
    assert next(b for b in after['breakdown'] if b['locationId'] == 'DEN')['atp'] == 0
    # Crossing zero updates the search-facing summary on the product.
    assert 'Denver' not in (await svc.engine.raw_document(sku))['availability']['pickupStores']
    await a.reset(sku)
    assert 'Denver' in (await svc.engine.raw_document(sku))['availability']['pickupStores']


async def test_pos_sale_can_use_safety_stock(atp, northwind):
    _, a = atp
    sku = _sku_with(northwind, lambda L: L['BOU']['onHand'] > 0 and L['BOU']['atp'] == 0)
    r = await a.pos_sale(sku, 'BOU', 1)
    assert r['ok'] and r['atp'] == 0 and r['search']['changed'] is False
    assert not (await a.reserve(sku, 'BOU', 1))['ok']  # online can't take safety stock


async def test_pickup_filter_follows_the_summary(atp, northwind):
    svc, a = atp
    r = await svc.search(filters={'availability.pickupStores': ['Boulder']})
    assert r['familyTotal'] and all('Boulder' in i['availability']['pickupStores'] for i in r['items'])
    v = await svc.semantic('warm sleeping bag', filters={'availability.pickupStores': ['Boulder']})
    assert all('Boulder' in i['availability']['pickupStores'] for i in v['items'])


async def test_http_simulation_and_gating():
    bundle = await create_app(NW_ENV)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bundle['app']), base_url='http://test') as c:
        sku = 'NW-100002'
        guest = (await c.get('/api/availability', params={'sku': sku})).json()
        member = (await c.get('/api/availability', params={'sku': sku}, headers={'x-demo-persona': 'member'})).json()
        assert guest['countsVisible'] is False and all('atp' not in s for s in guest['promise']['stores'])
        assert member['countsVisible'] is True and member['breakdown']
        assert (await c.post('/api/inventory/sale', params={'sku': sku, 'location': 'SLC'})).status_code == 200
        assert (await c.post('/api/inventory/reset', params={'sku': sku})).status_code == 200
        assert (await c.post('/api/search')).status_code == 405  # everything else stays read-only
    off = await create_app({**NW_ENV, 'INVENTORY_SIMULATION': 'off'})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off['app']), base_url='http://test') as c:
        assert (await c.post('/api/inventory/reset', params={'sku': 'NW-100002'})).status_code == 405


async def test_masters_availability_is_for_verified_buyers_only(http):
    for persona in ('public', 'pending'):
        r = await http.get('/api/availability', params={'sku': 'MP-100001'}, headers={'x-demo-persona': persona})
        assert r.status_code == 200 and r.json()['gated'] is True and 'promise' not in r.json()
        d = (await http.get('/api/delivery', params={'sku': 'MP-100001'}, headers={'x-demo-persona': persona})).json()
        assert d['items'] == {}
    buyer = (await http.get('/api/availability', params={'sku': 'MP-100001'}, headers={'x-demo-persona': 'riverbend'})).json()
    assert buyer['promise']['pickupLabel'] is None and {b['locationId'] for b in buyer['breakdown']} == {'CMH', 'RNO'}


async def test_simulation_off_by_default_with_real_identities():
    from tests.test_assessment_items import _Jwks
    oidc = {**NW_ENV, 'AUTH_MODE': 'oidc', 'OIDC_ISSUER': 'https://idp.example', 'OIDC_AUDIENCE': 'catalog-api'}
    off = await create_app(oidc, jwks_client=_Jwks())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off['app']), base_url='http://test') as c:
        assert (await c.post('/api/inventory/reset', params={'sku': 'NW-100002'})).status_code == 405
        assert 'breakdown' not in (await c.get('/api/availability', params={'sku': 'NW-100002'})).json()
    on = await create_app({**oidc, 'INVENTORY_SIMULATION': 'on'}, jwks_client=_Jwks())
    assert on['svc'].status['atp']['simulation'] is True


async def test_capacity_documents_expire_and_validate(northwind):
    from catalog_demo.schema import build_capacity_json_schema
    svc = await create_catalog_service(northwind, NW_ENV)
    a = AtpService(northwind, svc.engine, clock=lambda: MON_10AM)
    sku = _sku_with(northwind, lambda L: L['BOU']['atp'] > 0)
    assert (await a.reserve(sku, 'BOU', 1))['ok']
    cap = (await svc.engine.get_capacity(['BOU:2026-12-14']))['BOU:2026-12-14']
    assert cap['schemaVersion'] == 1 and cap['used'] == 1 and cap['date'] == '2026-12-14'
    # Expires two days after the store-local day ends (Dec 15 00:00 Denver + 2 days = Dec 17 07:00 UTC).
    assert cap['expiresAt'].isoformat() == '2026-12-17T07:00:00+00:00'
    v = build_capacity_json_schema(northwind)
    assert set(v['$jsonSchema']['required']) >= {'used', 'limit', 'expiresAt'} and v['$expr'] == {'$lte': ['$used', '$limit']}
    assert all(d['schemaVersion'] == 1 for d in generate_catalog(northwind)['inventory'][:8])


async def test_holds_expire_and_release_exactly_once(northwind):
    svc = await create_catalog_service(northwind, NW_ENV)
    a = AtpService(northwind, svc.engine, clock=lambda: MON_10AM)
    sku = _sku_with(northwind, lambda L: L['BOU']['atp'] == 1)  # reserving the last unit takes Boulder off the pickup list
    start = inventory_for_sku(northwind, sku, 'X')[0]
    r = await a.reserve(sku, 'BOU', 1)
    assert r['ok'] and 'Hold expires at' in r['message'] and 'insertOne' in str(r['operation'])
    hold = (await svc.engine.get_holds(sku))[0]
    assert hold['qty'] == 1 and hold['slotId'] == 'BOU:2026-12-14' and hold['expiresAt'] > hold['createdAt']
    assert 'Boulder' not in (await svc.engine.get_summary(sku))['pickupStores']
    view = await a.availability(sku, resolve_persona(northwind, 'member'))
    assert view['holds'][0]['holds'] == 1 and view['holdMinutes'] == 15
    assert (await a.expire_holds(sku))['ok']
    after = next(b for b in (await a.availability(sku, resolve_persona(northwind, 'member')))['breakdown'] if b['locationId'] == 'BOU')
    assert (after['reserved'], after['atp'], after['slots']['used']) == (start['reserved'], 1, 0)  # units and slot are back
    assert 'Boulder' in (await svc.engine.get_summary(sku))['pickupStores']  # and so is the search summary
    assert await a.release(hold) is False  # a redelivered event changes nothing
    assert next(b for b in (await a.availability(sku, resolve_persona(northwind, 'member')))['breakdown']
                if b['locationId'] == 'BOU')['reserved'] == start['reserved']


async def test_reset_clears_holds_without_releasing(northwind):
    svc = await create_catalog_service(northwind, NW_ENV)
    a = AtpService(northwind, svc.engine, clock=lambda: MON_10AM)
    sku = _sku_with(northwind, lambda L: L['DEN']['atp'] > 1)
    await a.reserve(sku, 'DEN', 1)
    await a.reset(sku)
    assert await svc.engine.get_holds(sku) == []
    den = next(d for d in (await svc.engine.get_inventory([sku]))['items'] if d['locationId'] == 'DEN')
    assert den['reserved'] == inventory_for_sku(northwind, sku, 'X')[1]['reserved']  # generated value, not released on top


async def test_change_stream_handlers(northwind):
    from catalog_demo.watchers import ChangeStreamWatcher, expired_hold_from_event, sku_from_inventory_event
    assert sku_from_inventory_event({'documentKey': {'_id': 'BOU:NW-100002'}}) == 'NW-100002'
    assert expired_hold_from_event({'fullDocumentBeforeChange': {'_id': 'h', 'released': 'reset'}}) is None
    assert expired_hold_from_event({'operationType': 'delete'}) is None
    svc = await create_catalog_service(northwind, NW_ENV)
    a = AtpService(northwind, svc.engine, clock=lambda: MON_10AM)
    w = ChangeStreamWatcher(a, svc.engine, log=lambda m: None)
    a.change_streams = True  # as if the streams were running: requests no longer sync the summary themselves
    sku = _sku_with(northwind, lambda L: L['DEN']['atp'] > 0 and L['BOU']['atp'] == 0)
    n = next(d for d in (await svc.engine.get_inventory([sku]))['items'] if d['locationId'] == 'DEN')['atp']
    r = await a.reserve(sku, 'DEN', n)
    assert r['search']['changed'] is None and 'change stream' in r['search']['note']
    assert 'Denver' in (await svc.engine.get_summary(sku))['pickupStores']  # not yet: the stream does it
    await w._on_inventory({'operationType': 'update', 'documentKey': {'_id': f'DEN:{sku}'}})
    assert 'Denver' not in (await svc.engine.get_summary(sku))['pickupStores'] and w.stats['summariesRewritten'] == 1
    hold = (await svc.engine.get_holds(sku))[0]
    await svc.engine.clear_holds(sku)  # stand-in for the TTL delete
    await w._on_hold_deleted({'operationType': 'delete', 'fullDocumentBeforeChange': hold})
    await w._on_hold_deleted({'operationType': 'delete', 'fullDocumentBeforeChange': hold})  # redelivery
    assert w.stats['holdsReleased'] == 1
    await w._on_inventory({'operationType': 'update', 'documentKey': {'_id': f'DEN:{sku}'}})
    assert 'Denver' in (await svc.engine.get_summary(sku))['pickupStores']


def test_synced_products_keep_stock(masters):
    from catalog_demo.atp import stock_for_synced
    g = generate_catalog(masters, count=20)
    known, new = dict(g['products'][0]), {**g['products'][1], '_id': 'MP-199999', 'sku': 'MP-199999', 'productId': 'MPP-99999'}
    known.pop('availability', None)  # a whole-document replace from SAP carries no summary
    existing = [d for d in g['inventory'] if d['sku'] == known['sku']]
    created = stock_for_synced(masters, [known, new], existing)
    assert known['availability'] == availability_summary(masters, existing)  # summary restored from live stock
    assert {d['_id'] for d in created} == {'CMH:MP-199999', 'RNO:MP-199999'}  # new SKU gets starting inventory
    assert new['availability'] == availability_summary(masters, created)


async def test_list_views_use_atp_and_respect_gating(masters, northwind):
    svc = await create_catalog_service(masters, {**NW_ENV, 'PROFILE': 'masters-pharma'})
    a = AtpService(masters, svc.engine)
    skus = [p['sku'] for p in generate_catalog(masters, count=10)['products']]
    assert await a.stock(skus, resolve_persona(masters, 'public')) == {}
    assert await a.stock(skus, resolve_persona(masters, 'pending')) == {}
    buyer = await a.stock(skus, resolve_persona(masters, 'riverbend'))
    for sku in skus:
        total = sum(d['atp'] for d in inventory_for_sku(masters, sku, 'X'))
        assert buyer[sku]['atp'] == total and buyer[sku]['promisable'] == (total > 0)
    nsvc = await create_catalog_service(northwind, NW_ENV)
    guest = await AtpService(northwind, nsvc.engine).stock(['NW-100002'], resolve_persona(northwind, 'public'))
    assert set(guest['NW-100002']) == {'band', 'promisable'}  # Northwind guests see bands, not counts


async def test_reorder_list_shows_atp(ux):
    r = await ux.reorder(persona='riverbend')
    assert r['available'] and all('stock' in p and 'atp' in p['stock'] for p in r['items'])
