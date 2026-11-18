"""First-run Atlas verification. Read-only against the seeded demo database.

Usage: uv run scripts/atlas_smoke.py
"""
import asyncio
import json
import os
import re
import sys
import time

import _common  # noqa: F401  (loads .env)

os.environ['DATA_MODE'] = 'atlas'

from catalog_demo.catalog import create_catalog_service  # noqa: E402
from catalog_demo.engines.atlas import db_name_for  # noqa: E402
from catalog_demo.evaluate import matches_expectation  # noqa: E402
from catalog_demo.experience import create_experience  # noqa: E402
from catalog_demo.jsutil import locale_key  # noqa: E402
from catalog_demo.pipelines import identifier_query  # noqa: E402
from catalog_demo.profile import load_profile  # noqa: E402
from catalog_demo.rag import create_rag  # noqa: E402


class Fail(Exception):
    pass


def ensure(cond, msg):
    if not cond:
        raise Fail(msg)


def has(text, word):
    return re.search(word, text or '', re.I) is not None


async def main():
    profile = load_profile()
    svc = await create_catalog_service(profile)
    eng = svc.engine
    db_name = db_name_for(profile, os.environ)
    db = eng.client[db_name]
    results = []

    async def check(name, fn):
        t = time.monotonic()
        try:
            detail = await fn()
            results.append((True, name, t, detail))
        except Exception as e:  # noqa: BLE001
            results.append((False, name, t, f'{type(e).__name__}: {e}'))
        results[-1] = (*results[-1][:2], round((time.monotonic() - t) * 1000), results[-1][3])

    async def access():
        ensure(eng.leastPrivilege, f"single-user mode: {svc.status['accessModel']}")
        from pymongo.errors import OperationFailure
        denied = False
        try:
            await eng.client[db_name].offers.find_one({})
        except OperationFailure as e:
            denied = e.code == 13 or 'not authorized' in str(e)
        ensure(denied, 'public user could read offers')
        ensure(await eng.accountClient[db_name].offers.find_one({}, projection={'_id': 1}), 'account user cannot read offers')
        return 'public user → Unauthorized on offers; account user → allowed'
    await check('DB-enforced access: public client cannot read offers', access)

    async def blue_green():
        a = eng.active_indexes
        ensure(a['source'] == 'catalog_meta.activeIndexes', a['source'])
        r = await svc.search(q='syringe')
        shown = json.dumps(r['debug'], default=str)
        ensure(a['familySearch'] in json.dumps(r['debug']['pipeline'], default=str), 'keyword pipeline not using active family search index')
        ensure(a['search'] in shown, 'variant step not using active search index')
        return f"search={a['search']}, vector={a['vector']}, familySearch={a['familySearch']}"
    await check('blue/green: app queries the active versioned indexes', blue_green)

    async def version():
        return f'MongoDB {eng.serverVersion}; server fusion={eng.server_fusion}'
    await check('server version / $rankFusion', version)

    async def bindata():
        d = await db.products.find_one({}, projection={'embedding': 1, 'embeddingMeta': 1})
        e = d.get('embedding')
        ensure(getattr(e, 'subtype', None) == 9, f'got {type(e).__name__}')
        return f"{d['embeddingMeta']['model']}, {len(e.as_vector().data)} dims, {len(bytes(e))} bytes"
    await check('embeddings stored as binData float32', bindata)

    async def browse():
        r = await svc.search(q='', category='generic-drugs')
        ensure(r['items'] and any(f['buckets'] for f in r['facets']), 'no items or facets')
        titles = [i.get('title') or i['name'] for i in r['items']]
        ensure(all(a <= b or locale_key(a) <= locale_key(b) for a, b in zip(titles, titles[1:])), 'not sorted by title')
        return f"{r['total']}{'+' if r['totalIsLowerBound'] else ''} items, {len(r['facets'])} facets, roundTrips={r['debug']['roundTrips']}"
    await check('browse (no query): $search sort + facet collector', browse)

    async def unit_dose():
        r = await svc.search(q='unit dose')
        top = r['items'][:10]
        hits = sum('Unit dose' in i['handlingFlags'] for i in top)
        ensure(hits >= 8, f"only {hits}/10 unit-dose in top 10: {' | '.join(i['name'] for i in top)}")
        return f"{r['total']} results; {hits}/10 top results flagged Unit dose"
    await check('keyword "unit dose" (synonyms, ranking)', unit_dose)

    async def ud():
        r = await svc.search(q='ud')
        hits = sum('Unit dose' in i['handlingFlags'] for i in r['items'][:5])
        ensure(hits >= 4, f'{hits}/5')
        return f'{hits}/5 top results flagged Unit dose'
    await check('keyword "ud" synonym', ud)

    async def ator_filter():
        r = await svc.search(q='atorvastatin', category='generic-drugs', filters={'attributes.packageType': ['Bottle']})
        ensure(r['items'] and all(has(i.get('activeIngredient'), 'atorvastatin') and i['attributes']['packageType'] == 'Bottle' for i in r['items']),
               'filter/ranking mismatch')
        return f"{r['total']} results, all atorvastatin bottles"
    await check('keyword "atorvastatin" + facet filter', ator_filter)

    async def fuzzy():
        r = await svc.search(q='atorvastatn')
        ensure(r['items'] and has(r['items'][0].get('activeIngredient'), 'atorvastatin'), f"top: {r['items'][0]['name'] if r['items'] else None}")
        return f"top: {r['items'][0]['name']}"
    await check('typo tolerance (fuzzy) "atorvastatn"', fuzzy)

    async def autocomplete():
        r = await svc.autocomplete('ator')
        ensure(r['items'] and all(has(i['name'], 'atorvastatin') for i in r['items']), json.dumps(r['items'][:2], default=str))
        return f"{len(r['items'])} suggestions"
    await check('autocomplete "ator"', autocomplete)

    async def sku():
        a, b = await svc.search(q='mp-100001'), await svc.search(q='MP-999999')
        ensure(a['kind'] == 'identifier' and len(a['items']) == 1 and not b['items'], 'identifier mismatch')
        return 'MP-100001 → 1, MP-999999 → 0'
    await check('exact SKU + unknown SKU', sku)

    async def sap():
        r = await svc.search(q='4100001')
        ensure(r['items'] and r['items'][0]['sku'] == 'MP-100001', f"got {r['items'][0]['sku'] if r['items'] else None}")
        return '4100001 → MP-100001'
    await check('SAP material # without leading zeros', sap)

    async def explain():
        plan = await db.products.find(identifier_query(profile, 'MP-100001')).explain()
        s = json.dumps(plan['queryPlanner']['winningPlan'], default=str)
        ensure('COLLSCAN' not in s, 'COLLSCAN in winning plan')
        st = plan.get('executionStats') or {}
        return f"no COLLSCAN; docsExamined={st.get('totalDocsExamined', 'n/a')}, keysExamined={st.get('totalKeysExamined', 'n/a')}"
    await check('identifier lookup uses indexes (explain)', explain)

    async def boundary():
        pub = await svc.search(q='syringe')
        buyer = await svc.search(q='syringe', persona_id='riverbend')
        ensure('"price":' not in json.dumps(pub['items'], separators=(',', ':'), default=str)
               and buyer['items'][0].get('account', {}).get('price', 0) > 0, 'boundary failed')
        acc = buyer['items'][0]['account']
        return f"buyer price {acc['price']} {acc['currency']}; public has none"
    await check('access boundary: public vs buyer', boundary)

    ux = create_experience(profile, svc, create_rag(profile, svc))
    sem_scores = []
    for ex in profile['discoveryExamples']['semantic']:
        async def discovery(ex=ex):
            v = [matches_expectation(i, ex['expect']) for i in (await svc.semantic(q=ex['query'], limit=5))['items']]
            smart_res = (await ux.find(q=ex['query']))['items'][:5]
            s = [matches_expectation(i, ex['expect']) for i in smart_res]
            sem_scores.append({'hit': bool(v and v[0]), 'p5': sum(v) / 5, 'smartHit': bool(s and s[0]), 'smartP5': sum(s) / 5})
            ensure(s and s[0], f"smart top: {smart_res[0].get('title') if smart_res else None}")
            return (f"smart ✔ P@5={sum(s) / 5:.1f} · pure vector {'✔' if v and v[0] else '✘'} P@5={sum(v) / 5:.1f} · "
                    f"top: {smart_res[0].get('title')}")
        await check(f"discovery: \"{ex['query'][:48]}…\"", discovery)
    hyb = []
    for ex in profile['discoveryExamples']['semantic']:
        rel = [matches_expectation(i, ex['expect']) for i in (await svc.hybrid(q=ex['query'], limit=5))['items']]
        hyb.append({'hit': bool(rel and rel[0]), 'p5': sum(rel) / 5})

    async def enn():
        r = await svc.semantic(q='refrigerated presentation', category='vaccines')
        ensure(r['debug']['plan']['exact'] and r['debug']['pipeline'][0]['$vectorSearch'].get('exact') is True
               and all(i['category'] == 'vaccines' for i in r['items']), 'ENN not used')
        return f"exact=true, {len(r['items'])} results"
    await check('vector ENN plan on small category', enn)

    async def rag_fusion():
        r = await create_rag(profile, svc).ask(q='Do you carry atorvastatin in bulk bottles, and in what counts?')
        ensure(r['items'] and any(has(i.get('activeIngredient'), 'atorvastatin') for i in r['items'][:3]), ' | '.join(i['name'] for i in r['items']))
        via = ['+'.join(i.get('retrievedVia') or ['(none)']) for i in r['items']]
        return f"{r['debug']['retrieval']['executedBy']}; via: {', '.join(via[:3])}"
    await check('RAG hybrid via $rankFusion', rag_fusion)

    async def families():
        r = await ux.find(q='atorvastatin')
        ensure(r['strategy']['id'] == 'keyword' and r['familyTotal'] == r['total'] and len({i['productId'] for i in r['items']}) == len(r['items']),
               'not grouped')
        # Every family is reachable by paging (no grouping window), with $skip and with searchAfter.
        seen, page = [], 1
        while (p := await svc.search(q='', page=page))['items']:
            seen += [i['productId'] for i in p['items']]
            page += 1
        cursor, token = [], None
        while True:
            p = await svc.search(q='', after=token)
            cursor += [i['productId'] for i in p['items']]
            if not (token := p['nextPageToken']):
                break
        ensure(len(set(seen)) == len(seen) == p['familyTotal'] and cursor == seen, f'paging reached {len(set(seen))} of {p["familyTotal"]}')
        return (f"{r['familyTotal']} products; top \"{r['items'][0]['title']}\" ({r['items'][0].get('variantCount', 1)} options); "
                f"browse paging reaches all {len(seen)} families ($skip = searchAfter)")
    await check('UX: keyword results grouped into families, every family reachable by paging', families)

    async def routing():
        a = await ux.find(q='4100001')
        b = await ux.find(q='single doses sealed separately for medication carts')
        c = await ux.find(q='Do you carry atorvastatin in bulk bottles?')
        ensure(a['strategy']['id'] == 'identifier' and b['strategy']['id'] == 'hybrid' and c['strategy']['id'] == 'answer' and c['citations'],
               f"{a['strategy']['id']}/{b['strategy']['id']}/{c['strategy']['id']}")
        return f"identifier {a['ms']} ms · hybrid {b['ms']} ms · answer {c['ms']} ms"
    await check('UX: single box routing (SKU / descriptive / question)', routing)

    async def suggestions():
        r = await ux.find(q='large bulk bottles for high-volume counting')
        s = [f"{x['facetLabel']}={x['value']}" for x in r['suggestions']]
        ensure('Package type=Bottle' in s, ', '.join(s))
        return ', '.join(s)
    await check('UX: query → filter suggestions', suggestions)

    async def family():
        f = await ux.family('MPP-01081', persona_id='riverbend')
        ensure(len(f['variants']) > 1 and all(v.get('account') for v in f['variants']) and f['axes'], 'family incomplete')
        return f"{len(f['variants'])} options; axes {', '.join(a['label'] for a in f['axes'])}; {len(f['inStockAlternatives'])} in stock"
    await check('UX: family page + in-stock alternatives (buyer)', family)

    async def reorder():
        b = await ux.reorder(persona_id='summit')
        p = await ux.reorder(persona_id='public')
        ensure(b['items'] and all(i.get('account', {}).get('price') for i in b['items']) and not p['available'], 'gating failed')
        return f"{len(b['items'])} items for ACCT-1002; public blocked"
    await check('UX: reorder list gated to accounts', reorder)

    async def clinical():
        ensure((await svc.semantic(q='what treats a headache')).get('blocked'), 'not blocked')
        return 'blocked'
    await check('clinical query refused', clinical)

    for ok, name, ms, detail in results:
        print(f"{'✔' if ok else '✘'} {name} ({ms} ms)\n    {detail if isinstance(detail, str) else json.dumps(detail, default=str)}")
    n = len(sem_scores)
    if hyb:
        print(f"\nHybrid ($rankFusion, weights {json.dumps((profile.get('rag') or {}).get('hybridWeights'))}): "
              f"hit@1 {sum(s['hit'] for s in hyb)}/{len(hyb)}, mean P@5 {sum(s['p5'] for s in hyb) / len(hyb):.2f}")
    if n:
        print(f"Smart search (hybrid + recognised attributes): hit@1 {sum(s['smartHit'] for s in sem_scores)}/{n}, "
              f"mean P@5 {sum(s['smartP5'] for s in sem_scores) / n:.2f}")
        print(f"Pure vector (Voyage on Atlas): hit@1 {sum(s['hit'] for s in sem_scores)}/{n}, mean P@5 {sum(s['p5'] for s in sem_scores) / n:.2f}")
    passed = sum(r[0] for r in results)
    print(f'\n{passed}/{len(results)} checks passed')
    await eng.close()
    sys.exit(0 if passed == len(results) else 1)


asyncio.run(main())
