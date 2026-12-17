"""
Available to promise (ATP): what can be safely committed to a new order, per SKU and location.

    ATP = on hand − reserved − safety stock      (0 if the location doesn't take part in online selling)

Two layers, on purpose:
 - `inventory` (one document per location × SKU) holds the volatile numbers. Reservations and POS sales
   update it atomically, so a unit can never be promised twice.
 - products carry a coarse summary (`availability.pickupStores`, `availability.shipToHome`) that only changes
   when a location crosses zero. It is a normal profile facet, so Atlas Search, the family documents and
   the $vectorSearch pre-filter can filter on it without re-indexing on every sale.
The buy box always reads the exact numbers from `inventory`; search filters use the summary.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SUMMARY_FIELD = 'availability'
CAPACITY_COLLECTION = 'pickup_capacity'
RESERVATIONS_COLLECTION = 'reservations'
RELEASES_COLLECTION = 'reservation_releases'


def fulfillment(profile: dict) -> dict | None:
    return profile.get('fulfillment')


def collection_name(profile: dict) -> str:
    return (fulfillment(profile) or {}).get('collection') or 'inventory'


def locations(profile: dict) -> list[dict]:
    return (fulfillment(profile) or {}).get('locations') or []


def location_by_id(profile: dict, loc_id: str) -> dict | None:
    return next((x for x in locations(profile) if x['id'] == loc_id), None)


def compute_atp(on_hand: int, reserved: int, safety_stock: int, online_enabled: bool) -> int:
    return max(0, on_hand - reserved - safety_stock) if online_enabled else 0


def _rand(*parts: str) -> float:
    """Deterministic [0, 1) from the inputs, so one SKU's inventory can be regenerated (demo reset)."""
    h = hashlib.sha1('|'.join(parts).encode()).digest()
    return int.from_bytes(h[:6], 'big') / 2 ** 48


def inventory_doc(profile: dict, loc: dict, sku: str, product_id: str, now: datetime | None = None) -> dict:
    r = _rand(profile['id'], loc['id'], sku)
    if loc.get('type') == 'warehouse':
        on_hand = 0 if r < 0.15 else int(4 + r * 40)
    else:
        on_hand = 0 if r < 0.25 else 1 + int(_rand(sku, loc['id'], 'qty') * 8)
    reserved = min(on_hand, int(_rand(sku, loc['id'], 'res') * 3))
    safety = int(loc.get('safetyStock', 0))
    online = bool(loc.get('onlineEnabled', True))
    return {
        '_id': f"{loc['id']}:{sku}", 'schemaVersion': 1, 'sku': sku, 'productId': product_id, 'locationId': loc['id'],
        'onHand': on_hand, 'reserved': reserved, 'safetyStock': safety, 'onlineEnabled': online,
        'atp': compute_atp(on_hand, reserved, safety, online),
        'updatedAt': now or datetime(2026, 11, 1, 6, 0, 0, tzinfo=timezone.utc),
    }


def inventory_for_sku(profile: dict, sku: str, product_id: str, now: datetime | None = None) -> list[dict]:
    return [inventory_doc(profile, loc, sku, product_id, now) for loc in locations(profile)]


def availability_summary(profile: dict, inv: list[dict]) -> dict:
    """The coarse, search-facing summary stored on the product (changes only when a location crosses zero)."""
    by_id = {x['id']: x for x in locations(profile)}
    pickup = sorted(by_id[d['locationId']]['name'] for d in inv
                    if d['atp'] > 0 and by_id.get(d['locationId'], {}).get('pickup'))
    ship = any(d['atp'] > 0 and by_id.get(d['locationId'], {}).get('shipFrom') for d in inv)
    return {'pickupStores': pickup, 'shipToHome': ship}


def generate_inventory(profile: dict, products: list[dict]) -> list[dict]:
    """Inventory for every SKU × location; also stamps each product's availability summary."""
    out: list[dict] = []
    for p in products:
        inv = inventory_for_sku(profile, p['sku'], p['productId'])
        p[SUMMARY_FIELD] = availability_summary(profile, inv)
        out.extend(inv)
    return out


def stock_for_synced(profile: dict, docs: list[dict], inventory: list[dict]) -> list[dict]:
    """For products written by a source-system sync (whole-document replace): stamp each with the availability summary of
    its existing inventory, and return starting inventory for SKUs that have none yet (new items). Live stock is never
    overwritten; the caller inserts the returned documents only where they don't exist."""
    by_sku: dict[str, list[dict]] = {}
    for d in inventory:
        by_sku.setdefault(d['sku'], []).append(d)
    new: list[dict] = []
    for doc in docs:
        inv = by_sku.get(doc['sku'])
        if not inv:
            inv = inventory_for_sku(profile, doc['sku'], doc['productId'])
            new.extend(inv)
        doc[SUMMARY_FIELD] = availability_summary(profile, inv)
    return new


def band(profile: dict, atp: int) -> str:
    low = int((fulfillment(profile) or {}).get('lowStockThreshold', 3))
    return 'Out of stock' if atp <= 0 else 'Low stock' if atp <= low else 'In stock'


def _business_days(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def local_now(profile: dict, now: datetime | None = None) -> datetime:
    """Now in the retailer's time zone (cut-offs are store-local)."""
    tz = ZoneInfo((fulfillment(profile) or {}).get('timezone') or 'UTC')
    return (now or datetime.now(timezone.utc)).astimezone(tz)


def _cutoff(now: datetime, hhmm: str | None) -> datetime | None:
    if not hhmm:
        return None
    h, m = (int(x) for x in hhmm.split(':'))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def _fmt_day(d: date) -> str:
    return f"{d:%a %b} {d.day}"


def _countdown(delta: timedelta) -> str:
    mins = max(1, int(delta.total_seconds() // 60))
    return f'{mins // 60} h {mins % 60} min' if mins >= 60 else f'{mins} min'


def ship_window(loc: dict, now: datetime, label: str = 'Ship to home') -> dict:
    """Delivery dates from one location: orders before the cut-off ship today (business days only)."""
    lo, hi = loc.get('transitDays') or [3, 5]
    cut = _cutoff(now, loc.get('shipCutoff'))
    ships_today = now.weekday() < 5 and (cut is None or now < cut)
    ship_date = now.date() if ships_today else _business_days(now.date(), 1)
    a, b = _business_days(ship_date, lo), _business_days(ship_date, hi)
    return {'from': loc['name'], 'locationId': loc['id'], 'shipDate': ship_date.isoformat(), 'earliest': a.isoformat(), 'latest': b.isoformat(),
            'orderWithin': _countdown(cut - now) if ships_today and cut else None,
            'label': f'{label} — arrives {_fmt_day(a)}–{_fmt_day(b)}',
            'cardLabel': f'Arrives {_fmt_day(a)}'}


def ship_label(profile: dict) -> str:
    """How delivery is worded for this retailer ("Ship to home" for a store, "Delivery" for a wholesaler)."""
    return (fulfillment(profile) or {}).get('shipLabel') or 'Ship to home'


def capacity_id(loc_id: str, day: date) -> str:
    return f'{loc_id}:{day.isoformat()}'


def pickup_day(loc: dict, inv_doc: dict | None, now: datetime, capacity: dict | None) -> date | None:
    """The day a new pickup order at this store would be ready, by the same rule as the promise: today, or tomorrow
    after the pickup cut-off or once today's slots are full. None if the store can't promise it at all."""
    when = pickup_window(loc, inv_doc, now, capacity)['when']
    return now.date() if when == 'today' else now.date() + timedelta(days=1) if when == 'tomorrow' else None


def day_word(day: date, today: date) -> str:
    return 'today' if day == today else 'tomorrow' if day == today + timedelta(days=1) else _fmt_day(day)


def slots_of(day: date | None, today: date) -> str:
    """"today's" / "tomorrow's" / "Wed Dec 16's", for messages about a day's pickup slots."""
    return f"{day_word(day, today)}'s" if day else "the day's"


def pickup_window(loc: dict, inv_doc: dict | None, now: datetime, capacity: dict | None) -> dict:
    """Click-and-collect at one store: needs ATP, today's pickup capacity, and an order before the pickup cut-off."""
    atp = (inv_doc or {}).get('atp', 0)
    cap = (capacity or {}).get(capacity_id(loc['id'], now.date()))
    limit = int(loc.get('pickupCapacity') or 0)
    used = (cap or {}).get('used', 0)
    full = bool(limit) and used >= limit
    cut = _cutoff(now, loc.get('pickupCutoff'))
    late = cut is not None and now >= cut
    if atp <= 0:
        when, reason = None, 'out of stock'
    elif full or late:
        when, reason = 'tomorrow', "today's pickup slots are full" if full else 'past today\'s pickup cut-off'
    else:
        when, reason = 'today', None
    return {'when': when, 'reason': reason, 'orderWithin': _countdown(cut - now) if when == 'today' and cut else None,
            'slots': {'used': used, 'limit': limit} if limit else None}


def promise(profile: dict, inv: list[dict], persona: dict, show_counts: bool, now: datetime | None = None,
            capacity: dict | None = None) -> dict:
    """What the storefront may promise for one SKU: pickup at the shopper's store, and ship-to-home with a date range."""
    now = local_now(profile, now)
    by_loc = {d['locationId']: d for d in inv}
    home = persona.get('homeStore')
    stores = []
    for loc in locations(profile):
        d = by_loc.get(loc['id'])
        if not d or not loc.get('pickup'):
            continue
        pw = pickup_window(loc, d, now, capacity)
        stores.append({'id': loc['id'], 'name': loc['name'], 'home': loc['id'] == home, 'band': band(profile, d['atp']),
                       'pickup': pw['when'], 'reason': pw['reason'], 'orderWithin': pw['orderWithin'],
                       **({'atp': d['atp'], 'slots': pw['slots']} if show_counts else {})})
    stores.sort(key=lambda s: (not s['home'], s['pickup'] is None, s['pickup'] == 'tomorrow', s['name']))
    ship_from = [loc for loc in locations(profile) if loc.get('shipFrom') and by_loc.get(loc['id'], {}).get('atp', 0) > 0]
    windows = sorted((ship_window(loc, now, ship_label(profile)) for loc in ship_from), key=lambda w: (w['earliest'], w['latest']))
    ship = windows[0] if windows else None
    home_store = next((s for s in stores if s['home']), None)
    if not any(loc.get('pickup') for loc in locations(profile)):
        pickup_label = None  # delivery-only retailer (e.g. a wholesaler's distribution centres)
    elif home_store and home_store['pickup'] == 'today':
        detail = f"{home_store['atp']} available" if show_counts else home_store['band'].lower()
        pickup_label = f"Pickup today at {home_store['name']} — {detail}" + (
            f" · order within {home_store['orderWithin']}" if home_store['orderWithin'] else '')
    elif home_store and home_store['pickup'] == 'tomorrow':
        pickup_label = f"Pickup tomorrow at {home_store['name']} ({home_store['reason']})"
    elif home_store:
        others = [s['name'] for s in stores if s['pickup']]
        pickup_label = f"Not available at {home_store['name']}" + (f" — try {', '.join(others[:2])}" if others else '')
    else:
        today = [s['name'] for s in stores if s['pickup'] == 'today']
        pickup_label = (f"Pickup today at {', '.join(today[:3])}" if today
                        else 'Pickup tomorrow' if any(s['pickup'] for s in stores) else 'Not available for pickup')
    lbl = ship_label(profile)
    unavailable = 'Not available to ship' if lbl == 'Ship to home' else f'Not available for {lbl.lower()}'
    ship_label_ = ship['label'] + (f" · order within {ship['orderWithin']}" if ship and ship['orderWithin'] else '') if ship else unavailable
    return {'stores': stores, 'pickupLabel': pickup_label, 'ship': ship, 'shipLabel': ship_label_, 'asOf': now.isoformat()}


def card_badges(profile: dict, inv_by_sku: dict[str, list[dict]], persona: dict, now: datetime | None = None,
                capacity: dict | None = None) -> dict:
    """Compact per-SKU delivery signals for result cards (computed at request time, never stored in the index)."""
    now = local_now(profile, now)
    home = location_by_id(profile, persona.get('homeStore') or '')
    out = {}
    for sku, inv in inv_by_sku.items():
        by_loc = {d['locationId']: d for d in inv}
        ships = [ship_window(loc, now, ship_label(profile)) for loc in locations(profile)
                 if loc.get('shipFrom') and by_loc.get(loc['id'], {}).get('atp', 0) > 0]
        first = min(ships, key=lambda w: w['earliest']) if ships else None
        pw = pickup_window(home, by_loc.get(home['id']), now, capacity) if home and home.get('pickup') else None
        out[sku] = {'delivery': first['cardLabel'] if first else None, 'earliest': first['earliest'] if first else None,
                    **({'pickup': f"Pickup {pw['when']} at {home['name']}" if pw['when'] else None} if pw else {})}
    return out


def breakdown(profile: dict, inv: list[dict], now: datetime | None = None, capacity: dict | None = None) -> list[dict]:
    """Per-location ATP arithmetic for the presenter (on hand − reserved − safety stock), plus slots and cut-offs."""
    now = local_now(profile, now)
    by_loc = {d['locationId']: d for d in inv}
    rows = []
    for loc in locations(profile):
        d = by_loc.get(loc['id'])
        if d:
            pw = pickup_window(loc, d, now, capacity) if loc.get('pickup') else None
            rows.append({'locationId': loc['id'], 'name': loc['name'], 'type': loc.get('type', 'store'),
                         'onlineEnabled': d['onlineEnabled'], 'pickup': bool(loc.get('pickup')), 'shipFrom': bool(loc.get('shipFrom')),
                         'onHand': d['onHand'], 'reserved': d['reserved'], 'safetyStock': d['safetyStock'], 'atp': d['atp'],
                         'slots': (pw or {}).get('slots'), 'pickupCutoff': loc.get('pickupCutoff'), 'shipCutoff': loc.get('shipCutoff')})
    return rows


def reserve_update(qty: int) -> tuple[dict, dict]:
    """Filter + update for an atomic reservation: matches only while ATP still covers the quantity."""
    return ({'atp': {'$gte': qty}},
            {'$inc': {'reserved': qty, 'atp': -qty}, '$currentDate': {'updatedAt': True}})


def slot_update(slot: dict, qty: int) -> tuple[dict, dict]:
    """Take `qty` of today's pickup slots: matches only while used + qty ≤ limit. Upsert creates the day's document;
    if it exists but is full, the upsert's insert hits the same _id and fails (duplicate key) — that means "full".
    `expiresAt` feeds a TTL index, so past days are deleted automatically."""
    return ({'_id': slot['_id'], 'used': {'$lte': slot['limit'] - qty}},
            {'$inc': {'used': qty}, '$setOnInsert': {'schemaVersion': 1, 'locationId': slot['locationId'], 'date': slot['date'],
                                                      'limit': slot['limit'], 'expiresAt': slot['expiresAt']}})


def sale_update(qty: int) -> list[dict]:
    """Update pipeline for a store (POS) sale: on hand drops, ATP is recomputed from the stored rule inputs.
    Walk-in sales can use safety stock, so a sale is allowed while on hand ≥ qty even if ATP is 0."""
    return [
        {'$set': {'onHand': {'$subtract': ['$onHand', qty]}, 'updatedAt': '$$NOW'}},
        {'$set': {'atp': {'$cond': ['$onlineEnabled',
                                    {'$max': [0, {'$subtract': ['$onHand', {'$add': ['$reserved', '$safetyStock']}]}]}, 0]}}},
    ]


def release_update(qty: int) -> list[dict]:
    """Update pipeline that gives `qty` held units back: reserved drops, ATP is recomputed from the stored rule inputs."""
    return [
        {'$set': {'reserved': {'$max': [0, {'$subtract': ['$reserved', qty]}]}, 'updatedAt': '$$NOW'}},
        {'$set': {'atp': {'$cond': ['$onlineEnabled',
                                    {'$max': [0, {'$subtract': ['$onHand', {'$add': ['$reserved', '$safetyStock']}]}]}, 0]}}},
    ]


def hold_summary(holds: list[dict], now: datetime) -> list[dict]:
    """Active holds per location for the presenter view."""
    out: dict[str, dict] = {}
    for h in holds:
        o = out.setdefault(h['locationId'], {'locationId': h['locationId'], 'holds': 0, 'qty': 0, 'nextExpiry': None})
        o['holds'] += 1
        o['qty'] += h['qty']
        exp = h['expiresAt'] if h['expiresAt'].tzinfo else h['expiresAt'].replace(tzinfo=timezone.utc)
        o['nextExpiry'] = min(filter(None, [o['nextExpiry'], exp]))
    for o in out.values():
        secs = (o['nextExpiry'] - now).total_seconds()
        o['expiresIn'] = 'expiring (TTL monitor runs every ~60 s)' if secs <= 0 else _countdown(timedelta(seconds=secs))
        o['nextExpiry'] = o['nextExpiry'].isoformat()
    return list(out.values())


class AtpService:
    """Availability reads for the storefront, plus the presenter's inventory simulation (POS sale, reserve, holds, reset).

    Reservations are holds: one `reservations` document per hold, written in the same transaction as the stock (and
    the pickup slot). Holds expire through a TTL index; a change stream on `reservations` releases the units.
    The search-facing summary on products is kept in sync by a change stream on `inventory` (see watchers.py).
    Without change streams (mock mode) the same handlers run inline.
    """

    def __init__(self, profile: dict, engine, show_breakdown: bool = True, clock=None):
        self.profile, self.engine, self.show_breakdown = profile, engine, show_breakdown
        self._clock = clock  # tests pass a fixed time; otherwise the real time
        self.change_streams = False  # set to True by the watcher once it's running

    @property
    def enabled(self) -> bool:
        return bool(locations(self.profile))

    def now(self) -> datetime:
        return local_now(self.profile, self._clock() if self._clock else None)

    def hold_minutes(self) -> int:
        return int((fulfillment(self.profile) or {}).get('holdMinutes') or 15)

    def _counts_visible(self, persona: dict) -> bool:
        return bool((self.profile['roles'].get(persona['role']) or {}).get('accountFields'))

    def allowed(self, persona: dict) -> bool:
        """`fulfillment.requiresAccount`: availability is restricted data for this retailer (e.g. wholesale stock levels)."""
        return not (fulfillment(self.profile) or {}).get('requiresAccount') or self._counts_visible(persona)

    def _slot(self, loc: dict, now: datetime, day: date | None = None) -> dict | None:
        """The pickup-capacity document for a store and day (default today; None if the store has no capacity limit)."""
        if not (loc.get('pickup') and loc.get('pickupCapacity')):
            return None
        day = day or now.date()
        # Kept two days after the store-local day ends, then removed by the TTL index on expiresAt.
        day_end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=now.tzinfo)
        return {'_id': capacity_id(loc['id'], day), 'locationId': loc['id'], 'date': day.isoformat(),
                'limit': int(loc['pickupCapacity']), 'expiresAt': (day_end + timedelta(days=2)).astimezone(timezone.utc)}

    async def pickup_slot(self, loc: dict, inv_doc: dict | None, now: datetime) -> tuple[dict | None, date | None]:
        """Slot document and day for a new pickup order: tomorrow's slot after the cut-off or when today is full."""
        day = pickup_day(loc, inv_doc, now, await self._capacity_today(now))
        return (self._slot(loc, now, day) if day else None), day

    async def _capacity_today(self, now: datetime) -> dict:
        ids = [capacity_id(x['id'], now.date()) for x in locations(self.profile) if x.get('pickupCapacity')]
        return await self.engine.get_capacity(ids) if ids else {}

    async def availability(self, sku: str, persona: dict) -> dict | None:
        if not self.allowed(persona):
            return {'sku': sku, 'gated': True, 'note': 'Availability and delivery dates are shown to verified accounts only.'}
        r = await self.engine.get_inventory([sku])
        inv = r['items']
        if not inv:
            return None
        now = self.now()
        capacity = await self._capacity_today(now)
        counts = self._counts_visible(persona)
        out = {
            'sku': sku, 'promise': promise(self.profile, inv, persona, counts, now, capacity), 'countsVisible': counts,
            'summary': availability_summary(self.profile, inv),
            'rule': 'ATP = on hand − reserved − safety stock (0 where the location is not online-enabled)',
            'debug': r['debug'],
        }
        if self.show_breakdown:
            out['breakdown'] = breakdown(self.profile, inv, now, capacity)
            out['holds'] = hold_summary(await self.engine.get_holds(sku), datetime.now(timezone.utc))
            out['holdMinutes'] = self.hold_minutes()
            out['searchSummary'] = {'stored': await self.engine.get_summary(sku),
                                    'syncedBy': 'change stream on inventory' if self.change_streams else 'inline (mock mode)'}
        return out

    async def stock(self, skus: list[str], persona: dict) -> dict:
        """Per-SKU availability from ATP for lists (family options, reorder list): the same source as the buy box.
        `promisable` = some online location can promise at least one unit. Counts only for personas who may see them."""
        if not self.enabled or not self.allowed(persona) or not skus:
            return {}
        counts = self._counts_visible(persona)
        total: dict[str, int] = {s: 0 for s in skus}
        for d in (await self.engine.get_inventory(list(dict.fromkeys(skus))))['items']:
            loc = location_by_id(self.profile, d['locationId']) or {}
            if loc.get('shipFrom') or loc.get('pickup'):
                total[d['sku']] = total.get(d['sku'], 0) + d['atp']
        return {s: {'band': band(self.profile, n), 'promisable': n > 0, **({'atp': n} if counts else {})} for s, n in total.items()}

    async def badges(self, skus: list[str], persona: dict) -> dict:
        """Delivery signals for a page of result cards: one indexed $in query over the visible SKUs."""
        skus = list(dict.fromkeys(skus))[:48]
        if not self.allowed(persona):
            return {'items': {}, 'gated': True}
        r = await self.engine.get_inventory(skus)
        by_sku: dict[str, list[dict]] = {}
        for d in r['items']:
            by_sku.setdefault(d['sku'], []).append(d)
        now = self.now()
        return {'items': card_badges(self.profile, by_sku, persona, now, await self._capacity_today(now)),
                'asOf': now.isoformat(), 'debug': r['debug']}

    # ------------------------- search summary (change-stream handler) -------------------------

    async def sync_summary(self, sku: str) -> dict:
        """Recompute a product's search summary from its inventory and write it only if it changed. Idempotent,
        so it is safe for at-least-once change-stream delivery and for the startup reconciliation pass."""
        inv = (await self.engine.get_inventory([sku]))['items']
        if not inv:
            return {'changed': False, 'summary': None}
        new, old = availability_summary(self.profile, inv), await self.engine.get_summary(sku)
        if new != old:
            await self.engine.set_availability(sku, new)
        return {'changed': new != old, 'summary': new}

    async def _after_write(self, sku: str) -> dict:
        if self.change_streams:
            return {'changed': None, 'note': 'Search summary: the change stream on inventory re-checks it and rewrites '
                                             'products + product_families only if a location crossed zero (usually < 1 s).'}
        r = await self.sync_summary(sku)
        return {**r, 'note': ('Search summary updated (a location crossed zero): products + product_families rewritten.'
                              if r['changed'] else 'Search summary unchanged: only the inventory document was written.')}

    # ------------------------------------ simulation ------------------------------------

    def _hold(self, sku: str, location_id: str, qty: int, slot: dict | None) -> dict:
        now = datetime.now(timezone.utc)
        return {'_id': uuid.uuid4().hex, 'schemaVersion': 1, 'sku': sku, 'locationId': location_id, 'qty': qty,
                'slotId': slot['_id'] if slot else None, 'createdAt': now, 'expiresAt': now + timedelta(minutes=self.hold_minutes())}

    async def reserve(self, sku: str, location_id: str, qty: int = 1) -> dict:
        """A hold for click-and-collect / shipping. Stock, the hold document and (at stores with a pickup capacity) one of
        today's slots are written in one transaction: all or nothing. The hold expires after `holdMinutes`."""
        loc = location_by_id(self.profile, location_id)
        if not loc or qty < 1:
            return {'ok': False, 'message': 'Unknown location or quantity.'}
        now = self.now()
        inv = {d['locationId']: d for d in (await self.engine.get_inventory([sku]))['items']}
        slot, day = await self.pickup_slot(loc, inv.get(location_id), now) if loc.get('pickup') else (None, None)
        hold = self._hold(sku, location_id, qty, slot)
        r = await self.engine.reserve(sku, location_id, qty, slot, hold)
        if not r.get('doc'):
            why = {'stock': 'no longer available — another order got there first',
                   'capacity': f"{slots_of(day, now.date())} pickup slots are full"}[r['failed']]
            return {'ok': False, 'message': f"Could not reserve {qty} at {loc['name']}: {why}.", 'reason': r['failed']}
        d, slots = r['doc'], r.get('slot')
        local_exp = hold['expiresAt'].astimezone(self.now().tzinfo)
        return {'ok': True,
                'message': (f"Reserved {qty} at {loc['name']}. ATP now {d['atp']}."
                            + (f" Pickup slots {day_word(day, now.date())}: {slots['used']}/{slots['limit']}." if slots else '')
                            + f" Hold expires at {local_exp:%H:%M} unless confirmed."),
                'atp': d['atp'], 'inventory': d, 'slot': slots, 'hold': {'_id': hold['_id'], 'expiresAt': hold['expiresAt'].isoformat()},
                'operation': r['operation'], 'search': await self._after_write(sku)}

    async def pos_sale(self, sku: str, location_id: str, qty: int = 1) -> dict:
        loc = location_by_id(self.profile, location_id)
        if not loc or qty < 1:
            return {'ok': False, 'message': 'Unknown location or quantity.'}
        r = await self.engine.pos_sale(sku, location_id, qty)
        if not r.get('doc'):
            return {'ok': False, 'message': f"Could not sell {qty} at {loc['name']}: not enough on hand.", 'reason': 'onHand'}
        d = r['doc']
        return {'ok': True, 'message': f"Sold {qty} at {loc['name']}. ATP now {d['atp']}.", 'atp': d['atp'], 'inventory': d,
                'operation': r['operation'], 'search': await self._after_write(sku)}

    async def release(self, hold: dict) -> bool:
        """Give an expired hold's units (and pickup slot) back. Idempotent: a second call for the same hold is a no-op.
        Called by the change stream on `reservations` when the TTL index deletes a hold (mock: by expire_holds)."""
        released = await self.engine.release_hold(hold)
        if released and not self.change_streams:
            await self.sync_summary(hold['sku'])
        return released

    async def expire_holds(self, sku: str) -> dict:
        """Presenter shortcut: make this SKU's holds expire now instead of in `holdMinutes`."""
        r = await self.engine.expire_holds(sku)
        if 'deleted' in r:  # mock: no TTL monitor or change stream, release right away
            n = sum([await self.release(h) for h in r['deleted']])
            return {'ok': True, 'message': f'{n} hold(s) expired and released (mock: immediately).'}
        return {'ok': True, 'message': (f"{r['scheduled']} hold(s) now past expiresAt. The TTL monitor deletes them within "
                                        '~60 s; the change stream on reservations then releases the units and slots.')}

    async def reset(self, sku: str) -> dict:
        before = (await self.engine.get_inventory([sku]))['items']
        if not before:
            return {'ok': False, 'message': f'No inventory for {sku}.'}
        await self.engine.clear_holds(sku)  # marked as released first, so the change stream doesn't release them again
        await self.engine.replace_inventory(inventory_for_sku(self.profile, sku, before[0]['productId']))
        now = self.now()
        await self.engine.reset_capacity([capacity_id(x['id'], now.date()) for x in locations(self.profile) if x.get('pickupCapacity')])
        return {'ok': True, 'message': f"Inventory, holds and today's pickup slots for {sku} reset.", 'search': await self._after_write(sku)}
