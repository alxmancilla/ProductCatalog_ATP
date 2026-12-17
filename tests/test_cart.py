import asyncio
import re
import copy
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from catalog_demo.access import resolve_persona
from catalog_demo.atp import AtpService, inventory_for_sku
from catalog_demo.cart import CartService, adjust_update, checkout_update
from catalog_demo.catalog import create_catalog_service
from catalog_demo.generate import generate_catalog
from catalog_demo.schema import build_cart_json_schema, build_orders_json_schema
from catalog_demo.server import create_app

NW_ENV = {'DATA_MODE': 'mock', 'EMBEDDING_PROVIDER': 'local', 'PROFILE': 'northwind-outdoor'}
MP_ENV = {'DATA_MODE': 'mock', 'EMBEDDING_PROVIDER': 'local', 'PROFILE': 'masters-pharma'}
MON_10AM = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo('America/Denver'))


async def _setup(profile, env, clock=MON_10AM):
    svc = await create_catalog_service(profile, env)
    atp = AtpService(profile, svc.engine, clock=lambda: clock)
    return svc, atp, CartService(profile, svc.engine, atp)


def _skus_with(profile, pred, n=1):
    out = []
    for p in generate_catalog(profile)['products']:
        if pred({d['locationId']: d for d in inventory_for_sku(profile, p['sku'], p['productId'])}):
            out.append(p['sku'])
            if len(out) == n:
                return out
    raise AssertionError('not enough SKUs match')


async def _inv(svc, sku, loc):
    return next(d for d in (await svc.engine.get_inventory([sku]))['items'] if d['locationId'] == loc)


def test_update_pipelines():
    assert adjust_update(2)[0] == {'atp': {'$gte': 2}} and adjust_update(-2)[0] == {'reserved': {'$gte': 2}}
    flt, upd = checkout_update(3)
    assert flt == {'reserved': {'$gte': 3}, 'onHand': {'$gte': 3}}
    assert upd[0]['$set']['onHand'] == {'$subtract': ['$onHand', 3]} and upd[0]['$set']['reserved'] == {'$subtract': ['$reserved', 3]}


def test_validators_bound_the_cart(northwind, masters):
    assert build_cart_json_schema(northwind)['$jsonSchema']['properties']['items']['maxItems'] == 20
    assert build_cart_json_schema(masters)['$jsonSchema']['properties']['items']['maxItems'] == 50
    assert build_orders_json_schema(masters)['$jsonSchema']['properties']['lines']['minItems'] == 1


async def test_add_holds_stock_and_shows_in_cart(northwind):
    svc, atp, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    [sku] = _skus_with(northwind, lambda L: L['SLC']['atp'] >= 3)
    before = await _inv(svc, sku, 'SLC')
    r = await cart.add(member, sku, 2, 'ship')
    assert r['ok'] and 'transaction' in r['operation'] and any('carts' in str(op) for op in r['operation']['transaction'])
    loc = r['message'].split('from ')[1].split(')')[0]
    assert loc  # the earliest-arriving location with enough ATP
    c = await cart.get(member)
    [line] = c['lines']
    assert line['qty'] == 2 and line['hold'] == 'active' and line['expiresInSeconds'] > 0 and line['unitPrice'] > 0
    assert c['total'] == line['lineTotal'] == round(line['unitPrice'] * 2, 2) and c['canCheckout']
    after = await _inv(svc, sku, line['locationId'])
    if line['locationId'] == 'SLC':
        assert after['reserved'] == before['reserved'] + 2 and after['atp'] == before['atp'] - 2
    hold = (await svc.engine.get_holds_by_ids([line['holdId']]))[line['holdId']]
    assert hold['cartId'] == 'cart:MEM-2001' and hold['qty'] == 2


async def test_only_entitled_accounts_can_buy(northwind, masters):
    _, _, cart = await _setup(northwind, NW_ENV)
    r = await cart.add(resolve_persona(northwind, 'public'), 'NW-100002', 1, 'ship')
    assert not r['ok'] and r['reason'] == 'account'
    _, _, mcart = await _setup(masters, MP_ENV)
    assert (await mcart.add(resolve_persona(masters, 'pending'), 'MP-100001', 1, 'ship'))['reason'] == 'account'
    assert (await mcart.get(resolve_persona(masters, 'public')))['ok'] is False


async def test_refused_add_changes_nothing(northwind):
    svc, _, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    [sku] = _skus_with(northwind, lambda L: L['SLC']['atp'] > 0)
    total_atp = sum(d['atp'] for d in (await svc.engine.get_inventory([sku]))['items'])
    r = await cart.add(member, sku, total_atp + 1, 'ship')
    assert not r['ok'] and r['reason'] == 'stock'
    assert (await cart.get(member))['lines'] == []
    assert sum(d['atp'] for d in (await svc.engine.get_inventory([sku]))['items']) == total_atp


async def test_change_quantity_reserves_or_releases_the_difference(northwind):
    svc, _, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    [sku] = _skus_with(northwind, lambda L: L['SLC']['atp'] >= 4 and all(L[x]['atp'] == 0 for x in ('BOU', 'DEN')))
    start = await _inv(svc, sku, 'SLC')
    line_id = (await cart.add(member, sku, 1, 'ship'))['lineId']
    assert (await cart.update(member, line_id, 3))['ok']
    assert (await _inv(svc, sku, 'SLC'))['reserved'] == start['reserved'] + 3
    too_many = await cart.update(member, line_id, start['atp'] + 1)
    assert not too_many['ok'] and too_many['reason'] == 'stock'
    assert (await _inv(svc, sku, 'SLC'))['reserved'] == start['reserved'] + 3  # refused: unchanged
    assert (await cart.update(member, line_id, 1))['ok']
    assert (await _inv(svc, sku, 'SLC'))['reserved'] == start['reserved'] + 1
    c = await cart.get(member)
    assert c['lines'][0]['qty'] == 1
    hold = (await svc.engine.get_holds_by_ids([c['lines'][0]['holdId']]))[c['lines'][0]['holdId']]
    assert hold['qty'] == 1


async def test_remove_releases_now_and_exactly_once(northwind):
    svc, atp, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    [sku] = _skus_with(northwind, lambda L: L['SLC']['atp'] >= 2 and all(L[x]['atp'] == 0 for x in ('BOU', 'DEN')))
    start = await _inv(svc, sku, 'SLC')
    line_id = (await cart.add(member, sku, 2, 'ship'))['lineId']
    hold = (await svc.engine.get_holds((sku)))[0]
    r = await cart.remove(member, line_id)
    assert r['ok'] and r['released'] and (await cart.get(member))['lines'] == []
    assert (await _inv(svc, sku, 'SLC'))['reserved'] == start['reserved']
    assert await atp.release(hold) is False  # the change stream's later release is a no-op
    assert (await _inv(svc, sku, 'SLC'))['reserved'] == start['reserved']


async def test_checkout_turns_holds_into_sales_in_one_step(northwind):
    svc, atp, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    a, b = _skus_with(northwind, lambda L: L['SLC']['atp'] >= 2 and all(L[x]['atp'] == 0 for x in ('BOU', 'DEN')), n=2)
    before = {s: await _inv(svc, s, 'SLC') for s in (a, b)}
    await cart.add(member, a, 2, 'ship')
    await cart.add(member, b, 1, 'ship')
    holds = [h for s in (a, b) for h in await svc.engine.get_holds(s)]
    r = await cart.checkout(member)
    assert r['ok'] and r['order']['totals']['units'] == 3 and r['order']['_id'].startswith('NW-')
    for s, qty in ((a, 2), (b, 1)):
        d = await _inv(svc, s, 'SLC')
        assert d['onHand'] == before[s]['onHand'] - qty and d['reserved'] == before[s]['reserved']
        assert d['atp'] == before[s]['atp'] - qty
        assert await svc.engine.get_holds(s) == []
    assert (await cart.get(member))['lines'] == []
    assert [o['_id'] for o in (await cart.orders(member))['items']] == [r['order']['_id']]
    for h in holds:  # consumed, not released: the expiry path can't give sold units back
        assert await atp.release(h) is False
    assert (await _inv(svc, a, 'SLC'))['onHand'] == before[a]['onHand'] - 2


async def test_checkout_with_an_expired_hold_changes_nothing(northwind):
    svc, atp, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    a, b = _skus_with(northwind, lambda L: L['SLC']['atp'] >= 1 and all(L[x]['atp'] == 0 for x in ('BOU', 'DEN')), n=2)
    await cart.add(member, a, 1, 'ship')
    await cart.add(member, b, 1, 'ship')
    held_b = await _inv(svc, b, 'SLC')
    await atp.expire_holds(a)  # a's hold expires (mock: released immediately)
    c = await cart.get(member)
    assert not c['canCheckout'] and [x['hold'] for x in c['lines']] == ['expired', 'active']
    r = await cart.checkout(member)
    assert not r['ok'] and r['reason'] == 'expired'
    assert await _inv(svc, b, 'SLC') == held_b  # the other line wasn't sold
    assert (await cart.orders(member))['items'] == []
    assert (await cart.remove(member, c['lines'][0]['lineId']))['released'] is False  # already released by expiry
    assert (await cart.checkout(member))['ok']


async def test_pickup_lines_take_the_promised_days_slot(northwind):
    svc, _, cart = await _setup(northwind, NW_ENV)
    member = resolve_persona(northwind, 'member')
    limit = next(x for x in northwind['fulfillment']['locations'] if x['id'] == 'BOU')['pickupCapacity']
    skus = _skus_with(northwind, lambda L: L['BOU']['atp'] >= 1, n=2 * limit + 1)
    for sku in skus[:limit]:
        r = await cart.add(member, sku, 1, 'pickup')
        assert r['ok'] and 'pickup today at Boulder' in r['message']
    for sku in skus[limit:2 * limit]:  # today is full: promised and booked for tomorrow
        r = await cart.add(member, sku, 1, 'pickup')
        assert r['ok'] and 'pickup tomorrow at Boulder' in r['message']
    full = await cart.add(member, skus[2 * limit], 1, 'pickup')
    assert not full['ok'] and full['reason'] == 'capacity' and "tomorrow's pickup slots are full" in full['message']
    c = await cart.get(member)
    # Each line keeps the day it booked, even though today's capacity is now used up.
    assert [x['promise'] for x in c['lines']] == ['Pickup today at Boulder'] * limit + ['Pickup tomorrow at Boulder'] * limit
    assert {x['slotId'] for x in c['lines'][limit:]} == {'BOU:2026-12-15'}
    assert (await cart.add(member, skus[2 * limit], 1, 'ship'))['ok']  # delivery isn't limited by pickup slots


async def test_cart_is_bounded(northwind):
    profile = copy.deepcopy(northwind)
    profile['ordering']['maxLines'] = 2
    svc, _, cart = await _setup(profile, NW_ENV)
    member = resolve_persona(profile, 'member')
    skus = _skus_with(profile, lambda L: L['SLC']['atp'] >= 1 and all(L[x]['atp'] == 0 for x in ('BOU', 'DEN')), n=3)
    for s in skus[:2]:
        assert (await cart.add(member, s, 1, 'ship'))['ok']
    before = await _inv(svc, skus[2], 'SLC')
    r = await cart.add(member, skus[2], 1, 'ship')
    assert not r['ok'] and r['reason'] == 'cartFull' and await _inv(svc, skus[2], 'SLC') == before


async def test_masters_order_ships_from_the_earliest_dc(masters):
    svc, _, cart = await _setup(masters, MP_ENV, datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo('America/New_York')))
    buyer = resolve_persona(masters, 'riverbend')
    [sku] = _skus_with(masters, lambda L: L['CMH']['atp'] >= 5 and L['RNO']['atp'] >= 5)
    r = await cart.add(buyer, sku, 5, 'ship')
    assert r['ok'] and 'from Columbus DC' in r['message']  # 1–2 days beats Reno's 2–3
    assert not (await cart.add(buyer, sku, 1, 'pickup'))['ok']  # no pickup at a wholesaler
    c = await cart.get(buyer)
    assert c['lines'][0]['promise'].startswith('Delivery — arrives') and c['currency'] == 'USD'
    o = await cart.checkout(buyer)
    assert o['ok'] and o['order']['_id'].startswith('MP-') and o['order']['accountId'] == 'ACCT-1001'
    summit = resolve_persona(masters, 'summit')
    assert (await cart.get(summit))['lines'] == [] and (await cart.orders(summit))['items'] == []  # carts are per account


async def test_http_cart_endpoints():
    bundle = await create_app(NW_ENV)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bundle['app']), base_url='http://test') as c:
        member = {'x-demo-persona': 'member'}
        assert (await c.post('/api/cart/add', params={'sku': 'NW-100002'})).status_code == 403  # guest
        add = await c.post('/api/cart/add', params={'sku': 'NW-100002', 'qty': 1, 'mode': 'ship'}, headers=member)
        assert add.status_code in (200, 409)
        cart = (await c.get('/api/cart', headers=member)).json()
        assert cart['ok'] and cart['debug']['collection'] == 'carts'
        if add.status_code == 200:
            line = cart['lines'][0]['lineId']
            assert (await c.post('/api/cart/update', params={'line': line, 'qty': 0}, headers=member)).status_code == 200
        assert (await c.post('/api/cart/checkout', headers=member)).status_code == 409  # empty cart
        assert (await c.post('/api/orders', headers=member)).status_code == 405
        assert (await c.post('/api/search')).status_code == 405
    off = await create_app({**NW_ENV, 'CART': 'off'})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off['app']), base_url='http://test') as c:
        assert (await c.post('/api/cart/add', params={'sku': 'NW-100002'}, headers={'x-demo-persona': 'member'})).status_code == 405
        assert (await c.get('/api/cart', headers={'x-demo-persona': 'member'})).status_code == 404


def test_concurrent_adds_never_oversell(northwind):
    async def run():
        svc, _, cart = await _setup(northwind, NW_ENV)
        member = resolve_persona(northwind, 'member')
        [sku] = _skus_with(northwind, lambda L: L['DEN']['atp'] >= 1 and all(L[x]['atp'] == 0 for x in ('BOU', 'SLC')))
        n = (await _inv(svc, sku, 'DEN'))['atp']
        results = await asyncio.gather(*(cart.add(member, sku, n, 'ship') for _ in range(3)))
        assert sorted(r['ok'] for r in results) == [False, False, True]
        assert (await _inv(svc, sku, 'DEN'))['atp'] == 0
    asyncio.run(run())


# ------------------------- guest checkout, list prices, NDC, quick order -------------------------

def test_list_price_is_public_and_above_member_price(northwind):
    g = generate_catalog(northwind)
    offers = {o['sku']: o['price'] for o in g['offers']}
    assert 'listPrice' in northwind['visibility']['publicProductFields']
    assert all(p['listPrice'] > offers[p['sku']] for p in g['products'])  # members always save
    from catalog_demo.text import embedding_text
    assert all(str(p['listPrice']) not in embedding_text(northwind, p) for p in g['products'][:20])  # prices never embedded


async def test_guest_checkout_at_list_price(northwind):
    svc, _, cart = await _setup(northwind, NW_ENV)
    guest = {**resolve_persona(northwind, 'public'), 'cartToken': 'a' * 32}
    other = {**resolve_persona(northwind, 'public'), 'cartToken': 'b' * 32}
    [sku] = _skus_with(northwind, lambda L: L['SLC']['atp'] >= 2)
    assert not (await cart.add(resolve_persona(northwind, 'public'), sku, 1, 'ship'))['ok']  # no token, no cart
    assert (await cart.add(guest, sku, 2, 'ship'))['ok']
    c = await cart.get(guest)
    listed = (await svc.engine.by_skus([sku]))[0]['listPrice']
    assert c['guest'] and c['cartId'] == f"cart:guest:{'a' * 32}" and c['lines'][0]['unitPrice'] == listed and c['savings'] == 0
    assert (await cart.get(other))['lines'] == []  # another browser, another cart
    o = await cart.checkout(guest)
    assert o['ok'] and o['order']['accountId'] == f"guest:{'a' * 32}" and o['order']['totals']['amount'] == round(listed * 2, 2)
    member = resolve_persona(northwind, 'member')
    await cart.add(member, sku, 1, 'ship')
    m = await cart.get(member)
    assert m['lines'][0]['unitPrice'] < m['lines'][0]['listPrice'] and m['savings'] > 0


async def test_masters_has_no_guest_checkout(masters):
    _, _, cart = await _setup(masters, MP_ENV)
    guest = {**resolve_persona(masters, 'public'), 'cartToken': 'c' * 32}
    assert (await cart.add(guest, 'MP-100001', 1, 'ship'))['reason'] == 'account'


async def test_ndc_lookup_with_or_without_dashes(svc):
    doc = await svc.engine.raw_document('MP-100018')
    assert re.fullmatch(r'99\d{3}-\d{4}-\d{2}', doc['ndc'])
    for q in (doc['ndc'], doc['ndc'].replace('-', ''), '4100018'):
        r = await svc.search(q=q)
        assert r['kind'] == 'identifier' and [i['sku'] for i in r['items']] == ['MP-100018'] and r['items'][0]['ndc'] == doc['ndc']


def test_ndc_index_is_unique_and_sparse(masters):
    from catalog_demo.pipelines import product_indexes
    ndc = next(i for i in product_indexes(masters) if i['name'] == 'ndc')
    assert ndc['unique'] and ndc['sparse'] and 'partialFilterExpression' not in ndc  # used for equality lookups


def test_parse_quick_order():
    from catalog_demo.cart import parse_quick_order
    lines = parse_quick_order('99412-0001-01, 12\nMP-100001 3\n\nMP-100002\nnot a line at all !')
    assert [(x.get('id'), x.get('qty')) for x in lines[:3]] == [('99412-0001-01', 12), ('MP-100001', 3), ('MP-100002', 1)]
    assert 'error' in lines[3]


async def test_quick_order_adds_what_can_be_held(masters):
    svc, _, cart = await _setup(masters, MP_ENV)
    buyer = resolve_persona(masters, 'riverbend')
    [a, b] = _skus_with(masters, lambda L: L['CMH']['atp'] >= 3, n=2)
    ndc_a = (await svc.engine.raw_document(a))['ndc']
    text = f"{ndc_a}, 3\n{b} 999999\n99999-9999-99, 1\nnonsense line !"
    r = await cart.quick_add(buyer, text, svc.identifier_values)
    res = {x['input']: x for x in r['lines']}
    assert r['ok'] and r['added'] == 1
    assert res[f'{ndc_a}, 3']['ok'] and res[f'{ndc_a}, 3']['sku'] == a
    assert not res[f'{b} 999999']['ok'] and 'can be promised' in res[f'{b} 999999']['error']
    assert 'no active product' in res['99999-9999-99, 1']['error'] and not res['nonsense line !']['ok']
    c = await cart.get(buyer)
    assert [(x['sku'], x['qty']) for x in c['lines']] == [(a, 3)]


async def test_http_guest_cart_token_and_quick_order_gating():
    nw = await create_app(NW_ENV)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=nw['app']), base_url='http://test') as c:
        tok = {'x-cart-token': 'd' * 32}
        assert (await c.post('/api/cart/add', params={'sku': 'NW-100002', 'qty': 1})).status_code == 403  # no token
        assert (await c.post('/api/cart/add', params={'sku': 'NW-100002', 'qty': 1}, headers={'x-cart-token': 'not-hex'})).status_code == 403
        r = await c.post('/api/cart/add', params={'sku': 'NW-100002', 'qty': 1, 'mode': 'ship'}, headers=tok)
        assert r.status_code in (200, 409) and (await c.get('/api/cart', headers=tok)).json()['guest'] is True
        assert (await c.post('/api/cart/quick', params={'text': 'NW-100002, 1'}, headers=tok)).status_code == 404  # B2B only
    mp = await create_app(MP_ENV)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mp['app']), base_url='http://test') as c:
        r = await c.post('/api/cart/quick', params={'text': 'MP-100003, 1'}, headers={'x-demo-persona': 'riverbend'})
        assert r.status_code in (200, 409) and r.json()['lines'][0]['sku'] == 'MP-100003'
        assert (await c.post('/api/cart/quick', params={'text': 'MP-100003, 1'}, headers={'x-cart-token': 'e' * 32})).status_code == 403
