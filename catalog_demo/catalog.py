"""Catalog service: search routing, ANN/ENN planning, hybrid retrieval and persona-aware result shaping."""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from datetime import datetime, timezone
from typing import Mapping

from .access import access_summary, can_see_account_fields, resolve_persona, shape_product
from .embed import check_embedding_compatibility, create_embedder, create_reranker
from .engines.mock import create_mock_engine
from .fusion import COLLAPSE, collapse_items, fuse
from .generate import generate_catalog
from .jsutil import js_str, to_fixed, uniq
from .pipelines import search_index_definition, vector_index_definition
from .profile import category_by_id
from .schema import build_json_schema
from .text import concepts_in, embedding_text, keywordify, sha1, tokenize
from .vectors import approx_vector_bytes, storage_format

STOP = {'a', 'an', 'the', 'and', 'or', 'for', 'of', 'in', 'into', 'to', 'with', 'that', 'must', 'by', 'on', 'my', 'is', 'are',
        'be', 'from', 'as', 'at', 'it', 'during', 'something', 'product', 'item', 'supplied', 'stay'}


async def embed_products(profile: dict, embedder, products: list[dict]) -> list[dict]:
    texts = [embedding_text(profile, d) for d in products]
    vectors = await embedder.embed_documents(texts)
    embedded_at = datetime.now(timezone.utc)
    for d, t, v in zip(products, texts, vectors):
        d['embedding'] = v
        d['embeddingMeta'] = {'model': embedder.id, 'dims': embedder.dims, 'sourceHash': sha1(t), 'embeddedAt': embedded_at,
                              'simulated': embedder.simulated}
    return products


class CatalogService:
    def __init__(self, profile: dict, env: Mapping[str, str], mode: str, embedder, engine, reranker=None):
        self.profile, self.env, self.mode, self.embedder, self.engine = profile, env, mode, embedder, engine
        self.reranker = reranker
        self._rerank_depth = int(env.get('RERANK_CANDIDATES_FACTOR') or 3)
        # Per-surface defaults when a request doesn't say. Smart search is off by default: on Atlas its
        # recognised-attribute signal already does most of the reranker's work (P@5 0.89 without, 0.86 with).
        self.rerank_defaults = {'smart': (env.get('RERANK_SMART') or 'off').lower() in ('on', 'true', '1'),
                                'semantic': True, 'ask': True} if reranker else {}
        cat = profile['catalog']
        self._sku_re = re.compile(cat['skuPattern'], re.I)
        self._id_re = re.compile(f"^{cat['productIdPrefix']}-\\d+$", re.I)
        self._ext = (profile.get('sourceOfRecord') or {}).get('externalId')
        self._ext_re = re.compile(self._ext['pattern']) if self._ext else None
        atlas = mode == 'atlas'
        self._status = {
            'mode': mode,
            'retailer': profile['retailer']['name'],
            'profileId': profile['id'],
            'searchLabel': 'Atlas Search' if atlas else 'Local mock (simulated Atlas Search)',
            'vectorLabel': (('Atlas Vector Search over SIMULATED local embeddings' if embedder.simulated else f'Atlas Vector Search · {embedder.label}')
                            if atlas else f'SIMULATED vector search (local cosine scan) · {embedder.label}'),
            'embedder': {'id': embedder.id, 'dims': embedder.dims, 'simulated': embedder.simulated, 'label': embedder.label},
            'reranker': {'id': reranker.id, 'label': reranker.label, 'defaults': self.rerank_defaults} if reranker else None,
            'accessModel': (('least-privilege DB users (public: products only · account: + offers/account lists)' if engine.leastPrivilege
                             else 'single DB user (MONGODB_URI) — set MONGODB_URI_PUBLIC/_ACCOUNT for DB-enforced boundary')
                            if atlas else 'mock mode (in-process)'),
        }
        self._counts_cache: dict | None = None

    @property
    def status(self) -> dict:
        """Live status (in Atlas mode includes the currently active blue/green index versions)."""
        return {**self._status, **({'activeIndexes': self.engine.active_indexes} if self.mode == 'atlas' else {})}

    def set_status(self, **fields):
        self._status.update(fields)

    def is_identifier(self, q: str) -> bool:
        t = q.strip()
        return bool(self._sku_re.search(t) or self._id_re.search(t) or (self._ext_re and self._ext_re.search(t)))

    def normalize_id(self, q: str) -> str:
        """Canonical form: upper-case SKU/product IDs; SAP-style numeric IDs are zero-padded (users often omit leading zeros)."""
        t = q.strip().upper()
        return t.rjust(self._ext['padTo'], '0') if self._ext_re and self._ext_re.search(t) else t

    async def _category_counts_cached(self) -> dict:
        """Cached category counts drive vector-search planning (refreshed every 5 minutes)."""
        c = self._counts_cache
        if not c or time.monotonic() - c['at'] > 300:
            r = await self.engine.category_counts()
            by_cat = {x['category']: x['count'] for x in r['items']}
            c = self._counts_cache = {'at': time.monotonic(), 'byCat': by_cat, 'total': sum(by_cat.values())}
        return c

    async def vector_plan(self, category: str | None = None, filters: dict | None = None) -> dict:
        """
        ANN vs ENN: when the pre-filter keeps < exactThreshold (default 5%) of the catalog, ANN recall
        suffers, so use exact (ENN) search. Attribute filters can only narrow further; if the category
        alone isn't selective enough, keep ANN but over-request candidates (40× instead of 20×).
        """
        threshold = (self.profile.get('search') or {}).get('exactVectorThreshold', 0.05)
        has_attr_filters = any(v for v in (filters or {}).values())
        if not category and not has_attr_filters:
            return {'exact': False, 'candidateFactor': 20, 'reason': 'no pre-filter → ANN, numCandidates = 20 × limit'}
        c = await self._category_counts_cached()
        estimate = c['byCat'].get(category, 0) if category else c['total']
        selectivity = estimate / c['total'] if c['total'] else 1
        sel = to_fixed(selectivity, 4)
        if selectivity < threshold:
            return {'exact': True, 'estimate': estimate, 'selectivity': sel,
                    'reason': f"pre-filter keeps ≤ {estimate} of {c['total']} products (< {js_str(threshold * 100)}%) → exact (ENN) search"}
        if has_attr_filters:
            return {'exact': False, 'candidateFactor': 40, 'estimate': estimate, 'selectivity': sel,
                    'reason': 'attribute filters narrow the set further → ANN with numCandidates = 40 × limit'}
        return {'exact': False, 'candidateFactor': 20, 'estimate': estimate, 'selectivity': sel,
                'reason': 'category pre-filter is broad → ANN, numCandidates = 20 × limit'}

    async def shape_all(self, items: list[dict], persona: dict, prefetched_offers: dict | None = None) -> list[dict]:
        """Shape items for a persona. Pass `prefetched_offers` when offers were already joined (e.g. $lookup)."""
        if not can_see_account_fields(self.profile, persona):
            offers = {}
        elif prefetched_offers is not None:
            offers = prefetched_offers
        else:
            offers = await self.engine.get_offers(persona['accountId'], [i['doc']['sku'] for i in items])
        out = []
        for i in items:
            doc = i['doc']
            s = {**shape_product(self.profile, doc, persona, offers.get(doc['sku'])), 'score': i.get('score')}
            if (doc.get('variantCount') or 0) > 1:
                s['variantCount'] = doc['variantCount']
                s['variantManufacturers'] = doc['variantManufacturers']
            if i.get('why'):
                s['why'] = i['why']
            out.append(s)
        return out

    async def _rerank_items(self, q: str, items: list[dict], limit: int) -> tuple[list[dict], dict | None]:
        """
        Second-stage reranking with a Voyage AI cross-encoder. Items keep their first-stage score;
        `rerankScore` is added. On API failure the first-stage order is kept (search stays available).
        """
        if not self.reranker or len(items) < 2:
            return items[:limit], None
        started = time.monotonic()
        try:
            ranked = await self.reranker.rerank(q, [embedding_text(self.profile, i['doc']) for i in items], limit)
        except Exception as err:  # noqa: BLE001 — degrade to first-stage order
            return items[:limit], {'model': self.reranker.model, 'error': str(err), 'fallback': 'first-stage order'}
        return ([{**items[r['index']], 'rerankScore': to_fixed(r['score'], 4)} for r in ranked],
                {'model': self.reranker.model, 'candidates': len(items), 'returned': len(ranked),
                 'ms': round((time.monotonic() - started) * 1000)})

    async def _identifier_lookup(self, id_: str, persona: dict) -> dict:
        r = await self.engine.find_by_identifier(self.normalize_id(id_))
        return {
            'kind': 'identifier', 'query': id_, 'total': len(r['items']),
            'items': await self.shape_all([{'doc': d, 'score': None} for d in r['items']], persona),
            'facets': [], 'access': access_summary(self.profile, persona), 'debug': r['debug'],
            'note': ('Exact identifier match (deterministic equality lookup — no relevance ranking).' if r['items']
                     else f'No active product has identifier "{id_}".'),
        }

    async def search(self, q: str = '', category: str | None = None, filters: dict | None = None, page: int = 1,
                     persona_id: str | None = None, after: str | None = None) -> dict:
        persona = resolve_persona(self.profile, persona_id)
        if q and self.is_identifier(q):
            return await self._identifier_lookup(q, persona)
        r = await self.engine.keyword_search(q=q, category=category, filters=filters or {}, page=page, page_size=24, after=after)
        return {'kind': 'keyword', 'query': q, 'total': r['total'], 'totalIsLowerBound': bool(r.get('totalIsLowerBound')),
                'familyTotal': r.get('familyTotal'), 'familyTotalIsLowerBound': r.get('familyTotalIsLowerBound'), 'page': page,
                'nextPageToken': r.get('nextPageToken'),
                'items': await self.shape_all(r['items'], persona), 'facets': r['facets'],
                'access': access_summary(self.profile, persona), 'debug': r['debug']}

    async def autocomplete(self, q: str | None) -> dict:
        q = (q or '').strip()
        return await self.engine.autocomplete(q) if len(q) >= 2 else {'items': []}

    def _blocked_term(self, q: str):
        lower = q.lower()
        return next((t for t in (self.profile.get('contentPolicy') or {}).get('semanticBlockedTerms') or [] if t in lower), None)

    async def semantic(self, q: str = '', category: str | None = None, filters: dict | None = None,
                       persona_id: str | None = None, limit: int = 12, rerank: bool | None = None) -> dict:
        filters = filters or {}
        persona = resolve_persona(self.profile, persona_id)
        if not q.strip():
            return {'kind': 'semantic', 'items': [], 'total': 0, 'note': 'Describe the product characteristics you are looking for.'}
        if self.is_identifier(q):
            return {**(await self._identifier_lookup(q, persona)),
                    'note': 'Looks like an exact identifier — used exact lookup instead of vector similarity.'}
        if self._blocked_term(q):
            return {'kind': 'semantic', 'blocked': True, 'items': [], 'total': 0,
                    'note': self.profile['contentPolicy']['blockedMessage'], 'access': access_summary(self.profile, persona)}
        use_rerank = bool(self.reranker) and rerank is not False
        query_vector, plan = await asyncio.gather(self.embedder.embed_query(q), self.vector_plan(category, filters))
        r = await self.engine.vector_search(query_vector=query_vector, category=category, filters=filters,
                                         limit=limit * self._rerank_depth if use_rerank else limit, plan=plan)
        if use_rerank:
            ranked, rerank_debug = await self._rerank_items(q, r['items'], limit)
        else:
            ranked = r['items'][:limit]
            rerank_debug = {'model': self.reranker.model, 'skipped': 'disabled for this request'} if self.reranker else None
        q_toks = uniq(t for t in tokenize(q) if t not in STOP)
        q_concepts = set(concepts_in(self.profile, q))
        items = []
        for i in ranked:
            doc = i['doc']
            text = embedding_text(self.profile, doc)
            d_toks = set(tokenize(text))
            attrs = doc.get('attributes') or {}
            evidence = [attrs.get('packageDescription'), attrs.get('presentation'), attrs.get('supplyType'),
                        attrs.get('storageTemperature'), *(doc.get('handlingFlags') or [])]
            items.append({**i, 'why': {
                'similarity': to_fixed(i['score'], 4),
                **({'rerankScore': i['rerankScore']} if i.get('rerankScore') is not None else {}),
                'matchedTerms': [t for t in q_toks if t in d_toks],
                'matchedConcepts': [c for c in concepts_in(self.profile, text) if c in q_concepts] if self.embedder.simulated else [],
                'evidence': [e for e in evidence if e][:4],
            }})
        return {
            'kind': 'semantic', 'query': q, 'total': len(items), 'items': await self.shape_all(items, persona),
            'filtersApplied': {'category': category or None, **filters},
            'access': access_summary(self.profile, persona),
            'debug': {**r['debug'], 'embeddedWith': self.embedder.label, 'embeddedText': 'query text only (input_type=query)',
                      **({'rerank': rerank_debug} if rerank_debug else {})},
            'note': 'Similarity is a discovery signal only. It does not establish equivalence, substitutability, clinical suitability, '
                    'compatibility or safety. Verify SKU and attributes.',
        }

    async def hybrid(self, q: str, category: str | None = None, filters: dict | None = None, persona_id: str | None = None,
                     limit: int = 6, intents: list[dict] | None = None, query_vector: list[float] | None = None,
                     rerank: bool | None = None) -> dict:
        """
        Hybrid retrieval for RAG: one $rankFusion round trip when the cluster supports it (8.0+),
        otherwise results-only $vectorSearch + $search (no facets/count) fused with RRF in app code.
        `rerank`: None = server default (on when a reranker is configured); False skips the rerank stage.
        """
        filters = filters or {}
        persona = resolve_persona(self.profile, persona_id)
        if query_vector is not None:
            plan = await self.vector_plan(category, filters)
        else:
            query_vector, plan = await asyncio.gather(self.embedder.embed_query(q), self.vector_plan(category, filters))
        lexical_query = keywordify(q)
        weights = {'vector': 1, 'keyword': 1, 'attributes': 1, **((self.profile.get('rag') or {}).get('hybridWeights') or {})}
        intent_list = [{'path': i['path'], 'value': i['value']} for i in intents or []]
        common = {'category': category, 'filters': filters}
        use_rerank = bool(self.reranker) and rerank is not False
        fetch_limit = limit * self._rerank_depth if use_rerank else limit
        if self.engine.hybrid_search:
            r = await self.engine.hybrid_search(q=q, lexical_query=lexical_query, query_vector=query_vector, limit=fetch_limit, plan=plan,
                                                weights=weights, intents=intent_list, **common)
            items = [{'doc': i['doc'], 'score': i['score'], 'via': i['via']} for i in r['items']]
            debug = {**r['debug'], 'lexicalQuery': lexical_query, 'weights': weights, 'intents': intent_list}
        else:
            n = fetch_limit * COLLAPSE

            async def no_intents():
                return {'items': []}
            v, k, a = await asyncio.gather(
                self.engine.vector_search(query_vector=query_vector, limit=n, plan=plan, **common),
                self.engine.keyword_results(q=lexical_query, limit=n, **common),
                self.engine.intent_results(intent_list, limit=n, **common) if intent_list else no_intents(),
            )
            fused = [{'doc': f['item']['doc'], 'score': to_fixed(f['rrf'], 5), 'via': f['via']} for f in fuse([
                {'name': 'vector', 'items': v['items'], 'weight': weights['vector']},
                {'name': 'keyword', 'items': k['items'], 'weight': weights['keyword']},
                {'name': 'attributes', 'items': a['items'], 'weight': weights['attributes']},
            ], n)]
            key = (self.profile.get('search') or {}).get('collapseField')
            items = collapse_items(fused, key, fetch_limit) if key else fused[:fetch_limit]
            where = 'MongoDB Atlas' if self.engine.mode == 'atlas' else 'Local mock'
            debug = {'executedBy': f'{where} — 2 parallel queries, weighted reciprocal rank fusion in app code (k=60)',
                     'roundTrips': 3 if intent_list else 2, 'lexicalQuery': lexical_query, 'weights': weights, 'intents': intent_list,
                     'vector': v['debug'], 'keyword': k['debug'], **({'attributes': a['debug']} if a.get('debug') else {})}
        if use_rerank:
            items, rerank_debug = await self._rerank_items(q, items, limit)
        else:
            items = items[:limit]
            rerank_debug = {'model': self.reranker.model, 'skipped': 'disabled for this request'} if self.reranker else None
        if rerank_debug:
            debug = {**debug, 'rerank': rerank_debug}
        shaped = await self.shape_all([{'doc': i['doc'], 'score': i['score']} for i in items], persona)
        return {
            'items': [{**s, 'retrievedVia': items[n]['via'], 'rrf': items[n]['score'],
                       **({'rerankScore': items[n]['rerankScore']} if items[n].get('rerankScore') is not None else {})}
                      for n, s in enumerate(shaped)],
            'access': access_summary(self.profile, persona), 'plan': plan, 'debug': debug,
        }

    async def product(self, sku: str, persona_id: str | None = None) -> dict | None:
        persona = resolve_persona(self.profile, persona_id)
        r = await self.engine.find_by_identifier(self.normalize_id(sku))
        if not r['items']:
            return None
        [shaped] = await self.shape_all([{'doc': r['items'][0]}], persona)
        cat = category_by_id(self.profile, shaped.get('category'))
        return {'product': shaped, 'categoryLabel': (cat or {}).get('label'), 'attributeDefs': (cat or {}).get('attributes') or [],
                'access': access_summary(self.profile, persona), 'debug': r['debug']}

    async def categories(self) -> dict:
        r = await self.engine.category_counts()
        counts = {x['category']: x['count'] for x in r['items']}
        return {'items': [{'id': c['id'], 'label': c['label'], 'description': c.get('description'), 'count': counts.get(c['id'], 0)}
                          for c in self.profile['categories']], 'debug': r['debug']}

    async def under(self, sku: str | None) -> dict:
        raw = await self.engine.raw_document(sku.upper()) if sku else None
        text = embedding_text(self.profile, raw) if raw else None
        if raw and isinstance(raw.get('embedding'), list):
            e = raw['embedding']
            raw['embedding'] = [*(to_fixed(x, 4) for x in e[:6]), f'… {len(e) - 6} more']
        fmt = storage_format(self.env) if self.mode == 'atlas' else 'array (mock, in memory)'
        dims = self.embedder.dims
        return {
            'status': self.status, 'document': raw, 'embeddingText': text,
            'indexes': {'search': search_index_definition(self.profile), 'vector': vector_index_definition(self.profile, dims)},
            'validator': build_json_schema(self.profile), 'stats': await self.engine.stats(),
            'embeddingStorage': {
                'format': fmt,
                'approxBytesPerVector': {'binData': approx_vector_bytes(dims, 'binData'), 'array': approx_vector_bytes(dims, 'array')},
            },
            'hybrid': ({'serverVersion': self.engine.serverVersion, 'rankFusion': self.engine.server_fusion} if self.mode == 'atlas'
                       else {'rankFusion': False, 'note': 'mock mode fuses in app code'}),
        }


_DEFAULT = object()


async def create_catalog_service(profile: dict, env: Mapping[str, str] | None = None, reranker=_DEFAULT) -> CatalogService:
    env = os.environ if env is None else env
    mode = (env.get('DATA_MODE') or 'mock').lower()
    embedder = create_embedder(profile, env)
    embedding_check = {'ok': True, 'reason': 'mock mode embeds the catalog at startup with the active model'}
    if mode == 'atlas':
        from .engines.atlas import create_atlas_engine
        engine = await create_atlas_engine(profile, env)
        embedding_check = check_embedding_compatibility(await engine.embedding_info(), embedder)
        if embedding_check.get('fatal'):
            await engine.close()
            raise RuntimeError(f"Embedding mismatch: {embedding_check['reason']}")
        if not embedding_check['ok']:
            print(f"⚠ Embedding mismatch: {embedding_check['reason']}", file=sys.stderr)
    else:
        data = generate_catalog(profile, count=int(env.get('SEED_COUNT') or profile['catalog']['defaultSeedCount']))
        await embed_products(profile, embedder, data['products'])
        engine = create_mock_engine(profile, data)
    svc = CatalogService(profile, env, mode, embedder, engine, create_reranker(env) if reranker is _DEFAULT else reranker)
    svc.set_status(embeddingCheck=embedding_check)
    return svc
