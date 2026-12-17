"""
Shopper-facing experience layer on top of the catalog service:
 - find(): ONE search box that routes to exact lookup, keyword, hybrid or a grounded answer
 - family(): product family page (all SKUs of a productId) with variant selectors
 - reorder(): account-specific reorder list (restricted, like offers)
 - suggest_filters(): turn query words into facet suggestions ("bottles" → Package type = Bottle)
Retailer specifics come from the profile; nothing here is Masters-specific.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from .access import access_summary, can_see_account_fields, resolve_persona
from .profile import category_by_id
from .text import expand_synonyms, tokenize
from .jsutil import uniq

_QUESTION_START = re.compile(r'^(what|which|who|where|when|why|how|do|does|did|is|are|can|could|should|would|will|have|has|tell|show|list|compare)\b', re.I)


def is_question(q: str) -> bool:
    return bool(re.search(r'\?\s*$', q) or _QUESTION_START.search(q.strip()))


GENERIC_TOKENS = {'pack', 'case', 'box', 'unit', 'count', 'product', 'supply', 'type'}


def suggest_filters(profile: dict, q: str, facets: list[dict], active_filters: dict | None = None, active_category: str | None = None) -> list[dict]:
    active_filters = active_filters or {}
    q_tokens = {*tokenize(q), *(t for s in expand_synonyms(profile, q) for t in tokenize(s))}
    phrases = (profile.get('embedding') or {}).get('flagPhrases') or {}
    out = []
    for f in facets:
        for b in f['buckets']:
            if (active_category == b['value']) if f['path'] == 'category' else (b['value'] in (active_filters.get(f['path']) or [])):
                continue
            label = ((category_by_id(profile, b['value']) or {}).get('label') or b['value']) if f['path'] == 'category' else b['value']
            v_tokens = [t for t in tokenize(label) if len(t) > 2 and t not in GENERIC_TOKENS and not re.match(r'^\d', t)]
            direct = len(v_tokens) > 0 and all(t in q_tokens for t in v_tokens)
            via_phrase = (f['path'] == 'handlingFlags' and bool(phrases.get(b['value']))
                          and any(len(t) >= 5 and t not in GENERIC_TOKENS and t in q_tokens for t in tokenize(phrases[b['value']])))
            if direct or via_phrase:
                out.append({'path': f['path'], 'facetLabel': f['label'], 'value': b['value'], 'label': label, 'count': b['count'],
                            'reason': 'matches your words' if direct else 'related handling term'})
    return sorted(out, key=lambda x: (0 if x['reason'] == 'matches your words' else 1, -x['count']))[:4]


def _ms_since(t0: float) -> int:
    return round((time.monotonic() - t0) * 1000)


def _js_key(v) -> str:
    """JSON.stringify-style identity key (undefined ≠ null)."""
    return '\0undefined' if v is _MISSING else json.dumps(v, sort_keys=False, default=str)


_MISSING = object()


class Experience:
    def __init__(self, profile: dict, svc, rag):
        self.profile, self.svc, self.rag = profile, svc, rag
        self.engine = svc.engine
        self.atp = None  # set by the server when the profile has a fulfillment section (stock comes from ATP then)
        # Unfiltered category facets change only when the catalog changes: cache them (5 min) so
        # descriptive/question queries don't spend a round trip rebuilding the sidebar.
        self._facet_cache: dict[str, dict] = {}
        self._vocab: dict | None = None

    async def browse_facets(self, category: str | None, filters: dict | None = None) -> list[dict]:
        filters = filters or {}
        cacheable = not any(v for v in filters.values())
        key = category or '*'
        hit = self._facet_cache.get(key) if cacheable else None
        if hit and time.monotonic() - hit['at'] < 300:
            return hit['facets']
        r = await self.svc.search(q='', category=category, filters=filters)
        if cacheable:
            self._facet_cache[key] = {'at': time.monotonic(), 'facets': r['facets']}
        return r['facets']

    async def _facet_vocabulary(self) -> list[dict]:
        """Facet-value vocabulary across ALL categories (cached), so suggestions can propose
        category-specific filters (e.g. Package type = Bottle) even before a category is chosen."""
        if self._vocab and time.monotonic() - self._vocab['at'] < 300:
            return self._vocab['facets']
        merged: dict[str, dict] = {}
        for c in self.profile['categories']:
            for f in await self.browse_facets(c['id'], {}):
                m = merged.setdefault(f['path'], {**f, 'buckets': {}})['buckets']
                for b in f['buckets']:
                    m[b['value']] = m.get(b['value'], 0) + b['count']
        facets = [{**f, 'buckets': [{'value': v, 'count': n} for v, n in f['buckets'].items()]} for f in merged.values()]
        self._vocab = {'at': time.monotonic(), 'facets': facets}
        return facets

    async def suggestions_for(self, query: str, facets: list[dict], filters: dict, category: str | None) -> list[dict]:
        return suggest_filters(self.profile, query, facets if category else await self._facet_vocabulary(), filters, category)

    def _start_embedding(self, query: str) -> asyncio.Task:
        task = asyncio.ensure_future(self.svc.vector_query(query))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # avoid "exception never retrieved" warnings
        return task

    async def find(self, q: str = '', category: str | None = None, filters: dict | None = None, page: int = 1,
                   persona: str | dict | None = None, rerank: bool | None = None) -> dict:
        filters = filters or {}
        svc, profile = self.svc, self.profile
        persona = resolve_persona(profile, persona)
        query = (q or '').strip()
        t0 = time.monotonic()
        smart_rerank = rerank if rerank is not None else svc.rerank_defaults.get('smart', False)
        if query and svc.is_identifier(query):
            r = await svc.search(q=query, persona=persona)
            return {**r, 'strategy': {'id': 'identifier', 'label': 'Exact identifier lookup'}, 'suggestions': [], 'ms': _ms_since(t0)}
        if query and is_question(query) and (profile.get('rag') or {}).get('enabled'):
            # Embed the question in parallel with facet/intent detection (independent work).
            vector_task = self._start_embedding(query)
            try:
                facets = await self.browse_facets(category, filters)
                intents = await self.suggestions_for(query, facets, filters, category)
            except BaseException:
                vector_task.cancel()
                raise
            r = await self.rag.ask(q=query, category=category, filters=filters, persona=persona, intents=intents,
                                   query_vector=await vector_task, rerank=rerank)
            return {**r, 'facets': facets,
                    'strategy': {'id': 'answer', 'label': 'Answer from catalog content (hybrid retrieval + grounded generation)'},
                    'suggestions': [] if r.get('blocked') else intents, 'ms': _ms_since(t0)}
        content_words = [t for t in tokenize(query) if len(t) > 2]
        if query and len(content_words) >= 4:
            # Start the query embedding immediately; facets + intent detection run meanwhile.
            vector_task = self._start_embedding(query)
            try:
                facets = await self.browse_facets(category, filters)
                suggestions = await self.suggestions_for(query, facets, filters, category)
            except BaseException:
                vector_task.cancel()
                raise
            h = await svc.hybrid(q=query, category=category, filters=filters, persona=persona, limit=24, intents=suggestions,
                                 query_vector=await vector_task, rerank=smart_rerank)
            recognised = ', '.join(x['label'] for x in suggestions)
            return {
                'kind': 'hybrid', 'query': query, 'total': len(h['items']), 'items': h['items'], 'facets': facets, 'access': h['access'],
                'debug': {**h['debug'], 'plan': h['plan']},
                'strategy': {'id': 'hybrid', 'label': f"Keyword + semantic{' + recognised attributes' if suggestions else ''} (descriptive query)"},
                'note': (f"Ranked by combining keyword match, semantic similarity"
                         f"{f' and the attributes recognised in your words ({recognised})' if suggestions else ''}. Use the filters to confirm attributes."),
                'suggestions': suggestions, 'ms': _ms_since(t0),
            }
        r = await svc.search(q=query, category=category, filters=filters, page=page, persona=persona)
        if query and r['total'] == 0:
            h, facets = await asyncio.gather(svc.hybrid(q=query, category=category, filters=filters, persona=persona, limit=24, rerank=smart_rerank),
                                             self.browse_facets(category, filters))
            relaxed = [{'path': p, 'values': v} for p, v in filters.items()]
            return {
                'kind': 'hybrid', 'query': query, 'total': len(h['items']), 'items': h['items'], 'facets': facets, 'access': h['access'],
                'debug': {**h['debug'], 'plan': h['plan']},
                'strategy': {'id': 'fallback', 'label': 'No keyword matches — showing closest semantic matches'},
                'note': (f"No products contain “{query}”{' with the current filters' if relaxed else ''}. "
                         'These are the closest matches by meaning; check attributes before ordering.'),
                'relaxFilters': relaxed, 'suggestions': await self.suggestions_for(query, facets, filters, category), 'ms': _ms_since(t0),
            }
        return {**r, 'strategy': {'id': 'keyword' if query else 'browse', 'label': 'Keyword search' if query else 'Browse'},
                'suggestions': await self.suggestions_for(query, r['facets'], filters, category) if query else [], 'ms': _ms_since(t0)}

    async def family(self, product_id: str, persona: str | dict | None = None, sku: str | None = None) -> dict | None:
        profile = self.profile
        persona = resolve_persona(profile, persona)
        allowed = can_see_account_fields(profile, persona)
        # One round trip: family SKUs + (for entitled accounts only) their offers via $lookup.
        r = await self.engine.family_with_offers(product_id, persona['accountId'] if allowed else None)
        if not r['items']:
            return None
        variants = await self.svc.shape_all([{'doc': d} for d in r['items']], persona, r['offers'])
        cat = category_by_id(profile, variants[0].get('category'))
        labels = {a['key']: a['label'] for a in (cat or {}).get('attributes', [])}

        def attr(v, k):
            return (v.get('attributes') or {}).get(k, _MISSING)

        def distinct(k):
            return len({_js_key(attr(v, k)) for v in variants})

        def determines(a, b):
            m = {}
            for v in variants:
                ka, vb = _js_key(attr(v, a)), _js_key(attr(v, b))
                if ka in m and m[ka] != vb:
                    return False
                m[ka] = vb
            return True

        axis_keys = [k for k in uniq(k for v in variants for k in (v.get('attributes') or {})) if distinct(k) > 1]
        # Drop axes fully determined by another axis (e.g. Package type follows from Package description).
        kept = [b for b in axis_keys if not any(a != b and determines(a, b) and (distinct(a) > distinct(b) or (distinct(a) == distinct(b) and a < b))
                                                for a in axis_keys)]
        axes = [{'key': f'attributes.{k}', 'label': labels.get(k, k), 'values': uniq(v['attributes'].get(k) for v in variants)}
                for k in kept if k not in ('packCount', 'dosesPerPackage')]
        manufacturers = {v.get('manufacturer') for v in variants}
        if len(manufacturers) > 1:
            axes.append({'key': 'manufacturer', 'label': 'Manufacturer', 'values': sorted(manufacturers)})
        selected = next((v for v in variants if v['sku'] == sku), variants[0])
        statuses = (((profile.get('accountData') or {}).get('synthetic') or {}).get('statuses') or [])
        in_stock = statuses[0]['value'] if statuses else None
        # With ATP, availability comes from inventory (one indexed $in query), the same source as the buy box.
        stock = await self.atp.stock([v['sku'] for v in variants], persona) if self.atp and self.atp.enabled else {}
        for v in variants:
            if v['sku'] in stock:
                v['stock'] = stock[v['sku']]
        alternatives = ([v['sku'] for v in variants if stock.get(v['sku'], {}).get('promisable')] if stock else
                        [v['sku'] for v in variants if (v.get('account') or {}).get('inventoryStatus') == in_stock] if allowed and in_stock else [])
        return {
            'productId': product_id, 'title': selected.get('title') or selected.get('name'), 'category': selected.get('category'),
            'categoryLabel': (cat or {}).get('label'), 'icon': (cat or {}).get('icon'),
            'documents': (cat or {}).get('documents') or [], 'attributeDefs': (cat or {}).get('attributes') or [], 'axes': axes,
            'variants': variants, 'selectedSku': selected['sku'],
            'inStockAlternatives': alternatives if allowed else [],
            'ordering': profile.get('ordering') or None,
            'access': access_summary(profile, persona), 'debug': r['debug'],
        }

    async def reorder(self, persona: str | dict | None = None) -> dict:
        profile = self.profile
        persona = resolve_persona(profile, persona)
        cfg = (profile.get('accountData') or {}).get('reorder')
        if not cfg:
            return {'available': False, 'note': 'This retailer profile has no reorder list.'}
        if not can_see_account_fields(profile, persona):
            return {'available': False, 'label': cfg['label'], 'note': f"{cfg['label']} is available to verified accounts only.", 'items': []}
        lst = await self.engine.get_account_list(persona['accountId'], 'reorder')
        if not lst:
            return {'available': True, 'label': cfg['label'], 'items': []}
        docs = await self.engine.by_skus([i['sku'] for i in lst['items']])  # one indexed $in query on _id
        shaped = await self.svc.shape_all([{'doc': d} for d in docs], persona)
        by_sku = {i['sku']: i for i in lst['items']}
        stock = await self.atp.stock([p['sku'] for p in shaped], persona) if self.atp and self.atp.enabled else {}
        items = sorted(({**p, 'history': by_sku.get(p['sku']), **({'stock': stock[p['sku']]} if p['sku'] in stock else {})} for p in shaped),
                       key=lambda p: -p['history']['timesOrdered'])
        return {'available': True, 'label': cfg['label'], 'source': lst.get('source'), 'accountId': persona['accountId'],
                'items': items, 'access': access_summary(profile, persona)}


def create_experience(profile: dict, svc, rag) -> Experience:
    return Experience(profile, svc, rag)

