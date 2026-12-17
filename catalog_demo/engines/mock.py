"""
LOCAL MOCK ENGINE — an in-memory approximation of the Atlas Search / Vector Search behavior used by
the demo so it can run without a cluster. Every response is labeled simulated, and includes the
Atlas pipeline that WOULD run in Atlas mode (not executed).
"""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timezone

from ..atp import SUMMARY_FIELD as ATP_SUMMARY, compute_atp, release_update, reserve_update, sale_update, slot_update
from ..cart import adjust_update, checkout_update
from ..embed import cosine
from ..families import build_family_doc, build_family_docs, family_key
from ..fusion import COLLAPSE, collapse_items
from ..jsutil import get_path, js_str, locale_key, uniq
from ..pipelines import (FUZZY, PIN_SCORE, autocomplete_pipeline, synonym_docs, category_counts_pipeline, facet_defs, identifier_query,
                         intent_results_pipeline, keyword_pipeline, keyword_results_pipeline, vector_pipeline)
from ..profile import autocomplete_paths, search_paths
from ..text import expand_synonyms, norm, tokenize


def _fuzzy_match(q: str, t: str) -> bool:
    """Approximates Atlas Search `fuzzy`: shared prefix, then exactly one edit (incl. adjacent transposition)."""
    p = FUZZY['prefixLength']
    if q == t or abs(len(q) - len(t)) > 1 or q[:p] != t[:p]:
        return False
    if len(q) == len(t):
        diff = [i for i in range(len(q)) if q[i] != t[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and q[diff[0]] == t[diff[1]] and q[diff[1]] == t[diff[0]])
    short, long_ = (q, t) if len(q) < len(t) else (t, q)
    i = next((k for k in range(len(short)) if short[k] != long_[k]), len(short))
    return short[i:] == long_[i + 1:]


def _values(o: dict, path: str) -> list:
    v = get_path(o, path)
    return [] if v is None else v if isinstance(v, list) else [v]


class MockEngine:
    mode = 'mock'
    server_fusion = False
    hybrid_search = None  # app-side fusion only
    vector_mode = 'app'  # the mock always embeds in the app
    leastPrivilege = False

    def __init__(self, profile: dict, products: list[dict], offers: list[dict], accountLists: list[dict] | None = None,
                 inventory: list[dict] | None = None, **_):
        self.profile = profile
        self.docs = [d for d in products if d.get('status') == 'active']
        self.offers_count = len(offers)
        self.account_lists = accountLists or []
        self.inventory = {d['_id']: d for d in inventory or []}
        self.capacity: dict[str, dict] = {}
        self.holds: dict[str, dict] = {}
        self.released: set[str] = set()
        self.carts: dict[str, dict] = {}
        self.search_rules: dict[str, dict] = {}
        self.orders: list[dict] = []
        paths = search_paths(profile)
        self._entry = lambda d: {'d': d, 'fields': [{'boost': p['boost'], 'toks': [t for v in _values(d, p['path']) for t in tokenize(v)]} for p in paths]}  # noqa: E731
        entry = self._entry
        self.index = [entry(d) for d in self.docs]
        # product_families equivalent: one search document per family (see families.py).
        self.family_index = [entry(f) for f in build_family_docs(profile, self.docs)]
        self.variants: dict[str, list[dict]] = {}
        if family_key(profile):
            for d in sorted(self.docs, key=lambda d: d['_id']):
                self.variants.setdefault(d[family_key(profile)], []).append(d)
        self.df: dict[str, int] = {}
        for e in self.index:
            for t in {t for f in e['fields'] for t in f['toks']}:
                self.df[t] = self.df.get(t, 0) + 1
        self.offer_map = {f"{o['accountId']}:{o['sku']}": o for o in offers}

    def _idf(self, t: str) -> float:
        return math.log(1 + len(self.docs) / (1 + self.df.get(t, 0)))

    @staticmethod
    def _matches_filters(d: dict, category: str | None, filters: dict | None) -> bool:
        if category and d.get('category') != category:
            return False
        for p, vals in (filters or {}).items():
            if vals and not any(js_str(v) in vals for v in _values(d, p)):
                return False
        return True

    def _lexical_score(self, entry: dict, q_toks: list[str], syn_toks: list[str]) -> float:
        score = 0.0
        for i, qt in enumerate(q_toks):
            last = i == len(q_toks) - 1
            best = 0.0
            for f in entry['fields']:
                if qt in f['toks']:
                    best = max(best, f['boost'] * self._idf(qt))
                elif last and len(qt) >= 2 and any(t.startswith(qt) for t in f['toks']):
                    best = max(best, f['boost'] * 0.6 * self._idf(qt))
                elif len(qt) >= 3 and any(_fuzzy_match(qt, t) for t in f['toks']):
                    best = max(best, f['boost'] * 0.3 * self._idf(qt))
            score += best
        if len(q_toks) > 1:
            phrase = f" {' '.join(q_toks)} "
            for f in entry['fields']:
                if phrase in f" {' '.join(f['toks'])} ":
                    score += f['boost'] * 2
                    break
        for st in syn_toks:
            for f in entry['fields']:
                if st in f['toks']:
                    score += f['boost'] * 0.4 * self._idf(st)
                    break
        return score

    def _lexical_hits(self, q: str, category: str | None, filters: dict | None, index: list[dict] | None = None) -> list[dict]:
        q_toks = tokenize(q)
        syn_toks = [t for t in uniq(t for s in expand_synonyms(self.profile, q) for t in tokenize(s)) if t not in q_toks]
        hits = [e for e in (self.index if index is None else index) if self._matches_filters(e['d'], category, filters)]
        if q_toks:
            scored = [{'d': e['d'], 'score': self._lexical_score(e, q_toks, syn_toks)} for e in hits]
            return sorted([h for h in scored if h['score'] > 0], key=lambda h: (-h['score'], h['d']['_id']))
        if index is not None:  # families: browse sorts by the shared title, like Atlas $search sort
            return sorted(({'d': e['d'], 'score': None} for e in hits), key=lambda h: (locale_key(h['d'].get('title') or ''), h['d']['_id']))
        return sorted(({'d': e['d'], 'score': None} for e in hits), key=lambda h: locale_key(h['d'].get('name')))

    def _card_variant(self, family: dict, filters: dict | None, q: str = '', category: str | None = None) -> dict:
        """Same rules as Atlas: with a query, the best-scoring SKU matching every filter
        (family_best_variants_pipeline); otherwise most active filters matched, then lowest SKU."""
        if q:
            ids = {d['_id'] for d in self.variants[family['_id']]}
            best = self._lexical_hits(q, category, filters, [e for e in self.index if e['d']['_id'] in ids])
            if best:
                return best[0]['d']

        def matches(d):
            return sum(1 for p, vals in (filters or {}).items() if vals and any(js_str(v) in vals for v in _values(d, p)))
        return max(self.variants[family['_id']], key=lambda d: (matches(d), [-ord(c) for c in d['_id']]))

    async def keyword_results(self, q: str = '', category=None, filters=None, limit: int = 12, **opts):
        hits = self._lexical_hits(q or '', category, filters)[:limit or 12]
        return {'items': [{'doc': h['d'], 'score': h['score']} for h in hits],
                'debug': {'executedBy': 'Local mock engine (simulated Atlas Search)',
                          'equivalentAtlasPipeline': keyword_results_pipeline(self.profile, q=q, category=category, filters=filters, limit=limit)}}

    async def intent_results(self, intents: list[dict], category=None, filters=None, limit: int = 12, **_):
        hits = []
        for d in self.docs:
            if not self._matches_filters(d, category, filters):
                continue
            score = sum(1 for i in intents if i['value'] in [js_str(v) for v in _values(d, i['path'])])
            if score > 0:
                hits.append({'doc': d, 'score': score})
        hits.sort(key=lambda h: (-h['score'], h['doc']['sku']))
        return {'items': hits[:limit], 'debug': {'executedBy': 'Local mock engine',
                                                 'equivalentAtlasPipeline': intent_results_pipeline(self.profile, intents, limit, category, filters)}}

    async def keyword_search(self, q: str = '', category=None, filters=None, page: int = 1, page_size: int = 24, pins=None, **_):
        q = q or ''
        by_family = bool(family_key(self.profile))
        hits = self._lexical_hits(q, category, filters, self.family_index if by_family else None)
        if q.strip() and pins:  # like the constant-score `in` clause on Atlas: pinned products lead, filters still apply
            pool = self.family_index if by_family else self.index
            pinned = {e['d']['_id'] if by_family else e['d']['productId']: e for e in pool
                      if (e['d']['_id'] if by_family else e['d'].get('productId')) in pins and self._matches_filters(e['d'], category, filters)}
            rest = [h for h in hits if (h['d']['_id'] if by_family else h['d'].get('productId')) not in pinned]
            hits = [{'d': pinned[p]['d'], 'score': PIN_SCORE} for p in pins if p in pinned] + rest
        facets = []
        for d in facet_defs(self.profile, category):
            counts: dict[str, int] = {}
            for h in hits:
                for v in _values(h['d'], d['path']):
                    counts[js_str(v)] = counts.get(js_str(v), 0) + 1
            buckets = sorted(({'value': v, 'count': c} for v, c in counts.items()), key=lambda b: -b['count'])[:25]
            facets.append({**d, 'buckets': buckets})
        page_hits = hits[(page - 1) * page_size: page * page_size]
        if by_family:
            items = [{'doc': {**self._card_variant(h['d'], filters, q, category), 'variantCount': h['d']['variantCount'],
                              'variantManufacturers': h['d']['variantManufacturers']}, 'score': h['score']} for h in page_hits]
        else:
            items = [{'doc': h['d'], 'score': h['score']} for h in page_hits]
        return {
            'total': len(hits),
            'totalIsLowerBound': len(hits) > 1000,  # mirrors Atlas count.lowerBound (exact up to 1,000)
            **({'familyTotal': len(hits), 'familyTotalIsLowerBound': len(hits) > 1000} if by_family else {}),
            'nextPageToken': None,
            'items': items,
            'facets': facets,
            'debug': {'executedBy': 'Local mock engine (simulated Atlas Search)',
                      'equivalentAtlasPipeline': keyword_pipeline(self.profile, q=q, category=category, filters=filters, page=page, page_size=page_size),
                      'roundTrips': 1},
        }

    async def autocomplete(self, q: str):
        qn = norm(q)
        fields = [*autocomplete_paths(self.profile), *self.profile['identifierFields']]
        seen, out = set(), []
        for d in self.docs:
            hit = any(norm(v).startswith(qn) or any(w.startswith(qn) for w in re.split(r'[^a-z0-9]+', norm(v)))
                      for p in fields for v in _values(d, p))
            if hit and d['name'] not in seen:
                seen.add(d['name'])
                out.append({'sku': d['sku'], 'name': d['name'], 'category': d['category'], 'manufacturer': d.get('manufacturer')})
            if len(out) >= 8:
                break
        return {'items': out, 'debug': {'executedBy': 'Local mock engine (simulated autocomplete)',
                                        'equivalentAtlasPipeline': autocomplete_pipeline(self.profile, q)}}

    async def vector_search(self, query_vector: list[float], category=None, filters=None, limit: int = 12, plan=None, **_):
        ranked = [{'doc': d, 'score': (cosine(query_vector, d['embedding']) + 1) / 2}  # same normalization Atlas uses for cosine
                  for d in self.docs if d.get('embedding') and self._matches_filters(d, category, filters)]
        ranked.sort(key=lambda r: -r['score'])
        key = (self.profile.get('search') or {}).get('collapseField')
        hits = collapse_items(ranked[:limit * COLLAPSE], key, limit) if key else ranked[:limit]
        shown = vector_pipeline(self.profile, [f'<{len(query_vector)} floats>'], limit, plan, category, filters)
        return {'items': hits, 'debug': {'executedBy': 'Local mock engine (SIMULATED vector search — exact cosine scan, not Atlas Vector Search)',
                                         'plan': plan, 'equivalentAtlasPipeline': shown}}

    async def find_by_identifier(self, id_: str):
        q = identifier_query(self.profile, id_)
        want = id_ if isinstance(id_, dict) else {f: id_ for f in self.profile['identifierFields']}
        items = [d for d in self.docs if any(d.get(f) == want[f] for f in self.profile['identifierFields'])]
        return {'items': items, 'debug': {'executedBy': 'Local mock engine', 'equivalentAtlasQuery': {'find': q}}}

    async def by_skus(self, skus: list[str]):
        s = set(skus)
        return [d for d in self.docs if d['sku'] in s]

    async def family_with_offers(self, product_id: str, account_id: str | None):
        items = sorted((d for d in self.docs if d.get('productId') == product_id), key=lambda d: d['sku'])
        offers = {}
        if account_id:
            for d in items:
                o = self.offer_map.get(f"{account_id}:{d['sku']}")
                if o:
                    offers[d['sku']] = o
        return {'items': items, 'offers': offers, 'debug': {'executedBy': 'Local mock engine', 'roundTrips': 1}}

    async def family(self, product_id: str):
        items = sorted((d for d in self.docs if d.get('productId') == product_id), key=lambda d: d['sku'])
        return {'items': items, 'debug': {'executedBy': 'Local mock engine',
                                          'equivalentAtlasQuery': {'find': {'productId': product_id, 'status': 'active'}}}}

    async def get_account_list(self, account_id: str, type_: str):
        return next((x for x in self.account_lists if x['accountId'] == account_id and x['type'] == type_), None)

    async def get_offers(self, account_id: str, skus: list[str]) -> dict:
        out = {}
        for s in skus:
            o = self.offer_map.get(f'{account_id}:{s}')
            if o:
                out[s] = o
        return out

    async def category_counts(self):
        m: dict[str, int] = {}
        for d in self.docs:
            m[d['category']] = m.get(d['category'], 0) + 1
        return {'items': [{'category': c, 'count': n} for c, n in m.items()],
                'debug': {'executedBy': 'Local mock engine', 'equivalentAtlasPipeline': category_counts_pipeline()}}

    async def raw_document(self, sku: str):
        d = next((x for x in self.docs if x['sku'] == sku), None)
        return copy.deepcopy(d) if d else None

    async def stats(self):
        return {'products': len(self.docs), 'offers': self.offers_count}

    # ------------------------------ inventory (ATP) ------------------------------
    # Each method runs without an `await` between check and write, so it is atomic under asyncio,
    # like the single-document conditional updates the Atlas engine uses.

    async def get_inventory(self, skus: list[str]) -> dict:
        s = set(skus)
        rows = [copy.deepcopy(d) for d in self.inventory.values() if d['sku'] in s]
        return {'items': rows, 'debug': {'executedBy': 'Local mock engine',
                                         'equivalentAtlasQuery': {'find': {'sku': {'$in': skus}}, 'index': 'sku_location'}}}

    async def reserve(self, sku: str, location_id: str, qty: int, slot: dict | None = None, hold: dict | None = None,
                      cart: dict | None = None) -> dict:
        d = self.inventory.get(f'{location_id}:{sku}')
        flt, update = reserve_update(qty)
        if not d or d['atp'] < qty:
            return {'failed': 'stock'}
        cap = None
        if slot:
            cap = self.capacity.get(slot['_id']) or {'schemaVersion': 1, **slot, 'used': 0}
            if cap['used'] + qty > cap['limit']:
                return {'failed': 'capacity'}
        if cart and len((self.carts.get(cart['_id']) or {}).get('items') or []) >= cart['maxItems']:
            return {'failed': 'cartFull'}
        # Stock, hold and slot together or not at all (Atlas: one multi-document transaction).
        d['reserved'] += qty
        d['atp'] -= qty
        d['updatedAt'] = datetime.now(timezone.utc)
        ops = [{'updateOne': {'collection': 'inventory', 'filter': {'_id': d['_id'], **flt}, 'update': update}}]
        if hold:
            self.holds[hold['_id']] = copy.deepcopy(hold)
            ops.append({'insertOne': {'collection': 'reservations', 'document': {**hold, 'createdAt': '…', 'expiresAt': '…'}}})
        if cap is not None:
            cap['used'] += qty
            self.capacity[slot['_id']] = cap
            sf, su = slot_update(slot, qty)
            ops.append({'updateOne': {'collection': 'pickup_capacity', 'filter': sf, 'update': su, 'upsert': True}})
        if cart:
            c = self.carts.setdefault(cart['_id'], {**copy.deepcopy(cart['base']), 'items': []})
            c['items'].append(copy.deepcopy(cart['line']))
            c['updatedAt'], c['expiresAt'] = cart['line']['addedAt'], cart['expiresAt']
            ops.append({'updateOne': {'collection': 'carts', 'filter': {'_id': cart['_id'], f"items.{cart['maxItems'] - 1}": {'$exists': False}},
                                      'update': {'$push': {'items': {'lineId': cart['line']['lineId'], '…': '…'}}}, 'upsert': True}})
        return {'doc': copy.deepcopy(d), 'slot': {'used': cap['used'], 'limit': cap['limit']} if cap else None,
                'operation': {'transaction': ops}}

    async def get_holds(self, sku: str) -> list[dict]:
        return [copy.deepcopy(h) for h in self.holds.values() if h['sku'] == sku]

    async def expire_holds(self, sku: str) -> dict:
        """Mock has no TTL monitor: remove the holds now and hand them back for release."""
        gone = [h for h in self.holds.values() if h['sku'] == sku]
        for h in gone:
            del self.holds[h['_id']]
        return {'deleted': gone}

    async def clear_holds(self, sku: str) -> None:
        for h in [h for h in self.holds.values() if h['sku'] == sku]:
            del self.holds[h['_id']]

    async def release_hold(self, hold: dict) -> bool:
        if hold['_id'] in self.released:  # idempotent, like the unique marker document on Atlas
            return False
        self.released.add(hold['_id'])
        d = self.inventory.get(f"{hold['locationId']}:{hold['sku']}")
        if d:
            d['reserved'] = max(0, d['reserved'] - hold['qty'])
            d['atp'] = compute_atp(d['onHand'], d['reserved'], d['safetyStock'], d['onlineEnabled'])
        cap = self.capacity.get(hold.get('slotId') or '')
        if cap and cap['used'] >= hold['qty']:
            cap['used'] -= hold['qty']
        return True

    async def get_summary(self, sku: str) -> dict | None:
        doc = next((d for d in self.docs if d['sku'] == sku), None)
        return copy.deepcopy(doc.get(ATP_SUMMARY)) if doc else None

    async def pos_sale(self, sku: str, location_id: str, qty: int) -> dict:
        d = self.inventory.get(f'{location_id}:{sku}')
        if not d or d['onHand'] < qty:
            return {'failed': 'onHand'}
        d['onHand'] -= qty
        d['atp'] = compute_atp(d['onHand'], d['reserved'], d['safetyStock'], d['onlineEnabled'])
        d['updatedAt'] = datetime.now(timezone.utc)
        return {'doc': copy.deepcopy(d), 'operation': {'updateOne': {'filter': {'_id': d['_id'], 'onHand': {'$gte': qty}},
                                                                     'update': sale_update(qty)}}}

    # ------------------------------ merchandising ------------------------------

    async def get_search_rule(self, key: str) -> dict | None:
        return copy.deepcopy(self.search_rules.get(key))

    async def list_search_rules(self) -> list[dict]:
        return [copy.deepcopy(r) for _, r in sorted(self.search_rules.items())]

    async def set_search_rule(self, key: str, query: str, pins: list[str]) -> None:
        if pins:
            self.search_rules[key] = {'_id': key, 'schemaVersion': 1, 'query': query, 'pins': list(pins),
                                      'updatedAt': datetime.now(timezone.utc)}
        else:
            self.search_rules.pop(key, None)

    async def list_synonyms(self) -> list[dict]:
        if not hasattr(self, 'synonym_docs'):
            self.synonym_docs = synonym_docs(self.profile)
        return copy.deepcopy(self.synonym_docs)

    async def add_synonym(self, doc: dict) -> None:
        await self.list_synonyms()
        self.synonym_docs.append(copy.deepcopy(doc))

    async def delete_synonym(self, syn_id: str) -> bool:
        await self.list_synonyms()
        n = len(self.synonym_docs)
        self.synonym_docs = [d for d in self.synonym_docs if d['_id'] != syn_id]
        return len(self.synonym_docs) < n

    # ------------------------------ cart & checkout ------------------------------
    # Validate everything first, then apply: like the Atlas transactions, a refusal changes nothing.

    async def get_cart(self, cart_id: str) -> dict | None:
        return copy.deepcopy(self.carts.get(cart_id))

    async def get_holds_by_ids(self, ids: list[str]) -> dict:
        return {i: copy.deepcopy(self.holds[i]) for i in ids if i in self.holds}

    async def get_orders(self, account_id: str, limit: int = 5) -> list[dict]:
        mine = [o for o in self.orders if o['accountId'] == account_id]
        return copy.deepcopy(sorted(mine, key=lambda o: o['placedAt'], reverse=True)[:limit])

    def _live_hold(self, hold_id: str, now: datetime) -> dict | None:
        h = self.holds.get(hold_id)
        return h if h and h['expiresAt'] > now else None

    async def cart_adjust(self, cart_id: str, line: dict, delta: int, expires_at) -> dict:
        now = datetime.now(timezone.utc)
        h = self._live_hold(line['holdId'], now)
        d = self.inventory.get(f"{line['locationId']}:{line['sku']}")
        if not h:
            return {'ok': False, 'failed': 'expired'}
        if not d or (d['atp'] < delta if delta > 0 else d['reserved'] < -delta):
            return {'ok': False, 'failed': 'stock'}
        cap = self.capacity.get(line.get('slotId') or '')
        if line.get('slotId') and (not cap or (cap['used'] + delta > cap['limit'] if delta > 0 else cap['used'] < -delta)):
            return {'ok': False, 'failed': 'capacity'}
        h['qty'] += delta
        h['expiresAt'] = expires_at
        d['reserved'] += delta
        d['atp'] = compute_atp(d['onHand'], d['reserved'], d['safetyStock'], d['onlineEnabled'])
        if cap:
            cap['used'] += delta
        for x in self.carts[cart_id]['items']:
            if x['lineId'] == line['lineId']:
                x['qty'] += delta
        flt, upd = adjust_update(delta)
        return {'ok': True, 'operation': {'transaction': [
            {'updateOne': {'collection': 'reservations', 'filter': {'_id': line['holdId'], 'expiresAt': {'$gt': '$$NOW'}},
                           'update': {'$inc': {'qty': delta}, '$set': {'expiresAt': '…'}}}},
            {'findOneAndUpdate': {'collection': 'inventory', 'filter': {'_id': d['_id'], **flt}, 'update': upd}},
            {'updateOne': {'collection': 'carts', 'filter': {'_id': cart_id, 'items.lineId': line['lineId']},
                           'update': {'$inc': {'items.$.qty': delta}}}}]}}

    async def cart_remove(self, cart_id: str, line: dict) -> dict:
        released = False
        h = self.holds.pop(line['holdId'], None)
        if h and h['_id'] not in self.released:
            self.released.add(h['_id'])  # like the marker document on Atlas
            d = self.inventory.get(f"{h['locationId']}:{h['sku']}")
            if d:
                d['reserved'] = max(0, d['reserved'] - h['qty'])
                d['atp'] = compute_atp(d['onHand'], d['reserved'], d['safetyStock'], d['onlineEnabled'])
            cap = self.capacity.get(h.get('slotId') or '')
            if cap and cap['used'] >= h['qty']:
                cap['used'] -= h['qty']
            released = True
        c = self.carts.get(cart_id)
        if c:
            c['items'] = [x for x in c['items'] if x['lineId'] != line['lineId']]
        ops = [{'insertOne': {'collection': 'reservation_releases', 'document': {'_id': line['holdId'], 'reason': 'removed from cart'}}},
               {'updateOne': {'collection': 'inventory', 'filter': {'_id': f"{line['locationId']}:{line['sku']}"}, 'update': release_update(line['qty'])}},
               {'deleteOne': {'collection': 'reservations', 'filter': {'_id': line['holdId']}}},
               {'updateOne': {'collection': 'carts', 'filter': {'_id': cart_id}, 'update': {'$pull': {'items': {'lineId': line['lineId']}}}}}]
        return {'released': released, 'operation': {'transaction': ops if released else ops[2:]}}

    async def checkout(self, cart_id: str, lines: list[dict], order: dict, now) -> dict:
        plan = []
        for x in lines:
            h = self._live_hold(x['holdId'], now)
            if not h or h['_id'] in self.released:
                return {'ok': False, 'failed': 'expired', 'lineId': x['lineId']}
            d = self.inventory.get(f"{x['locationId']}:{x['sku']}")
            if not d or d['reserved'] < h['qty'] or d['onHand'] < h['qty']:
                return {'ok': False, 'failed': 'stock', 'lineId': x['lineId']}
            plan.append((h, d))
        ops = []
        for h, d in plan:
            d['onHand'] -= h['qty']
            d['reserved'] -= h['qty']
            d['atp'] = compute_atp(d['onHand'], d['reserved'], d['safetyStock'], d['onlineEnabled'])
            d['updatedAt'] = now
            self.released.add(h['_id'])  # consumed, not released: the expiry path must not give these units back
            del self.holds[h['_id']]
            flt, upd = checkout_update(h['qty'])
            ops += [{'findOneAndUpdate': {'collection': 'inventory', 'filter': {'_id': d['_id'], **flt}, 'update': upd}},
                    {'insertOne': {'collection': 'reservation_releases', 'document': {'_id': h['_id'], 'reason': 'checkout'}}},
                    {'deleteOne': {'collection': 'reservations', 'filter': {'_id': h['_id']}}}]
        self.orders.append(copy.deepcopy(order))
        self.carts.pop(cart_id, None)
        ops += [{'insertOne': {'collection': 'orders', 'document': {'_id': order['_id'], '…': '…'}}},
                {'deleteOne': {'collection': 'carts', 'filter': {'_id': cart_id}}}]
        return {'ok': True, 'operation': {'transaction': ops}}

    async def get_capacity(self, ids: list[str]) -> dict:
        return {i: copy.deepcopy(self.capacity[i]) for i in ids if i in self.capacity}

    async def reset_capacity(self, ids: list[str]) -> None:
        for i in ids:
            self.capacity.pop(i, None)

    async def replace_inventory(self, docs: list[dict]) -> None:
        for d in docs:
            self.inventory[d['_id']] = copy.deepcopy(d)

    async def set_availability(self, sku: str, summary: dict) -> None:
        """Update the product's search-facing summary and rebuild its family document (the search index follows)."""
        doc = next((d for d in self.docs if d['sku'] == sku), None)
        if not doc:
            return
        doc[ATP_SUMMARY] = summary
        key = family_key(self.profile)
        if key:
            fam_entry = self._entry(build_family_doc(self.profile, doc[key], self.variants[doc[key]]))
            self.family_index = [fam_entry if e['d']['_id'] == doc[key] else e for e in self.family_index]
        self.index = [self._entry(doc) if e['d']['_id'] == doc['_id'] else e for e in self.index]

    async def close(self):
        pass


def create_mock_engine(profile: dict, data: dict) -> MockEngine:
    return MockEngine(profile, **data)
