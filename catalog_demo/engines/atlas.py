"""Atlas engine: runs real $search / $vectorSearch / $rankFusion / aggregation against MongoDB Atlas."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import os
from typing import Mapping

from ..access import public_projection
from ..atp import (CAPACITY_COLLECTION, RELEASES_COLLECTION, RESERVATIONS_COLLECTION, SUMMARY_FIELD as ATP_SUMMARY,
                   collection_name as atp_collection, release_update, reserve_update, sale_update, slot_update)
from ..cart import CART_COLLECTION, ORDERS_COLLECTION, adjust_update, checkout_update, slot_adjust
from ..families import FAMILIES_COLLECTION, family_key, refresh_families
from ..pipelines import (INDEX, autocomplete_pipeline, category_counts_pipeline, facet_defs, family_best_variants_pipeline, family_pipeline,
                         identifier_query, intent_results_pipeline, keyword_pipeline, keyword_results_pipeline,
                         rank_fusion_pipeline, set_active_indexes, vector_pipeline)
from ..vectors import vector_to_array


class _Abort(Exception):
    """Abort a transaction with a reason (and optionally the cart line that caused it)."""

    def __init__(self, reason: str, line_id: str | None = None):
        super().__init__(reason)
        self.reason, self.line_id = reason, line_id


def _release_marker(hold: dict, reason: str, now) -> dict:
    """Marks a hold as handled, so the change stream's release (which inserts the same _id) becomes a no-op."""
    from datetime import timedelta
    return {'_id': hold['_id'], 'sku': hold['sku'], 'locationId': hold['locationId'], 'qty': hold['qty'], 'reason': reason,
            'releasedAt': now, 'expiresAt': now + timedelta(days=7)}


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
        self._writer_client = None
        self._writer_db = None
        self._stream_client = None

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
        sim = (env.get('INVENTORY_SIMULATION') or ('off' if (env.get('AUTH_MODE') or 'demo').lower() == 'oidc' else 'on')).lower()
        if (profile.get('fulfillment') or {}).get('locations') and sim not in ('off', 'false', '0'):
            await self._writer()  # connect now: a bad URI or DNS problem shows up at startup, not on the first click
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
        if self._writer_client is not None and self._writer_client is not self.client:
            await self._writer_client.close()
        if self._stream_client is not None:
            await self._stream_client.close()

    async def _agg(self, coll, pipeline):
        return await (await coll.aggregate(pipeline)).to_list()

    async def keyword_search(self, q: str = '', category=None, filters=None, page: int = 1, page_size: int = 24, after=None, pins=None, **_):
        pipeline = keyword_pipeline(self.profile, q=q, category=category, filters=filters, page=page, page_size=page_size, after=after, pins=pins)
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

    # ------------------------------ inventory (ATP) ------------------------------

    @property
    def stock_db(self):
        """Where stock is read from. With `fulfillment.requiresAccount` (stock is restricted data, e.g. Masters) the
        account client reads it, so the public database user needs no access to inventory or holds at all."""
        return self.account_db if (self.profile.get('fulfillment') or {}).get('requiresAccount') else self.db

    @property
    def inventory(self):
        return self.stock_db[atp_collection(self.profile)]

    async def _writer(self):
        """Inventory writes (simulated POS sales / reservations) use a write-capable user, connected at startup.
        In production this is the order/inventory service, not the catalog app."""
        if self._writer_db is None:
            from pymongo import AsyncMongoClient
            uri = self.env.get('MONGODB_URI_INVENTORY') or self.env.get('MONGODB_URI_WRITER') or self.env.get('MONGODB_URI')
            if not uri:
                raise RuntimeError('Inventory simulation needs MONGODB_URI_INVENTORY, MONGODB_URI_WRITER or MONGODB_URI')
            if uri == (self.env.get('MONGODB_URI_PUBLIC') or self.env.get('MONGODB_URI')):
                # Single-user setup: reuse the app's connection (no second pool, no second DNS/SRV lookup).
                self._writer_client = self.client
            else:
                self._writer_client = AsyncMongoClient(uri, appname='catalog-discovery-inventory', **{**client_options(self.env), 'minPoolSize': 1})
                await self._writer_client.aconnect()
            self._writer_db = self._writer_client[db_name_for(self.profile, self.env)]
        return self._writer_db

    async def stream_db(self):
        """Database handle for change streams, on its own client WITHOUT the per-operation timeout: a change stream is a
        long-lived cursor that waits for events, so the API's timeoutMS would keep killing and reopening it."""
        if self._stream_client is None:
            from pymongo import AsyncMongoClient
            uri = self.env.get('MONGODB_URI_INVENTORY') or self.env.get('MONGODB_URI_WRITER') or self.env.get('MONGODB_URI')
            self._stream_client = AsyncMongoClient(uri, appname='catalog-discovery-change-streams',
                                                   **{**client_options(self.env), 'timeoutMS': 0, 'minPoolSize': 0})
            await self._stream_client.aconnect()
        return self._stream_client[db_name_for(self.profile, self.env)]

    async def get_inventory(self, skus: list[str]) -> dict:
        q = {'sku': {'$in': skus}}
        rows = await self.inventory.find(q).to_list()
        return {'items': rows, 'debug': {'executedBy': 'MongoDB Atlas (indexed find on inventory.sku)', 'find': q}}

    async def _transaction(self, txn):
        """Run `txn(session)` as a transaction with explicit guarantees: snapshot reads, majority writes, primary.
        with_transaction retries transient write conflicts (two shoppers on one document) within the client timeout."""
        from pymongo import ReadPreference, WriteConcern
        from pymongo.read_concern import ReadConcern
        async with self._writer_client.start_session() as session:
            return await session.with_transaction(txn, read_concern=ReadConcern('snapshot'),
                                                  write_concern=WriteConcern('majority'), read_preference=ReadPreference.PRIMARY)

    async def reserve(self, sku: str, location_id: str, qty: int, slot: dict | None = None, hold: dict | None = None,
                      cart: dict | None = None) -> dict:
        from pymongo import ReturnDocument
        from pymongo.errors import DuplicateKeyError
        flt, update = reserve_update(qty)
        flt = {'_id': f'{location_id}:{sku}', **flt}
        db = await self._writer()
        inv = db[atp_collection(self.profile)]
        if slot and qty > slot['limit']:
            return {'failed': 'capacity'}
        sflt, supd = slot_update(slot, qty) if slot else (None, None)
        cflt = cupd = None
        if cart:
            # Bounded cart: the filter only matches while the cart has room; a full cart makes the upsert's insert collide
            # on _id (duplicate key) — the same trick as the pickup slots.
            base = {k: v for k, v in cart['base'].items() if k != '_id'}
            cflt = {'_id': cart['_id'], f"items.{cart['maxItems'] - 1}": {'$exists': False}}
            cupd = {'$push': {'items': cart['line']}, '$set': {'updatedAt': cart['line']['addedAt'], 'expiresAt': cart['expiresAt']},
                    '$setOnInsert': base}

        async def txn(session):
            doc = await inv.find_one_and_update(flt, update, return_document=ReturnDocument.AFTER, session=session)
            if not doc:
                raise _Abort('stock')
            if hold:
                await db[RESERVATIONS_COLLECTION].insert_one(hold, session=session)
            cap = None
            if slot:
                try:
                    cap = await db[CAPACITY_COLLECTION].find_one_and_update(sflt, supd, upsert=True, return_document=ReturnDocument.AFTER,
                                                                            session=session)
                except DuplicateKeyError:
                    raise _Abort('capacity') from None
            if cart:
                try:
                    await db[CART_COLLECTION].update_one(cflt, cupd, upsert=True, session=session)
                except DuplicateKeyError:
                    raise _Abort('cartFull') from None
            return doc, cap

        # Stock, the hold, today's pickup slot (and the cart line) change together or not at all.
        try:
            doc, cap = await self._transaction(txn)
        except _Abort as e:
            return {'failed': e.reason}
        ops = [{'findOneAndUpdate': {'collection': inv.name, 'filter': flt, 'update': update}}]
        if hold:
            ops.append({'insertOne': {'collection': RESERVATIONS_COLLECTION, 'document': {**hold, 'createdAt': '…', 'expiresAt': '…'}}})
        if slot:
            ops.append({'findOneAndUpdate': {'collection': CAPACITY_COLLECTION, 'filter': sflt, 'update': supd, 'upsert': True}})
        if cart:
            ops.append({'updateOne': {'collection': CART_COLLECTION, 'filter': cflt, 'update': {**cupd, '$push': {'items': {'lineId': cart['line']['lineId'], '…': '…'}}},
                                      'upsert': True}})
        return {'doc': doc, 'slot': {'used': cap['used'], 'limit': cap['limit']} if cap else None, 'operation': {'transaction': ops}}

    async def get_holds(self, sku: str) -> list[dict]:
        return await self.stock_db[RESERVATIONS_COLLECTION].find({'sku': sku}).to_list()

    async def expire_holds(self, sku: str) -> dict:
        """Move this SKU's holds into the past; the TTL monitor deletes them and the change stream releases them."""
        from datetime import datetime, timedelta, timezone
        db = await self._writer()
        r = await db[RESERVATIONS_COLLECTION].update_many({'sku': sku}, {'$set': {'expiresAt': datetime.now(timezone.utc) - timedelta(seconds=1)}})
        return {'scheduled': r.modified_count}

    async def clear_holds(self, sku: str) -> None:
        """Remove holds WITHOUT releasing them (demo reset rewrites the inventory anyway). They're marked first, so the
        change stream (which sees the pre-image) skips them."""
        db = await self._writer()
        await db[RESERVATIONS_COLLECTION].update_many({'sku': sku}, {'$set': {'released': 'reset'}})
        await db[RESERVATIONS_COLLECTION].delete_many({'sku': sku})

    async def release_hold(self, hold: dict) -> bool:
        """Give a hold's units and pickup slot back, exactly once: a marker document keyed by the hold's _id is inserted
        in the same transaction, so a redelivered change event hits a duplicate key and changes nothing."""
        from datetime import datetime, timedelta, timezone
        from pymongo.errors import DuplicateKeyError
        db = await self._writer()
        now = datetime.now(timezone.utc)

        async def txn(session):
            await db[RELEASES_COLLECTION].insert_one({'_id': hold['_id'], 'sku': hold['sku'], 'locationId': hold['locationId'],
                                                      'qty': hold['qty'], 'releasedAt': now, 'expiresAt': now + timedelta(days=7)},
                                                     session=session)
            await db[atp_collection(self.profile)].update_one({'_id': f"{hold['locationId']}:{hold['sku']}"}, release_update(hold['qty']),
                                                              session=session)
            if hold.get('slotId'):
                await db[CAPACITY_COLLECTION].update_one({'_id': hold['slotId'], 'used': {'$gte': hold['qty']}},
                                                         {'$inc': {'used': -hold['qty']}}, session=session)
        try:
            await self._transaction(txn)
            return True
        except DuplicateKeyError:
            return False

    async def get_summary(self, sku: str) -> dict | None:
        doc = await self.products.find_one({'_id': sku}, projection={ATP_SUMMARY: 1})
        return (doc or {}).get(ATP_SUMMARY)

    async def pos_sale(self, sku: str, location_id: str, qty: int) -> dict:
        from pymongo import ReturnDocument
        flt, update = {'_id': f'{location_id}:{sku}', 'onHand': {'$gte': qty}}, sale_update(qty)
        db = await self._writer()
        doc = await db[atp_collection(self.profile)].find_one_and_update(flt, update, return_document=ReturnDocument.AFTER)
        return {'doc': doc, 'operation': {'findOneAndUpdate': {'filter': flt, 'update': update}}} if doc else {'failed': 'onHand'}

    # ------------------------------------ merchandising ------------------------------------
    # Search rules (pins per query) are read on the request path with the public client; synonyms are read by the
    # Atlas Search index itself (synonym mapping on the `synonyms` collection). Edits go through the writer.

    async def get_search_rule(self, key: str) -> dict | None:
        return await self.db['search_rules'].find_one({'_id': key})

    async def list_search_rules(self) -> list[dict]:
        return await self.db['search_rules'].find({}).sort('_id', 1).to_list()

    async def set_search_rule(self, key: str, query: str, pins: list[str]) -> None:
        from datetime import datetime, timezone
        db = await self._writer()
        if pins:
            await db['search_rules'].replace_one({'_id': key}, {'_id': key, 'schemaVersion': 1, 'query': query, 'pins': pins,
                                                              'updatedAt': datetime.now(timezone.utc)}, upsert=True)
        else:
            await db['search_rules'].delete_one({'_id': key})

    async def list_synonyms(self) -> list[dict]:
        return await self.db['synonyms'].find({}).sort('_id', 1).to_list()

    async def add_synonym(self, doc: dict) -> None:
        db = await self._writer()
        await db['synonyms'].insert_one(doc)

    async def delete_synonym(self, syn_id: str) -> bool:
        db = await self._writer()
        return (await db['synonyms'].delete_one({'_id': syn_id})).deleted_count == 1

    # ------------------------------------ cart & checkout ------------------------------------

    async def get_cart(self, cart_id: str) -> dict | None:
        db = await self._writer()
        return await db[CART_COLLECTION].find_one({'_id': cart_id})

    async def get_holds_by_ids(self, ids: list[str]) -> dict:
        if not ids:
            return {}
        db = await self._writer()
        return {h['_id']: h for h in await db[RESERVATIONS_COLLECTION].find({'_id': {'$in': ids}}).to_list()}

    async def get_orders(self, account_id: str, limit: int = 5) -> list[dict]:
        db = await self._writer()
        return await db[ORDERS_COLLECTION].find({'accountId': account_id}).sort('placedAt', -1).limit(limit).to_list()

    async def cart_adjust(self, cart_id: str, line: dict, delta: int, expires_at) -> dict:
        """Change a cart line by `delta` units: hold, stock, pickup slot and cart line together, or nothing."""
        from datetime import datetime, timezone
        db = await self._writer()
        now = datetime.now(timezone.utc)
        hflt = {'_id': line['holdId'], 'expiresAt': {'$gt': now}}
        hupd = {'$inc': {'qty': delta}, '$set': {'expiresAt': expires_at}}
        iflt, iupd = adjust_update(delta)
        iflt = {'_id': f"{line['locationId']}:{line['sku']}", **iflt}
        sflt, supd = slot_adjust(line['slotId'], int(line['slotLimit']), delta) if line.get('slotId') else (None, None)
        cflt, cupd = {'_id': cart_id, 'items.lineId': line['lineId']}, {'$inc': {'items.$.qty': delta}, '$set': {'updatedAt': now}}

        async def txn(session):
            if (await db[RESERVATIONS_COLLECTION].update_one(hflt, hupd, session=session)).matched_count != 1:
                raise _Abort('expired')
            if not await db[atp_collection(self.profile)].find_one_and_update(iflt, iupd, session=session):
                raise _Abort('stock')
            if sflt and (await db[CAPACITY_COLLECTION].update_one(sflt, supd, session=session)).matched_count != 1:
                raise _Abort('capacity')
            await db[CART_COLLECTION].update_one(cflt, cupd, session=session)

        try:
            await self._transaction(txn)
        except _Abort as e:
            return {'ok': False, 'failed': e.reason}
        ops = [{'updateOne': {'collection': RESERVATIONS_COLLECTION, 'filter': {**hflt, 'expiresAt': {'$gt': '$$NOW'}}, 'update': {**hupd, '$set': {'expiresAt': '…'}}}},
               {'findOneAndUpdate': {'collection': atp_collection(self.profile), 'filter': iflt, 'update': iupd}},
               *([{'updateOne': {'collection': CAPACITY_COLLECTION, 'filter': sflt, 'update': supd}}] if sflt else []),
               {'updateOne': {'collection': CART_COLLECTION, 'filter': cflt, 'update': {**cupd, '$set': {'updatedAt': '…'}}}}]
        return {'ok': True, 'operation': {'transaction': ops}}

    async def cart_remove(self, cart_id: str, line: dict) -> dict:
        """Remove a line and give its units back now. The release marker makes the change stream's later release a no-op."""
        from datetime import datetime, timezone
        db = await self._writer()
        now = datetime.now(timezone.utc)

        async def txn(session):
            released = False
            hold = await db[RESERVATIONS_COLLECTION].find_one({'_id': line['holdId']}, session=session)
            if hold:
                if not await db[RELEASES_COLLECTION].find_one({'_id': hold['_id']}, session=session):
                    await db[RELEASES_COLLECTION].insert_one(_release_marker(hold, 'removed from cart', now), session=session)
                    await db[atp_collection(self.profile)].update_one({'_id': f"{hold['locationId']}:{hold['sku']}"},
                                                                      release_update(hold['qty']), session=session)
                    if hold.get('slotId'):
                        await db[CAPACITY_COLLECTION].update_one({'_id': hold['slotId'], 'used': {'$gte': hold['qty']}},
                                                                 {'$inc': {'used': -hold['qty']}}, session=session)
                    released = True
                await db[RESERVATIONS_COLLECTION].delete_one({'_id': hold['_id']}, session=session)
            await db[CART_COLLECTION].update_one({'_id': cart_id}, {'$pull': {'items': {'lineId': line['lineId']}}, '$set': {'updatedAt': now}},
                                                 session=session)
            return released

        released = await self._transaction(txn)
        ops = [{'insertOne': {'collection': RELEASES_COLLECTION, 'document': {'_id': line['holdId'], 'reason': 'removed from cart'}}},
               {'updateOne': {'collection': atp_collection(self.profile), 'filter': {'_id': f"{line['locationId']}:{line['sku']}"},
                              'update': release_update(line['qty'])}},
               {'deleteOne': {'collection': RESERVATIONS_COLLECTION, 'filter': {'_id': line['holdId']}}},
               {'updateOne': {'collection': CART_COLLECTION, 'filter': {'_id': cart_id}, 'update': {'$pull': {'items': {'lineId': line['lineId']}}}}}]
        return {'released': released, 'operation': {'transaction': ops if released else ops[2:]}}

    async def checkout(self, cart_id: str, lines: list[dict], order: dict, now) -> dict:
        """One transaction: every hold still valid → held units become sales → order written → cart deleted."""
        from pymongo.errors import DuplicateKeyError
        db = await self._writer()
        inv = db[atp_collection(self.profile)]

        async def txn(session):
            for x in lines:
                hold = await db[RESERVATIONS_COLLECTION].find_one({'_id': x['holdId'], 'expiresAt': {'$gt': now}}, session=session)
                if not hold:
                    raise _Abort('expired', x['lineId'])
                flt, upd = checkout_update(hold['qty'])
                if not await inv.find_one_and_update({'_id': f"{x['locationId']}:{x['sku']}", **flt}, upd, session=session):
                    raise _Abort('stock', x['lineId'])
                try:  # the hold is consumed, not released: mark it so the change stream on the delete below does nothing
                    await db[RELEASES_COLLECTION].insert_one(_release_marker(hold, 'checkout', now), session=session)
                except DuplicateKeyError:
                    raise _Abort('expired', x['lineId']) from None
                await db[RESERVATIONS_COLLECTION].delete_one({'_id': hold['_id']}, session=session)
            await db[ORDERS_COLLECTION].insert_one(order, session=session)
            await db[CART_COLLECTION].delete_one({'_id': cart_id}, session=session)

        try:
            await self._transaction(txn)
        except _Abort as e:
            return {'ok': False, 'failed': e.reason, 'lineId': e.line_id}
        ops = []
        for x in lines:
            flt, upd = checkout_update(x['qty'])
            ops += [{'findOne': {'collection': RESERVATIONS_COLLECTION, 'filter': {'_id': x['holdId'], 'expiresAt': {'$gt': '$$NOW'}}}},
                    {'findOneAndUpdate': {'collection': atp_collection(self.profile), 'filter': {'_id': f"{x['locationId']}:{x['sku']}", **flt},
                                          'update': upd}},
                    {'insertOne': {'collection': RELEASES_COLLECTION, 'document': {'_id': x['holdId'], 'reason': 'checkout'}}},
                    {'deleteOne': {'collection': RESERVATIONS_COLLECTION, 'filter': {'_id': x['holdId']}}}]
        ops += [{'insertOne': {'collection': ORDERS_COLLECTION, 'document': {'_id': order['_id'], '…': '…'}}},
                {'deleteOne': {'collection': CART_COLLECTION, 'filter': {'_id': cart_id}}}]
        return {'ok': True, 'operation': {'transaction': ops}}

    async def get_capacity(self, ids: list[str]) -> dict:
        return {d['_id']: d for d in await self.stock_db[CAPACITY_COLLECTION].find({'_id': {'$in': ids}}).to_list()}

    async def reset_capacity(self, ids: list[str]) -> None:
        db = await self._writer()
        await db[CAPACITY_COLLECTION].delete_many({'_id': {'$in': ids}})

    async def replace_inventory(self, docs: list[dict]) -> None:
        from pymongo import ReplaceOne
        db = await self._writer()
        await db[atp_collection(self.profile)].bulk_write([ReplaceOne({'_id': d['_id']}, d, upsert=True) for d in docs], ordered=False)

    async def set_availability(self, sku: str, summary: dict) -> None:
        db = await self._writer()
        doc = await db.products.find_one_and_update({'_id': sku}, {'$set': {ATP_SUMMARY: summary}}, projection={family_key(self.profile) or '_id': 1})
        key = family_key(self.profile)
        if doc and key and doc.get(key):
            await refresh_families(self.profile, db, [doc[key]])


async def create_atlas_engine(profile: dict, env: Mapping[str, str] | None = None) -> AtlasEngine:
    env = os.environ if env is None else env
    return await AtlasEngine(profile, env)._connect()
