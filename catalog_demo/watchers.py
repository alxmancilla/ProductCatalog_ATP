"""
Change-stream workers (Atlas mode) that keep derived data in sync outside the request path.

 - inventory    → `atp` changed → recompute the product's search summary (`availability.pickupStores`) and rewrite
                  products + product_families only if it changed (a location crossed zero).
 - reservations → a hold was deleted by the TTL index → release its units and pickup slot (idempotent).

Both handlers are idempotent, so at-least-once delivery is fine. Resume tokens are stored in `catalog_meta`,
so a restart continues where it stopped; if the oplog no longer has that point, the watcher starts fresh and
runs the reconciliation pass, which is also run once at startup as a safety net.

In production this runs as its own worker (or as Atlas Triggers), not inside the web app. With several app
instances each would process every event, which is harmless here because the handlers are idempotent.
"""
from __future__ import annotations

import asyncio
import contextlib
import sys
from datetime import datetime, timezone

from .atp import RESERVATIONS_COLLECTION, AtpService, availability_summary, collection_name

INVENTORY_PIPELINE = [
    {'$match': {'$or': [{'operationType': {'$in': ['insert', 'replace']}},
                        {'operationType': 'update', 'updateDescription.updatedFields.atp': {'$exists': True}}]}},
    {'$project': {'operationType': 1, 'documentKey': 1}},  # the SKU is in the _id ("BOU:NW-100002"); nothing else needed
]
HOLDS_PIPELINE = [{'$match': {'operationType': 'delete'}}]


def sku_from_inventory_event(event: dict) -> str | None:
    key = (event.get('documentKey') or {}).get('_id') or ''
    return key.split(':', 1)[1] if ':' in key else None


def expired_hold_from_event(event: dict) -> dict | None:
    """The deleted hold (pre-image), unless it was removed on purpose by a reset."""
    hold = event.get('fullDocumentBeforeChange')
    return hold if hold and not hold.get('released') else None


class ChangeStreamWatcher:
    def __init__(self, atp: AtpService, engine, log=None):
        self.atp, self.engine = atp, engine
        self.log = log or (lambda msg: print(msg, file=sys.stderr, flush=True))
        self.tasks: list[asyncio.Task] = []
        self.stats = {'inventoryEvents': 0, 'summariesRewritten': 0, 'holdsReleased': 0, 'reconciled': 0}

    async def start(self):
        db = await self.engine._writer()
        streams = await self.engine.stream_db()  # dedicated client: no per-operation timeout on long-lived cursors
        self.meta = db['catalog_meta']
        # No gap between reconciling and watching: take the cluster time BEFORE the reconciliation pass and, when
        # there's no saved resume token, open the streams from that time. Events during reconciliation are replayed.
        self.start_at = (await db.command('ping')).get('operationTime')
        await self.reconcile(db)
        opened = [asyncio.Event(), asyncio.Event()]
        self.tasks = [asyncio.create_task(self._run('inventory', streams[collection_name(self.atp.profile)], INVENTORY_PIPELINE,
                                                    self._on_inventory, {}, opened[0])),
                      asyncio.create_task(self._run('reservations', streams[RESERVATIONS_COLLECTION], HOLDS_PIPELINE,
                                                    self._on_hold_deleted, {'full_document_before_change': 'required'}, opened[1]))]
        await asyncio.wait_for(asyncio.gather(*(e.wait() for e in opened)), 30)  # report "running" only once both cursors are open
        self.atp.change_streams = True
        return self

    async def stop(self):
        self.atp.change_streams = False
        for t in self.tasks:
            t.cancel()
        for t in self.tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t

    async def reconcile(self, db) -> int:
        """Safety net: recompute every product's summary from inventory; fix any that drifted (one pass, idempotent)."""
        inv: dict[str, list[dict]] = {}
        async for d in db[collection_name(self.atp.profile)].find({}, {'sku': 1, 'locationId': 1, 'atp': 1}):
            inv.setdefault(d['sku'], []).append(d)
        fixed = 0
        async for p in db.products.find({'_id': {'$in': list(inv)}}, {'availability': 1}):
            want = availability_summary(self.atp.profile, inv[p['_id']])
            if p.get('availability') != want:
                await self.engine.set_availability(p['_id'], want)
                fixed += 1
        self.stats['reconciled'] += fixed
        self.log(f'change streams: reconciliation fixed {fixed} product summaries')
        return fixed

    async def _on_inventory(self, event: dict):
        sku = sku_from_inventory_event(event)
        if sku:
            self.stats['inventoryEvents'] += 1
            if (await self.atp.sync_summary(sku))['changed']:
                self.stats['summariesRewritten'] += 1

    async def _on_hold_deleted(self, event: dict):
        hold = expired_hold_from_event(event)
        if hold and await self.atp.release(hold):
            self.stats['holdsReleased'] += 1
            self.log(f"change streams: released expired hold {hold['_id'][:8]} ({hold['qty']} × {hold['sku']} at {hold['locationId']})")

    async def _run(self, name: str, coll, pipeline: list, handler, opts: dict, opened: asyncio.Event | None = None):
        from pymongo.errors import OperationFailure, PyMongoError
        token_id = f'resumeToken:{name}'
        backoff = 1
        while True:
            try:
                saved = await self.meta.find_one({'_id': token_id})
                start = ({'resume_after': saved['token']} if saved else
                         {'start_at_operation_time': self.start_at} if self.start_at else {})
                async with await coll.watch(pipeline, max_await_time_ms=1000, **opts, **start) as stream:
                    backoff = 1
                    if opened:
                        opened.set()
                    async for event in stream:
                        await handler(event)
                        await self.meta.replace_one({'_id': token_id}, {'_id': token_id, 'token': event['_id'],
                                                                        'at': datetime.now(timezone.utc)}, upsert=True)
            except asyncio.CancelledError:
                raise
            except OperationFailure as e:
                if e.code == 286 or 'resume' in str(e).lower():  # ChangeStreamHistoryLost: oplog no longer has our position
                    self.log(f'change streams: {name} resume point lost, starting fresh and reconciling')
                    await self.meta.delete_one({'_id': token_id})
                    with contextlib.suppress(Exception):
                        self.start_at = (await coll.database.command('ping')).get('operationTime')
                        await self.reconcile(coll.database)
                else:
                    self.log(f'change streams: {name} error {e.code}: {e}; retrying in {backoff}s')
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30)
            except PyMongoError as e:
                self.log(f'change streams: {name} {type(e).__name__}: {e}; retrying in {backoff}s')
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)
