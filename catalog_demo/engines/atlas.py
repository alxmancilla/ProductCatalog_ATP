"""Atlas engine: runs real $search / $vectorSearch / $rankFusion / aggregation against MongoDB Atlas."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import os
from typing import Mapping

from ..access import public_projection
from ..families import FAMILIES_COLLECTION, family_key
from ..pipelines import (INDEX, autocomplete_pipeline, category_counts_pipeline, facet_defs, family_best_variants_pipeline, family_pipeline,
                         identifier_query, intent_results_pipeline, keyword_pipeline, keyword_results_pipeline,
                         rank_fusion_pipeline, set_active_indexes, vector_pipeline)
from ..vectors import vector_to_array


def db_name_for(profile: dict, env: Mapping[str, str]) -> str:
    return env.get('MONGODB_DB') or f"catalog_demo_{profile['id'].replace('-', '_')}"


def _shown(pipeline):
    """Copy of a pipeline with query vectors replaced by a short placeholder (for the debug panel)."""
    def walk(o):
        if isinstance(o, dict):
            return {k: (f'<{len(v)} floats>' if k == 'queryVector' and isinstance(v, list) else walk(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(x) for x in o]
        return o
    return walk(pipeline)


def _tag(pipeline):
    return {'executedBy': 'MongoDB Atlas', 'pipeline': pipeline}


def _split_score(rows):
    return [{'doc': {k: v for k, v in r.items() if k != 'score'}, 'score': r.get('score')} for r in rows]


def client_options(env: Mapping[str, str]) -> dict:
    compressors = [x.strip() for x in (env.get('MONGODB_COMPRESSORS') or 'zlib').split(',') if x.strip() and x.strip() != 'none']
    # Single long-running demo server, low concurrency (a presenter + a few viewers):
    # - maxPoolSize: driver default (100) is ample; no override.
    # - minPoolSize 2: keep two warm connections so the first click after idle doesn't pay TCP+TLS+auth.
    # - compressors: zlib is built into Python; worthwhile when the app runs far from the cluster.
    #   Set MONGODB_COMPRESSORS=none when co-located in the same region.
    # - serverSelectionTimeoutMS 8000: fail fast at startup if the cluster is unreachable.
    # - timeoutMS 5000: client-side operation timeout for every query (the driver also sends it to the server as
    #   maxTimeMS), so a slow $search / $vectorSearch can't hold a connection indefinitely. 0 disables it.
    # - tz_aware: dates come back as aware UTC datetimes.
    return {
        'minPoolSize': int(env.get('MONGODB_MIN_POOL_SIZE') or 2),
        'serverSelectionTimeoutMS': 8000,
        'timeoutMS': int(env.get('MONGODB_TIMEOUT_MS') or 5000),
        'tz_aware': True,
        **({'compressors': compressors} if compressors else {}),
    }


class AtlasEngine:
    mode = 'atlas'

    def __init__(self, profile: dict, env: Mapping[str, str]):
        self.profile = profile
        self.env = env
        self.hybrid_search = None
        self._refresh_task: asyncio.Task | None = None

    async def _connect(self):
        from pymongo import AsyncMongoClient
        env, profile = self.env, self.profile
        public_uri = env.get('MONGODB_URI_PUBLIC') or env.get('MONGODB_URI')
        account_uri = env.get('MONGODB_URI_ACCOUNT') or public_uri
        if not public_uri:
            raise ValueError('DATA_MODE=atlas requires MONGODB_URI_PUBLIC (+ MONGODB_URI_ACCOUNT) or MONGODB_URI')
        self.leastPrivilege = bool(env.get('MONGODB_URI_PUBLIC') and env.get('MONGODB_URI_ACCOUNT')
                                   and env['MONGODB_URI_PUBLIC'] != env['MONGODB_URI_ACCOUNT'])
        options = client_options(env)
        # Two clients = a database-enforced access boundary:
        #  - public client  (catalog_public_app):  find on products, product_families + catalog_meta only. Serves ALL catalog
        #    and search queries. It cannot read offers/account lists even if application code is wrong.
        #  - account client (catalog_account_app): additionally find on offers + account_lists. Used ONLY
        #    after the server has resolved an entitled persona.
        # With only MONGODB_URI set, both point to the same client (single-user fallback, labelled in status).
        self.client = AsyncMongoClient(public_uri, appname='catalog-discovery-demo-public', **options)
        self.accountClient = (AsyncMongoClient(account_uri, appname='catalog-discovery-demo-account', **{**options, 'minPoolSize': 1})
                              if self.leastPrivilege else self.client)
        await self.client.aconnect()
        if self.leastPrivilege:
            await self.accountClient.aconnect()
        db_name = db_name_for(profile, env)
        self.db = self.client[db_name]
        self.account_db = self.accountClient[db_name]
        self.products = self.db['products']
        self.families = self.db[FAMILIES_COLLECTION]
        self.offers = self.account_db[(profile.get('accountData') or {}).get('collection') or 'offers']
        self.account_products = self.account_db['products']
        # $rankFusion needs MongoDB 8.0+. HYBRID_FUSION=server|app overrides detection.
        info = await self.db.command('buildInfo')
        self.serverVersion = info['version']
        self.server_fusion = (env.get('HYBRID_FUSION') or ('server' if int(self.serverVersion.split('.')[0]) >= 8 else 'app')) == 'server'
        if self.server_fusion:
            self.hybrid_search = self._hybrid_search

        # Blue/green search indexes: follow the active-index pointer written by scripts/create_indexes.py.
        self.meta = self.db['catalog_meta']
        self.vector_mode = 'app'
        self.active_indexes = {**INDEX, 'source': 'defaults (no catalog_meta pointer)'}
        await self.refresh_indexes()
        self._refresh_task = asyncio.create_task(self._refresh_loop(int(env.get('INDEX_POINTER_REFRESH_MS') or 30000) / 1000))
        return self

    async def refresh_indexes(self):
        try:
            doc = await self.meta.find_one({'_id': 'activeIndexes'})
        except Exception:
            doc = None
        if doc and doc.get('search') and doc.get('vector'):
            set_active_indexes(doc['search'], doc['vector'], doc.get('familySearch'))
            # The active vector index decides the query shape: queryVector (app) or query text (autoEmbed).
            self.vector_mode = doc.get('vectorMode') or 'app'
            self.active_indexes = {'search': doc['search'], 'vector': doc['vector'], 'familySearch': doc.get('familySearch'),
                                   'vectorMode': self.vector_mode, 'vectorModel': doc.get('vectorModel'),
                                   'activatedAt': doc.get('activatedAt'),
                                   'previous': doc.get('previous'), 'source': 'catalog_meta.activeIndexes'}

    async def _refresh_loop(self, every_s: float):
        while True:
            await asyncio.sleep(every_s)
            with contextlib.suppress(Exception):
                await self.refresh_indexes()

    async def close(self):
        if self._refresh_task:
            self._refresh_task.cancel()
        await self.client.close()
        if self.accountClient is not self.client:
            await self.accountClient.close()

    async def _agg(self, coll, pipeline):
        return await (await coll.aggregate(pipeline)).to_list()

    async def keyword_search(self, q: str = '', category=None, filters=None, page: int = 1, page_size: int = 24, after=None, **_):
        pipeline = keyword_pipeline(self.profile, q=q, category=category, filters=filters, page=page, page_size=page_size, after=after)
        defs = facet_defs(self.profile, category)
        by_family = bool(family_key(self.profile))
        rows = await self._agg(self.families if by_family else self.products, pipeline)
        first = rows[0] if rows else {}
        docs, meta = first.get('docs') or [], first.get('meta') or []
        m = meta[0] if meta else {'count': {'total': 0}, 'facet': {}}
        count = m.get('count') or {}
        lower = count.get('lowerBound')
        total = lower if lower is not None else count.get('total', len(docs))
        out = {
            'total': int(total),
            'totalIsLowerBound': lower is not None and int(lower) >= 1000,
        }
        debug = {**_tag(pipeline), 'roundTrips': 1}
        if by_family and q and docs:
            # Step 2: most relevant SKU per family on this page (bounded to the page's families).
            key = family_key(self.profile)
            vp = family_best_variants_pipeline(self.profile, q, [d[key] for d in docs], category, filters)
            best = {v[key]: v for v in await self._agg(self.products, vp)}
            docs = [{**best[d[key]], **{k: d[k] for k in ('score', 'pageToken', 'variantCount', 'variantManufacturers') if k in d}}
                    if d[key] in best else d for d in docs]
            debug = {'executedBy': 'MongoDB Atlas', 'roundTrips': 2, 'pipeline': pipeline, 'variantPipeline': vp}
        if by_family:
            # Totals, facet counts and pages are per family (product_families); no grouping window.
            out['familyTotal'], out['familyTotalIsLowerBound'] = out['total'], out['totalIsLowerBound']
        out.update({
            'items': [{'doc': {k: v for k, v in d.items() if k not in ('score', 'pageToken')}, 'score': d.get('score') if q else None}
                      for d in docs],
            'nextPageToken': docs[-1].get('pageToken') if len(docs) == page_size else None,
            'facets': [{**d, 'buckets': [{'value': str(b['_id']), 'count': b['count']}
                                         for b in ((m.get('facet') or {}).get(f'f{i}') or {}).get('buckets', [])]}
                       for i, d in enumerate(defs)],
            'debug': debug,
        })
        return out

    async def autocomplete(self, q: str):
        pipeline = autocomplete_pipeline(self.profile, q)
        rows = await self._agg(self.products, pipeline)
        seen, items = set(), []
        for r in rows:
            if r.get('name') not in seen:
                seen.add(r.get('name'))
                items.append(r)
        return {'items': items, 'debug': _tag(pipeline)}

    async def keyword_results(self, **opts):
        pipeline = keyword_results_pipeline(self.profile, **opts)
        return {'items': _split_score(await self._agg(self.products, pipeline)), 'debug': _tag(pipeline)}

    async def intent_results(self, intents, **opts):
        pipeline = intent_results_pipeline(self.profile, intents, **opts)
        return {'items': _split_score(await self._agg(self.products, pipeline)), 'debug': _tag(pipeline)}

    async def vector_search(self, **opts):
        pipeline = vector_pipeline(self.profile, **opts)
        rows = await self._agg(self.products, pipeline)
        return {'items': _split_score(rows), 'debug': {'executedBy': 'MongoDB Atlas Vector Search', 'plan': opts.get('plan'), 'pipeline': _shown(pipeline)}}

    async def _hybrid_search(self, **opts):
        """Single-round-trip hybrid retrieval; only enabled when the server supports $rankFusion."""
        pipeline = rank_fusion_pipeline(self.profile, **opts)
        rows = await self._agg(self.products, pipeline)
        items = []
        for r in rows:
            details = (r.get('scoreDetails') or {}).get('details') or []
            items.append({'doc': {k: v for k, v in r.items() if k not in ('score', 'scoreDetails')}, 'score': r.get('score'),
                          'via': [f"{d['inputPipelineName']} #{d['rank']}" for d in details if isinstance(d.get('rank'), (int, float))]})
        return {'items': items, 'debug': {'executedBy': f'MongoDB Atlas $rankFusion (server {self.serverVersion})', 'roundTrips': 1, 'pipeline': _shown(pipeline)}}

    async def find_by_identifier(self, id_: str):
        q = identifier_query(self.profile, id_)
        items = await self.products.find(q, projection=public_projection(self.profile)).limit(5).to_list()
        return {'items': items, 'debug': {'executedBy': 'MongoDB Atlas (indexed find)', 'find': q}}

    async def by_skus(self, skus: list[str]):
        return await self.products.find({'_id': {'$in': skus}, 'status': 'active'}, projection=public_projection(self.profile)).to_list()

    async def family_with_offers(self, product_id: str, account_id: str | None):
        pipeline = family_pipeline(self.profile, product_id, account_id, self.offers.name)
        # $lookup into offers requires the account client; anonymous requests stay on the public client.
        rows = await self._agg(self.account_products if account_id else self.products, pipeline)
        return {
            'items': [{k: v for k, v in r.items() if k != 'offer'} for r in rows],
            'offers': {r['sku']: r['offer'][0] for r in rows if r.get('offer')},
            'debug': {'executedBy': f"MongoDB Atlas (1 aggregation{': indexed $match + $lookup offers, account client' if account_id else ', public client'})",
                      'roundTrips': 1, 'pipeline': pipeline},
        }

    async def family(self, product_id: str):
        q = {'productId': product_id, 'status': 'active'}
        items = await self.products.find(q, projection=public_projection(self.profile)).sort('_id', 1).limit(200).to_list()
        return {'items': items, 'debug': {'executedBy': 'MongoDB Atlas (indexed find on productId)', 'find': q}}

    async def get_account_list(self, account_id: str, type_: str):
        return await self.account_db['account_lists'].find_one({'accountId': account_id, 'type': type_})

    async def get_offers(self, account_id: str, skus: list[str]) -> dict:
        rows = await self.offers.find({'accountId': account_id, 'sku': {'$in': skus}}).to_list()
        return {o['sku']: o for o in rows}

    async def category_counts(self):
        pipeline = category_counts_pipeline()
        rows = await self._agg(self.products, pipeline)
        return {'items': [{'category': r['_id'], 'count': r['count']} for r in rows], 'debug': _tag(pipeline)}

    async def raw_document(self, sku: str):
        doc = await self.products.find_one({'_id': sku})
        if doc and doc.get('embedding') is not None:
            doc['embedding'] = vector_to_array(doc['embedding'])
        return copy.deepcopy(doc)

    async def embedding_info(self) -> dict | None:
        """Embedding metadata of a stored product (the vectors queries will be compared with)."""
        doc = await self.products.find_one({'status': 'active'}, projection={'_id': 0, 'embeddingMeta': 1})
        meta = (doc or {}).get('embeddingMeta')
        return {'model': meta.get('model'), 'dims': meta.get('dims')} if meta else None

    async def stats(self):
        return {'products': await self.products.estimated_document_count(), 'offers': await self.offers.estimated_document_count()}


async def create_atlas_engine(profile: dict, env: Mapping[str, str] | None = None) -> AtlasEngine:
    env = os.environ if env is None else env
    return await AtlasEngine(profile, env)._connect()
