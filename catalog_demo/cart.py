"""
Shopping cart and checkout on top of available to promise (atp.py).

    add to cart  = reserve: stock (reserved +qty), a hold that expires, a pickup slot (if any) and the cart line,
                   in ONE transaction. Stock is held, not sold.
    change qty   = adjust stock, hold and slot by the difference, in one transaction (refused → nothing changes).
    remove       = release now: the same exactly-once marker the change stream uses, so the TTL/stream path
                   can't release the units a second time.
    checkout     = one transaction: every hold must still be valid; each line's held units become a sale
                   (on hand −qty, reserved −qty); an order is written; the cart is deleted. All or nothing.

A hold that expires while it sits in the cart is deleted by the TTL index and released by the change stream
(watchers.py); the cart line then shows "hold expired" and checkout refuses it.
Carts belong to an account (`cart:<accountId>`) when the persona is entitled to account prices, or, where the profile
allows guest checkout, to a browser (`cart:guest:<token>`) that pays the public list price.
"""
from __future__ import annotations

import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from . import audit
from .access import can_see_account_fields
from .atp import RESERVATIONS_COLLECTION, day_word, location_by_id, locations, pickup_window, ship_label, ship_window, slots_of

CART_COLLECTION = 'carts'
ORDERS_COLLECTION = 'orders'


def ordering(profile: dict) -> dict:
    return profile.get('ordering') or {}


def cart_enabled(profile: dict) -> bool:
    return bool(ordering(profile).get('enabled') and locations(profile))


def max_lines(profile: dict) -> int:
    return int(ordering(profile).get('maxLines') or 20)


def owner_id(profile: dict, persona: dict) -> str | None:
    """Who owns the cart and its orders: the account (entitled personas), else a guest browser token (if allowed)."""
    if persona.get('accountId') and can_see_account_fields(profile, persona):
        return persona['accountId']
    if ordering(profile).get('guestCheckout') and persona.get('cartToken'):
        return f"guest:{persona['cartToken']}"
    return None


def cart_id_for(profile: dict, persona: dict) -> str:
    return f'cart:{owner_id(profile, persona)}'


def list_price_field(profile: dict) -> str | None:
    lp = (profile.get('pricing') or {}).get('listPrice')
    return (lp or {}).get('field', 'listPrice') if lp else None


QUICK_LINE = re.compile(r'^\s*([A-Za-z0-9-]+)\s*(?:[,;\t ]\s*(\d+))?\s*$')


def parse_quick_order(text: str, limit: int = 50) -> list[dict]:
    """'99412-0001-01, 12' / 'MP-100001 3' / 'MP-100001' (qty 1), one item per line; blank lines ignored."""
    out = []
    for raw in (text or '').splitlines():
        if not raw.strip():
            continue
        m = QUICK_LINE.match(raw)
        out.append({'input': raw.strip(), 'id': m.group(1), 'qty': int(m.group(2) or 1)} if m else {'input': raw.strip(), 'error': 'not "identifier, quantity"'})
        if len(out) == limit:
            break
    return out


def _recompute_atp() -> dict:
    return {'$set': {'atp': {'$cond': ['$onlineEnabled',
                                       {'$max': [0, {'$subtract': ['$onHand', {'$add': ['$reserved', '$safetyStock']}]}]}, 0]}}}


def adjust_update(delta: int) -> tuple[dict, list[dict]]:
    """Change a hold by `delta` units. More units need ATP to cover the difference; fewer units always fit."""
    flt = {'atp': {'$gte': delta}} if delta > 0 else {'reserved': {'$gte': -delta}}
    return flt, [{'$set': {'reserved': {'$add': ['$reserved', delta]}, 'updatedAt': '$$NOW'}}, _recompute_atp()]


def checkout_update(qty: int) -> tuple[dict, list[dict]]:
    """Turn held units into a sale: they leave the shelf (on hand) and the reservation together, so ATP is unchanged."""
    return ({'reserved': {'$gte': qty}, 'onHand': {'$gte': qty}},
            [{'$set': {'onHand': {'$subtract': ['$onHand', qty]}, 'reserved': {'$subtract': ['$reserved', qty]},
                       'updatedAt': '$$NOW'}}, _recompute_atp()])


def slot_adjust(slot_id: str, limit: int, delta: int) -> tuple[dict, dict]:
    flt = {'_id': slot_id, 'used': {'$lte': limit - delta}} if delta > 0 else {'_id': slot_id, 'used': {'$gte': -delta}}
    return flt, {'$inc': {'used': delta}}


def choose_location(profile: dict, inv: list[dict], mode: str, qty: int, persona: dict, now: datetime,
                    capacity: dict, location_id: str | None = None) -> tuple[dict | None, str | None]:
    """Where a cart line is fulfilled from. Pickup: the shopper's store (or the one asked for), if it can promise the
    quantity today or tomorrow. Delivery: the ship-from location with enough ATP and the earliest arrival."""
    by_loc = {d['locationId']: d for d in inv}
    if mode == 'pickup':
        loc = location_by_id(profile, location_id or persona.get('homeStore') or '')
        if not loc or not loc.get('pickup'):
            return None, 'no pickup store for this shopper'
        d = by_loc.get(loc['id'])
        if not d or d['atp'] < qty:
            return None, f"{loc['name']} can't promise {qty} for pickup"
        if pickup_window(loc, d, now, capacity)['when'] is None:
            return None, f"{loc['name']} can't promise pickup"
        return loc, None
    cands = [loc for loc in locations(profile)
             if loc.get('shipFrom') and by_loc.get(loc['id'], {}).get('atp', 0) >= qty and (not location_id or loc['id'] == location_id)]
    if not cands:
        return None, f'no location can ship {qty}'
    cands.sort(key=lambda loc: (ship_window(loc, now)['earliest'], loc.get('type') != 'warehouse', loc['id']))
    return cands[0], None


def line_promise(profile: dict, line: dict, now: datetime) -> str:
    """What this line promises. A pickup line already owns its day's slot, so its day comes from the line, not from
    today's remaining capacity (which its own reservation may have used up)."""
    loc = location_by_id(profile, line['locationId'])
    if not loc:
        return line['locationId']
    if line['mode'] == 'pickup':
        day = line.get('pickupDate')
        return f"Pickup {day_word(datetime.fromisoformat(day).date(), now.date()) if day else 'when ready'} at {loc['name']}"
    w = ship_window(loc, now, ship_label(profile))
    return f"{w['label']} (from {loc['name']})"


def order_id(profile: dict, now: datetime) -> str:
    prefix = ordering(profile).get('orderPrefix') or profile['id'][:2].upper()
    return f"{prefix}-{now:%y%m%d}-{secrets.token_hex(3).upper()}"


class CartService:
    def __init__(self, profile: dict, engine, atp, clock=None):
        self.profile, self.engine, self.atp = profile, engine, atp
        self._clock = clock

    @property
    def enabled(self) -> bool:
        return cart_enabled(self.profile)

    def _utcnow(self) -> datetime:
        return (self._clock() if self._clock else datetime.now(timezone.utc)).astimezone(timezone.utc)

    def allowed(self, persona: dict) -> bool:
        return owner_id(self.profile, persona) is not None

    def _denied(self) -> dict:
        o = ordering(self.profile)
        return {'ok': False, 'reason': 'account', 'message': o.get('disabledReason') or 'Sign in with an entitled account to buy.'}

    def _cart_base(self, persona: dict, now: datetime) -> dict:
        return {'_id': cart_id_for(self.profile, persona), 'schemaVersion': 1, 'retailerId': self.profile['id'],
                'accountId': owner_id(self.profile, persona), 'personaId': persona['id'], 'createdAt': now}

    def _cart_expiry(self, now: datetime) -> datetime:
        return now + timedelta(hours=int(ordering(self.profile).get('cartTtlHours') or 24))

    async def _prices(self, persona: dict, skus: list[str]) -> dict:
        """Price per SKU: the account's offer for entitled personas (audited), else the public list price. The list price
        is kept alongside, so the cart can show what a member saves."""
        if not skus:
            return {}
        lp = list_price_field(self.profile)
        listed = {p['sku']: p.get(lp) for p in await self.engine.by_skus(skus)} if lp else {}
        cur = self.profile['catalog'].get('currency')
        if persona.get('accountId') and can_see_account_fields(self.profile, persona):
            offers = await self.engine.get_offers(persona['accountId'], skus)
            if offers:
                audit.record_account_fields(persona, list(offers))
            return {s: {'price': o.get('price'), 'currency': o.get('currency') or cur, 'listPrice': listed.get(s)} for s, o in offers.items()}
        return {s: {'price': v, 'currency': cur, 'listPrice': v} for s, v in listed.items() if v is not None}

    # ------------------------------------ read ------------------------------------

    async def get(self, persona: dict) -> dict:
        if not self.allowed(persona):
            return {**self._denied(), 'lines': [], 'count': 0}
        doc = await self.engine.get_cart(cart_id_for(self.profile, persona))
        lines = (doc or {}).get('items') or []
        now = self._utcnow()
        holds = await self.engine.get_holds_by_ids([x['holdId'] for x in lines])
        skus = list(dict.fromkeys(x['sku'] for x in lines))
        prices = await self._prices(persona, skus)
        local = self.atp.now()
        out, total, currency = [], 0.0, None
        for x in lines:
            h = holds.get(x['holdId'])
            exp = h and (h['expiresAt'] if h['expiresAt'].tzinfo else h['expiresAt'].replace(tzinfo=timezone.utc))
            active = bool(h) and exp > now
            o = prices.get(x['sku']) or {}
            price = o.get('price')
            currency = currency or o.get('currency')
            line_total = round(price * x['qty'], 2) if price is not None else None
            list_total = round(o['listPrice'] * x['qty'], 2) if o.get('listPrice') is not None else None
            total += line_total or 0
            out.append({**x, 'hold': 'active' if active else 'expired', 'holdExpiresAt': exp.isoformat() if exp else None,
                        'expiresInSeconds': int((exp - now).total_seconds()) if active else 0,
                        'unitPrice': price, 'currency': o.get('currency'), 'lineTotal': line_total,
                        'listPrice': o.get('listPrice'), 'savings': round(list_total - line_total, 2) if list_total and line_total is not None and list_total > line_total else 0,
                        'promise': line_promise(self.profile, x, local)})
        expired = [x['lineId'] for x in out if x['hold'] == 'expired']
        return {'ok': True, 'cartId': cart_id_for(self.profile, persona), 'lines': out, 'count': sum(x['qty'] for x in out),
                'total': round(total, 2), 'savings': round(sum(x['savings'] for x in out), 2), 'guest': owner_id(self.profile, persona).startswith('guest:'), 'currency': currency or self.profile['catalog'].get('currency'),
                'canCheckout': bool(out) and not expired, 'expiredLines': expired, 'holdMinutes': self.atp.hold_minutes(),
                'maxLines': max_lines(self.profile),
                'debug': {'collection': CART_COLLECTION, 'document': doc,
                          'holds': {'collection': RESERVATIONS_COLLECTION, 'find': {'_id': {'$in': [x['holdId'] for x in lines]}}}}}

    async def orders(self, persona: dict, limit: int = 5) -> dict:
        if not self.allowed(persona):
            return {**self._denied(), 'items': []}
        return {'ok': True, 'items': await self.engine.get_orders(owner_id(self.profile, persona), limit)}

    # ------------------------------------ writes ------------------------------------

    async def add(self, persona: dict, sku: str, qty: int = 1, mode: str = 'ship', location_id: str | None = None) -> dict:
        if not self.allowed(persona):
            return self._denied()
        if qty < 1 or mode not in ('pickup', 'ship'):
            return {'ok': False, 'reason': 'input', 'message': 'Choose a quantity of at least 1 and pickup or delivery.'}
        products = await self.engine.by_skus([sku])
        if not products:
            return {'ok': False, 'reason': 'input', 'message': f'Unknown SKU {sku}.'}
        p = products[0]
        inv = (await self.engine.get_inventory([sku]))['items']
        local = self.atp.now()
        capacity = await self.atp._capacity_today(local)
        loc, why = choose_location(self.profile, inv, mode, qty, persona, local, capacity, location_id)
        if not loc:
            return {'ok': False, 'reason': 'stock', 'message': f"Could not add {qty} × {p.get('title') or p.get('name') or sku}: {why}."}
        now = self._utcnow()
        slot, day = (await self.atp.pickup_slot(loc, next((d for d in inv if d['locationId'] == loc['id']), None), local)
                     if mode == 'pickup' else (None, None))
        line_id = uuid.uuid4().hex[:12]
        hold = {**self.atp._hold(sku, loc['id'], qty, slot), 'cartId': cart_id_for(self.profile, persona), 'lineId': line_id}
        line = {'lineId': line_id, 'sku': sku, 'productId': p['productId'], 'title': p.get('title') or p.get('name'),
                'category': p.get('category'), 'qty': qty, 'mode': mode, 'locationId': loc['id'], 'locationName': loc['name'],
                'holdId': hold['_id'], 'slotId': slot['_id'] if slot else None, 'slotLimit': slot['limit'] if slot else None,
                'pickupDate': day.isoformat() if day else None, 'addedAt': now}
        cart = {'_id': cart_id_for(self.profile, persona), 'line': line, 'maxItems': max_lines(self.profile),
                'base': self._cart_base(persona, now), 'expiresAt': self._cart_expiry(now)}
        r = await self.engine.reserve(sku, loc['id'], qty, slot, hold, cart=cart)
        if not r.get('doc'):
            why = {'stock': 'no longer available — another order got there first',
                   'capacity': f"{slots_of(day, local.date())} pickup slots are full",
                   'cartFull': f'the cart already has {max_lines(self.profile)} lines'}[r['failed']]
            return {'ok': False, 'reason': r['failed'], 'message': f"Could not add {qty} × {line['title']}: {why}."}
        where = (f"pickup {day_word(day, local.date())} at {loc['name']}" if mode == 'pickup'
                 else f"{ship_label(self.profile).lower()} from {loc['name']}")
        return {'ok': True, 'lineId': line_id,
                'message': (f"Added {qty} × {line['title']} ({where}). {qty} unit(s) held for {self.atp.hold_minutes()} min; "
                            f"ATP at {loc['name']} now {r['doc']['atp']}."),
                'atp': r['doc']['atp'], 'operation': r['operation'], 'search': await self.atp._after_write(sku)}

    async def _line(self, persona: dict, line_id: str) -> tuple[dict | None, dict | None]:
        doc = await self.engine.get_cart(cart_id_for(self.profile, persona))
        return doc, next((x for x in (doc or {}).get('items') or [] if x['lineId'] == line_id), None)

    async def update(self, persona: dict, line_id: str, qty: int) -> dict:
        if not self.allowed(persona):
            return self._denied()
        if qty < 1:
            return await self.remove(persona, line_id)
        _, line = await self._line(persona, line_id)
        if not line:
            return {'ok': False, 'reason': 'input', 'message': 'That cart line no longer exists.'}
        delta = qty - line['qty']
        if delta == 0:
            return {'ok': True, 'message': 'Quantity unchanged.'}
        expires = self._utcnow() + timedelta(minutes=self.atp.hold_minutes())
        r = await self.engine.cart_adjust(cart_id_for(self.profile, persona), line, delta, expires)
        if not r.get('ok'):
            day = datetime.fromisoformat(line['pickupDate']).date() if line.get('pickupDate') else None
            why = {'stock': f"only {line['qty']} could be held at {line['locationName']}",
                   'capacity': f"{slots_of(day, self.atp.now().date())} pickup slots are full",
                   'expired': 'its hold has expired — remove it and add it again'}[r['failed']]
            return {'ok': False, 'reason': r['failed'], 'message': f"Could not change {line['title']} to {qty}: {why}."}
        return {'ok': True, 'message': (f"{line['title']}: {line['qty']} → {qty}. {'Held' if delta > 0 else 'Released'} {abs(delta)} unit(s) "
                                        f"at {line['locationName']}; the hold now runs {self.atp.hold_minutes()} min again."),
                'operation': r['operation'], 'search': await self.atp._after_write(line['sku'])}

    async def remove(self, persona: dict, line_id: str) -> dict:
        if not self.allowed(persona):
            return self._denied()
        _, line = await self._line(persona, line_id)
        if not line:
            return {'ok': False, 'reason': 'input', 'message': 'That cart line no longer exists.'}
        r = await self.engine.cart_remove(cart_id_for(self.profile, persona), line)
        msg = (f"Removed {line['title']}. " + (f"{line['qty']} unit(s) released at {line['locationName']} right away."
                                               if r['released'] else 'Its hold had already expired and been released.'))
        return {'ok': True, 'message': msg, 'released': r['released'], 'operation': r['operation'],
                'search': await self.atp._after_write(line['sku'])}

    async def checkout(self, persona: dict) -> dict:
        if not self.allowed(persona):
            return self._denied()
        cart = await self.get(persona)
        if not cart['lines']:
            return {'ok': False, 'reason': 'empty', 'message': 'The cart is empty.'}
        if cart['expiredLines']:
            titles = ', '.join(x['title'] for x in cart['lines'] if x['hold'] == 'expired')
            return {'ok': False, 'reason': 'expired', 'lineIds': cart['expiredLines'],
                    'message': f'Checkout refused: the hold expired for {titles}. Remove it or add it again; nothing was charged or changed.'}
        now = self._utcnow()
        lines = [{k: x[k] for k in ('lineId', 'sku', 'productId', 'title', 'qty', 'mode', 'locationId', 'locationName', 'holdId',
                                     'unitPrice', 'currency', 'lineTotal', 'promise')} for x in cart['lines']]
        order = {'_id': order_id(self.profile, self.atp.now()), 'schemaVersion': 1, 'retailerId': self.profile['id'],
                 'accountId': owner_id(self.profile, persona), 'personaId': persona['id'], 'status': 'confirmed', 'lines': lines,
                 'totals': {'units': sum(x['qty'] for x in lines), 'amount': cart['total'], 'currency': cart['currency']},
                 'placedAt': now}
        r = await self.engine.checkout(cart_id_for(self.profile, persona), cart['lines'], order, now)
        if not r.get('ok'):
            line = next((x for x in cart['lines'] if x['lineId'] == r.get('lineId')), {})
            why = {'expired': 'its hold expired a moment ago', 'stock': 'the held units are no longer there'}[r['failed']]
            return {'ok': False, 'reason': r['failed'], 'lineIds': [r.get('lineId')],
                    'message': f"Checkout refused for {line.get('title', 'a line')}: {why}. Nothing was changed: no order, no stock movement."}
        for sku in dict.fromkeys(x['sku'] for x in lines):
            await self.atp._after_write(sku)
        return {'ok': True, 'order': order,
                'message': (f"Order {order['_id']} placed: {order['totals']['units']} unit(s). Held units became sales, "
                            'the order was written and the cart deleted — in one transaction.'),
                'operation': r['operation']}


    # ------------------------------------ quick order ------------------------------------

    async def quick_add(self, persona: dict, text: str, resolve) -> dict:
        """Wholesale quick order: paste "identifier, quantity" lines. Identifiers (NDC, SKU, SAP number) are resolved with
        exact lookups, availability is checked for all lines in ONE indexed $in query, then each available line is added
        (each its own reservation transaction). Per-line results say what was held and what wasn't."""
        if not self.allowed(persona):
            return self._denied()
        cfg = ordering(self.profile).get('quickOrder') or {}
        lines = parse_quick_order(text, int(cfg.get('maxLines') or 50))
        if not lines:
            return {'ok': False, 'reason': 'input', 'message': 'Paste at least one line: identifier, quantity.'}
        for x in lines:
            if 'error' in x:
                continue
            found = (await self.engine.find_by_identifier(resolve(x['id'])))['items']
            if not found:
                x['error'] = 'no active product with this identifier'
            else:
                x.update(sku=found[0]['sku'], title=found[0].get('title') or found[0].get('name'))
        skus = list(dict.fromkeys(x['sku'] for x in lines if 'sku' in x))
        atp: dict[str, int] = {}
        for d in (await self.engine.get_inventory(skus))['items'] if skus else []:
            if (location_by_id(self.profile, d['locationId']) or {}).get('shipFrom'):
                atp[d['sku']] = max(atp.get(d['sku'], 0), d['atp'])  # one location must cover the line
        added = 0
        for x in lines:
            if 'error' in x:
                x['ok'] = False
                continue
            if atp.get(x['sku'], 0) < x['qty']:
                x.update(ok=False, error=f"only {atp.get(x['sku'], 0)} can be promised from one location")
                continue
            r = await self.add(persona, x['sku'], x['qty'], 'ship')
            x.update(ok=r['ok'], message=r['message'])
            added += r['ok']
        return {'ok': added > 0, 'reason': None if added else 'stock', 'lines': lines, 'added': added,
                'message': f'{added} of {len(lines)} line(s) added and held; the others are listed with the reason.',
                'debug': {'availabilityCheck': {'collection': 'inventory', 'find': {'sku': {'$in': skus}}}}}


CART_PATHS = {'/api/cart/add', '/api/cart/update', '/api/cart/remove', '/api/cart/checkout', '/api/cart/quick'}
