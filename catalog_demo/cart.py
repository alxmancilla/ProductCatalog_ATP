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
Carts belong to an account (`cart:<accountId>`): only personas whose role is entitled to account data can
buy, because only they see prices.
"""
from __future__ import annotations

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


def cart_id_for(persona: dict) -> str:
    return f"cart:{persona['accountId']}"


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
        return bool(persona.get('accountId')) and can_see_account_fields(self.profile, persona)

    def _denied(self) -> dict:
        o = ordering(self.profile)
        return {'ok': False, 'reason': 'account', 'message': o.get('disabledReason') or 'Sign in with an entitled account to buy.'}

    def _cart_base(self, persona: dict, now: datetime) -> dict:
        return {'_id': cart_id_for(persona), 'schemaVersion': 1, 'retailerId': self.profile['id'],
                'accountId': persona['accountId'], 'personaId': persona['id'], 'createdAt': now}

    def _cart_expiry(self, now: datetime) -> datetime:
        return now + timedelta(hours=int(ordering(self.profile).get('cartTtlHours') or 24))

    async def _prices(self, persona: dict, skus: list[str]) -> dict:
        offers = await self.engine.get_offers(persona['accountId'], skus) if skus else {}
        if offers:
            audit.record_account_fields(persona, list(offers))
        return offers

    # ------------------------------------ read ------------------------------------

    async def get(self, persona: dict) -> dict:
        if not self.allowed(persona):
            return {**self._denied(), 'lines': [], 'count': 0}
        doc = await self.engine.get_cart(cart_id_for(persona))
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
            total += line_total or 0
            out.append({**x, 'hold': 'active' if active else 'expired', 'holdExpiresAt': exp.isoformat() if exp else None,
                        'expiresInSeconds': int((exp - now).total_seconds()) if active else 0,
                        'unitPrice': price, 'currency': o.get('currency'), 'lineTotal': line_total,
                        'promise': line_promise(self.profile, x, local)})
        expired = [x['lineId'] for x in out if x['hold'] == 'expired']
        return {'ok': True, 'cartId': cart_id_for(persona), 'lines': out, 'count': sum(x['qty'] for x in out),
                'total': round(total, 2), 'currency': currency or self.profile['catalog'].get('currency'),
                'canCheckout': bool(out) and not expired, 'expiredLines': expired, 'holdMinutes': self.atp.hold_minutes(),
                'maxLines': max_lines(self.profile),
                'debug': {'collection': CART_COLLECTION, 'document': doc,
                          'holds': {'collection': RESERVATIONS_COLLECTION, 'find': {'_id': {'$in': [x['holdId'] for x in lines]}}}}}

    async def orders(self, persona: dict, limit: int = 5) -> dict:
        if not self.allowed(persona):
            return {**self._denied(), 'items': []}
        return {'ok': True, 'items': await self.engine.get_orders(persona['accountId'], limit)}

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
        hold = {**self.atp._hold(sku, loc['id'], qty, slot), 'cartId': cart_id_for(persona), 'lineId': line_id}
        line = {'lineId': line_id, 'sku': sku, 'productId': p['productId'], 'title': p.get('title') or p.get('name'),
                'category': p.get('category'), 'qty': qty, 'mode': mode, 'locationId': loc['id'], 'locationName': loc['name'],
                'holdId': hold['_id'], 'slotId': slot['_id'] if slot else None, 'slotLimit': slot['limit'] if slot else None,
                'pickupDate': day.isoformat() if day else None, 'addedAt': now}
        cart = {'_id': cart_id_for(persona), 'line': line, 'maxItems': max_lines(self.profile),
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
        doc = await self.engine.get_cart(cart_id_for(persona))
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
        r = await self.engine.cart_adjust(cart_id_for(persona), line, delta, expires)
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
        r = await self.engine.cart_remove(cart_id_for(persona), line)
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
                 'accountId': persona['accountId'], 'personaId': persona['id'], 'status': 'confirmed', 'lines': lines,
                 'totals': {'units': sum(x['qty'] for x in lines), 'amount': cart['total'], 'currency': cart['currency']},
                 'placedAt': now}
        r = await self.engine.checkout(cart_id_for(persona), cart['lines'], order, now)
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


CART_PATHS = {'/api/cart/add', '/api/cart/update', '/api/cart/remove', '/api/cart/checkout'}
