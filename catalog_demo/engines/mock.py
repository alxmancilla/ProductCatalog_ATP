"""
LOCAL MOCK ENGINE — an in-memory approximation of the Atlas Search / Vector Search behavior used by
the demo so it can run without a cluster. Every response is labeled simulated, and includes the
Atlas pipeline that WOULD run in Atlas mode (not executed).
"""
from __future__ import annotations

import copy
import math
import re

from ..embed import cosine
from ..fusion import COLLAPSE, collapse_items
from ..jsutil import get_path, js_str, locale_key, uniq
from ..pipelines import (autocomplete_pipeline, category_counts_pipeline, facet_defs, identifier_query,
                         intent_results_pipeline, keyword_pipeline, keyword_results_pipeline, vector_pipeline)
from ..profile import autocomplete_paths, search_paths
from ..text import expand_synonyms, norm, tokenize


def _values(o: dict, path: str) -> list:
    v = get_path(o, path)
    return [] if v is None else v if isinstance(v, list) else [v]


class MockEngine:
    mode = 'mock'
    server_fusion = False
    hybrid_search = None  # app-side fusion only
    leastPrivilege = False

    def __init__(self, profile: dict, products: list[dict], offers: list[dict], accountLists: list[dict] | None = None, **_):
        self.profile = profile
        self.docs = [d for d in products if d.get('status') == 'active']
        self.offers_count = len(offers)
        self.account_lists = accountLists or []
        paths = search_paths(profile)
        self.index = [{'d': d, 'fields': [{'boost': p['boost'], 'toks': [t for v in _values(d, p['path']) for t in tokenize(v)]} for p in paths]}
                      for d in self.docs]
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

    def _lexical_hits(self, q: str, category: str | None, filters: dict | None) -> list[dict]:
        q_toks = tokenize(q)
        syn_toks = [t for t in uniq(t for s in expand_synonyms(self.profile, q) for t in tokenize(s)) if t not in q_toks]
        hits = [e for e in self.index if self._matches_filters(e['d'], category, filters)]
        if q_toks:
            scored = [{'d': e['d'], 'score': self._lexical_score(e, q_toks, syn_toks)} for e in hits]
            return sorted([h for h in scored if h['score'] > 0], key=lambda h: (-h['score'], h['d']['sku']))
        return sorted(({'d': e['d'], 'score': None} for e in hits), key=lambda h: locale_key(h['d'].get('name')))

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

    async def keyword_search(self, q: str = '', category=None, filters=None, page: int = 1, page_size: int = 24, **_):
        q = q or ''
        hits = self._lexical_hits(q, category, filters)
        facets = []
        for d in facet_defs(self.profile, category):
            counts: dict[str, int] = {}
            for h in hits:
                for v in _values(h['d'], d['path']):
                    counts[js_str(v)] = counts.get(js_str(v), 0) + 1
            buckets = sorted(({'value': v, 'count': c} for v, c in counts.items()), key=lambda b: -b['count'])[:25]
            facets.append({**d, 'buckets': buckets})
        key = (self.profile.get('search') or {}).get('collapseField')
        rows = [{'doc': h['d'], 'score': h['score']} for h in hits]
        out_extra = {}
        if key:
            rows = collapse_items(rows[:400], key, math.inf)
            if not q:
                rows.sort(key=lambda r: locale_key(r['doc'].get('title') or r['doc'].get('name')))
            out_extra = {'familyTotal': len(rows), 'familyTotalIsLowerBound': len(hits) > 400}
        return {
            'total': len(hits),
            'totalIsLowerBound': len(hits) > 1000,  # mirrors Atlas count.lowerBound (exact up to 1,000)
            **out_extra,
            'items': rows[(page - 1) * page_size: page * page_size],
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
        items = [d for d in self.docs if any(d.get(f) == id_ for f in self.profile['identifierFields'])]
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

    async def close(self):
        pass


def create_mock_engine(profile: dict, data: dict) -> MockEngine:
    return MockEngine(profile, **data)
