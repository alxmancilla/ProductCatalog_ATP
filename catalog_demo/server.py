"""
Read-only demo HTTP API + static frontend (public/), on FastAPI.

Run:  uv run python -m catalog_demo.server     (or: uv run uvicorn catalog_demo.server:app)
"""
from __future__ import annotations

import os
import re
import traceback
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import audit
from .atp import AtpService
from .cart import CART_PATHS, CartService
from .merch import MERCH_PATHS, MerchService
from .catalog import CatalogService, create_catalog_service
from .env import PUBLIC_DIR, load_env_file
from .experience import Experience, create_experience
from .identity import Identity, create_identity
from .jsutil import dumps
from .profile import facet_fields_for, load_profile, public_profile
from .rag import Rag, create_generator, create_rag

STATIC_TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml'}
SIMULATION_PATHS = {'/api/inventory/reserve', '/api/inventory/sale', '/api/inventory/expire', '/api/inventory/reset'}


@dataclass
class Context:
    profile: dict
    svc: CatalogService
    rag: Rag
    ux: Experience
    allowed_filter_paths: set
    identity: Identity
    atp: AtpService
    inventory_simulation: bool = True
    watcher: object | None = None
    cart: CartService | None = None
    merch: MerchService | None = None


async def create_context(env: Mapping[str, str] | None = None, jwks_client=None) -> Context:
    env = os.environ if env is None else env
    profile = load_profile(env.get('PROFILE'))
    identity = create_identity(profile, env, jwks_client)
    svc = await create_catalog_service(profile, env)
    rag = create_rag(profile, svc, create_generator(env))
    svc.set_status(ragLabel=rag.label, ragSimulated=rag.simulated, authMode=identity.mode, authLabel=identity.label)
    ux = create_experience(profile, svc, rag)
    allowed = {f['path'] for c in profile['categories'] for f in facet_fields_for(profile, c['id'])}
    # The per-location ATP arithmetic is a presenter view: shown with demo personas, never with real (OIDC) identities.
    atp = AtpService(profile, svc.engine, show_breakdown=identity.mode != 'oidc')
    ux.atp = atp
    # The write endpoints are a presenter tool: on by default with demo personas, off with real identities unless
    # explicitly enabled (INVENTORY_SIMULATION=on).
    sim_setting = (env.get('INVENTORY_SIMULATION') or ('off' if identity.mode == 'oidc' else 'on')).lower()
    simulation = atp.enabled and sim_setting not in ('off', 'false', '0')
    watcher = None
    # Atlas mode: change streams keep derived data in sync outside the request path (CHANGE_STREAMS=off to disable).
    if atp.enabled and svc.mode == 'atlas' and (env.get('CHANGE_STREAMS') or 'on').lower() not in ('off', 'false', '0'):
        from .watchers import ChangeStreamWatcher
        watcher = await ChangeStreamWatcher(atp, svc.engine).start()
    # Cart and checkout (profile `ordering.enabled` + a fulfillment section). CART=off disables the write endpoints.
    cart = CartService(profile, svc.engine, atp)
    cart_on = cart.enabled and (env.get('CART') or 'on').lower() not in ('off', 'false', '0')
    svc.set_status(atp={'enabled': atp.enabled, 'simulation': simulation, 'changeStreams': bool(watcher)},
                   cart={'enabled': cart_on, 'holdMinutes': atp.hold_minutes() if cart_on else None})
    # Merchandising (synonyms, pins): a business-user tool, on with demo personas, off with real identities
    # unless MERCHANDISING=on (it would need its own authorisation in production).
    merch_on = (env.get('MERCHANDISING') or ('off' if identity.mode == 'oidc' else 'on')).lower() not in ('off', 'false', '0')
    merch = MerchService(profile, svc.engine) if merch_on else None
    if merch:
        await merch.sync_profile()  # synonym edits made earlier on Atlas also drive the "Narrow down" suggestions
    svc.set_status(merchandising={'enabled': merch_on})
    return Context(profile, svc, rag, ux, allowed, identity, atp, simulation, watcher, cart if cart_on else None, merch)


def send(code: int, body) -> Response:
    return Response(dumps(body), status_code=code, media_type='application/json', headers={'cache-control': 'no-store'})


def _parse(ctx: Context, request: Request) -> dict:
    qp = request.query_params
    filters: dict[str, list[str]] = {}
    for k, v in qp.multi_items():
        if not k.startswith('f.'):
            continue
        path = k[2:]
        if path not in ctx.allowed_filter_paths or path == 'category':
            continue  # only profile-defined facets are filterable
        filters.setdefault(path, []).append(v)
    try:
        page = max(1, int(qp.get('page') or 1))
    except ValueError:
        page = 1
    return {'q': qp.get('q') or '', 'category': qp.get('category') or None, 'filters': filters, 'page': page}


def _rerank_param(request: Request) -> bool | None:
    """`rerank=0|1` (also false/true/off/on); absent = server default."""
    v = (request.query_params.get('rerank') or '').lower()
    return True if v in ('1', 'true', 'on') else False if v in ('0', 'false', 'off') else None


def build_app(ctx: Context | None = None, env: Mapping[str, str] | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if getattr(app.state, 'ctx', None) is None:
            if env is None:
                load_env_file()
            app.state.ctx = await create_context(env)
            s = app.state.ctx.svc.status
            print(f"\n{s['retailer']} catalog demo (Python)\n  data mode: {s['mode']} | search: {s['searchLabel']}\n"
                  f"  vector:    {s['vectorLabel']}\n  rag:       {s['ragLabel']}\n  auth:      {s['authLabel']}\n", flush=True)
        yield
        if app.state.ctx.watcher:
            await app.state.ctx.watcher.stop()
        await app.state.ctx.svc.engine.close()

    app = FastAPI(title='Catalog discovery demo', lifespan=lifespan, docs_url='/api/docs', openapi_url='/api/openapi.json')
    app.state.ctx = ctx

    @app.middleware('http')
    async def guard(request: Request, call_next):
        # Read-only API, with two exceptions: the presenter's inventory simulation (INVENTORY_SIMULATION=off disables it)
        # and the cart / checkout endpoints (CART=off disables them).
        state = request.app.state.ctx
        allowed_write = request.method == 'POST' and (
            (request.url.path in SIMULATION_PATHS and getattr(state, 'inventory_simulation', False))
            or (request.url.path in CART_PATHS and getattr(state, 'cart', None) is not None)
            or (request.url.path in MERCH_PATHS and getattr(state, 'merch', None) is not None))
        if request.method != 'GET' and not allowed_write:
            return send(405, {'error': 'Read-only demo API'})
        audit_token = audit.begin(request.url.path)
        try:
            return await call_next(request)
        except Exception as err:  # noqa: BLE001
            traceback.print_exc()
            if getattr(err, 'timeout', False):  # PyMongoError.timeout: operation exceeded MONGODB_TIMEOUT_MS
                return send(504, {'error': 'The catalog query took too long. Please try again.', 'detail': str(err)})
            return send(500, {'error': 'The catalog service hit an error. Check the server log.', 'detail': str(err)})
        finally:
            audit.end(audit_token)

    def c(request: Request) -> Context:
        return request.app.state.ctx

    async def persona(request: Request) -> dict:
        return await c(request).identity.resolve(request.headers, request.query_params)

    @app.get('/api/profile')
    async def profile_(request: Request):
        return send(200, public_profile(c(request).profile))

    @app.get('/api/status')
    async def status(request: Request):
        ctx = c(request)
        return send(200, {**ctx.svc.status, **({'changeStreamStats': ctx.watcher.stats} if ctx.watcher else {})})

    @app.get('/api/categories')
    async def categories(request: Request):
        return send(200, await c(request).svc.categories())

    @app.get('/api/search')
    async def search(request: Request):
        ctx = c(request)
        return send(200, await ctx.svc.search(**_parse(ctx, request), persona=await persona(request),
                                              after=request.query_params.get('after') or None))

    @app.get('/api/autocomplete')
    async def autocomplete(request: Request):
        return send(200, await c(request).svc.autocomplete(request.query_params.get('q') or ''))

    @app.get('/api/find')
    async def find(request: Request):
        ctx = c(request)
        return send(200, await ctx.ux.find(**_parse(ctx, request), persona=await persona(request), rerank=_rerank_param(request)))

    @app.get('/api/reorder')
    async def reorder(request: Request):
        return send(200, await c(request).ux.reorder(persona=await persona(request)))

    @app.get('/api/families/{product_id:path}')
    async def family(request: Request, product_id: str):
        r = await c(request).ux.family(unquote(product_id.split('/')[-1]), persona=await persona(request),
                                       sku=request.query_params.get('sku') or None)
        return send(200, r) if r else send(404, {'error': 'Product family not found'})

    @app.get('/api/ask')
    async def ask(request: Request):
        ctx = c(request)
        p = _parse(ctx, request)
        return send(200, await ctx.rag.ask(q=p['q'], category=p['category'], filters=p['filters'], persona=await persona(request),
                                           rerank=_rerank_param(request)))

    @app.get('/api/semantic')
    async def semantic(request: Request):
        ctx = c(request)
        p = _parse(ctx, request)
        return send(200, await ctx.svc.semantic(q=p['q'], category=p['category'], filters=p['filters'], persona=await persona(request),
                                                 rerank=_rerank_param(request)))

    @app.get('/api/voyage')
    async def voyage(request: Request):
        ctx = c(request)
        p = _parse(ctx, request)
        return send(200, await ctx.svc.voyage_compare(q=p['q'], category=p['category'], filters=p['filters'],
                                                       persona=await persona(request)))

    @app.get('/api/products/{sku:path}')
    async def product(request: Request, sku: str):
        r = await c(request).svc.product(unquote(sku.split('/')[-1]), await persona(request))
        return send(200, r) if r else send(404, {'error': 'Product not found'})

    @app.get('/api/under-the-hood')
    async def under(request: Request):
        return send(200, await c(request).svc.under(request.query_params.get('sku')))

    @app.get('/api/availability')
    async def availability(request: Request):
        ctx = c(request)
        if not ctx.atp.enabled:
            return send(404, {'error': 'This profile has no fulfillment configuration'})
        sku = (request.query_params.get('sku') or '').strip().upper()
        r = await ctx.atp.availability(sku, await persona(request))
        return send(200, r) if r else send(404, {'error': f'No inventory for {sku}'})

    @app.get('/api/delivery')
    async def delivery(request: Request):
        """Delivery and pickup signals for the result cards on screen (computed per request, never indexed)."""
        ctx = c(request)
        if not ctx.atp.enabled:
            return send(404, {'error': 'This profile has no fulfillment configuration'})
        skus = [s.strip().upper() for s in request.query_params.getlist('sku') if s.strip()]
        return send(200, await ctx.atp.badges(skus, await persona(request)))

    def _sim_args(request: Request) -> tuple[str, str, int]:
        qp = request.query_params
        try:
            qty = int(qp.get('qty') or 1)
        except ValueError:
            qty = 0
        return (qp.get('sku') or '').strip().upper(), (qp.get('location') or '').strip().upper(), qty

    @app.post('/api/inventory/reserve')
    async def inventory_reserve(request: Request):
        r = await c(request).atp.reserve(*_sim_args(request))
        return send(200 if r['ok'] else 409, r)

    @app.post('/api/inventory/sale')
    async def inventory_sale(request: Request):
        r = await c(request).atp.pos_sale(*_sim_args(request))
        return send(200 if r['ok'] else 409, r)

    @app.post('/api/inventory/expire')
    async def inventory_expire(request: Request):
        return send(200, await c(request).atp.expire_holds(_sim_args(request)[0]))

    @app.post('/api/inventory/reset')
    async def inventory_reset(request: Request):
        r = await c(request).atp.reset(_sim_args(request)[0])
        return send(200 if r['ok'] else 404, r)

    def _cart(request: Request) -> CartService | None:
        return c(request).cart

    async def cart_persona(request: Request) -> dict:
        """The persona plus the browser's guest-cart token (`x-cart-token`, 16–64 hex chars), used only where the
        profile allows guest checkout. Entitled personas' carts belong to their account."""
        token = (request.headers.get('x-cart-token') or '').strip().lower()
        p = await persona(request)
        return {**p, 'cartToken': token} if re.fullmatch(r'[0-9a-f]{16,64}', token) else p

    def _cart_status(r: dict) -> int:
        return 200 if r.get('ok') else 403 if r.get('reason') == 'account' else 400 if r.get('reason') == 'input' else 409

    def _qty(request: Request) -> int:
        try:
            return int(request.query_params.get('qty') or 1)
        except ValueError:
            return 0

    @app.get('/api/cart')
    async def cart_get(request: Request):
        cart = _cart(request)
        if not cart:
            return send(404, {'error': 'Cart is not enabled for this profile'})
        r = await cart.get(await cart_persona(request))
        if c(request).identity.mode == 'oidc':
            r.pop('debug', None)
        return send(200 if r.get('ok') else 403, r)

    @app.get('/api/orders')
    async def orders_get(request: Request):
        cart = _cart(request)
        if not cart:
            return send(404, {'error': 'Cart is not enabled for this profile'})
        r = await cart.orders(await cart_persona(request))
        return send(200 if r.get('ok') else 403, r)

    @app.post('/api/cart/add')
    async def cart_add(request: Request):
        qp = request.query_params
        r = await _cart(request).add(await cart_persona(request), (qp.get('sku') or '').strip().upper(), _qty(request),
                                     (qp.get('mode') or 'ship').strip().lower(), (qp.get('location') or '').strip().upper() or None)
        return send(_cart_status(r), r)

    @app.post('/api/cart/update')
    async def cart_update(request: Request):
        r = await _cart(request).update(await cart_persona(request), request.query_params.get('line') or '', _qty(request))
        return send(_cart_status(r), r)

    @app.post('/api/cart/remove')
    async def cart_remove(request: Request):
        r = await _cart(request).remove(await cart_persona(request), request.query_params.get('line') or '')
        return send(_cart_status(r), r)

    @app.post('/api/cart/checkout')
    async def cart_checkout(request: Request):
        r = await _cart(request).checkout(await cart_persona(request))
        return send(_cart_status(r), r)

    @app.get('/api/merch')
    async def merch_state(request: Request):
        m = c(request).merch
        return send(200, await m.state()) if m else send(404, {'error': 'Merchandising is not enabled'})

    @app.post('/api/merch/synonyms/add')
    async def merch_syn_add(request: Request):
        r = await c(request).merch.add_synonym(request.query_params.get('terms') or '')
        return send(200 if r['ok'] else 400, r)

    @app.post('/api/merch/synonyms/remove')
    async def merch_syn_remove(request: Request):
        r = await c(request).merch.remove_synonym(request.query_params.get('id') or '')
        return send(200 if r['ok'] else 404, r)

    @app.post('/api/merch/pin')
    async def merch_pin(request: Request):
        qp = request.query_params
        r = await c(request).merch.pin(qp.get('q') or '', (qp.get('productId') or '').strip().upper(), True)
        return send(200 if r['ok'] else 400, r)

    @app.post('/api/merch/unpin')
    async def merch_unpin(request: Request):
        qp = request.query_params
        r = await c(request).merch.pin(qp.get('q') or '', (qp.get('productId') or '').strip().upper(), False)
        return send(200 if r['ok'] else 400, r)

    @app.post('/api/cart/quick')
    async def cart_quick(request: Request):
        ctx = c(request)
        if not (ctx.profile.get('ordering') or {}).get('quickOrder', {}).get('enabled'):
            return send(404, {'error': 'Quick order is not enabled for this profile'})
        r = await ctx.cart.quick_add(await cart_persona(request), request.query_params.get('text') or '', ctx.svc.identifier_values)
        return send(_cart_status(r), r)

    @app.get('/api/{rest:path}')
    async def unknown(rest: str):
        return send(404, {'error': 'Unknown endpoint'})

    @app.get('/{path:path}')
    async def static(request: Request):
        path = request.url.path
        root = PUBLIC_DIR.resolve()
        file = Path(os.path.normpath(root / ('index.html' if path == '/' else unquote(path).lstrip('/'))))
        if (file != root and root not in file.parents) or not file.is_file():
            return send(404, {'error': 'Not found'})
        return Response(file.read_bytes(), headers={'content-type': STATIC_TYPES.get(file.suffix, 'application/octet-stream')})

    return app


async def create_app(env: Mapping[str, str] | None = None, jwks_client=None) -> dict:
    """Build the app with an already-initialised context (used by tests and scripts)."""
    ctx = await create_context(env, jwks_client)
    return {'app': build_app(ctx), 'svc': ctx.svc, 'profile': ctx.profile, 'rag': ctx.rag, 'ux': ctx.ux}


app = build_app()


def main():
    import uvicorn
    load_env_file()
    uvicorn.run('catalog_demo.server:app', host=os.environ.get('HOST', '127.0.0.1'), port=int(os.environ.get('PORT') or 3000))


if __name__ == '__main__':
    main()
