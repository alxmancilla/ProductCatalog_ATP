"""Evaluate discovery quality against the profile's labeled example queries.

Scores three paths: pure vector ($vectorSearch), hybrid (vector + keyword), and the shopper-facing
Smart search box (hybrid + recognised attributes). Works in mock mode or DATA_MODE=atlas.
"""
import asyncio

import _common  # noqa: F401  (loads .env)

from catalog_demo.catalog import create_catalog_service
from catalog_demo.evaluate import matches_expectation
from catalog_demo.experience import create_experience
from catalog_demo.profile import load_profile
from catalog_demo.rag import create_rag


async def main():
    profile = load_profile()
    svc = await create_catalog_service(profile)
    ux = create_experience(profile, svc, create_rag(profile, svc))
    print(f"Profile: {profile['retailer']['name']} | {svc.status['vectorLabel']} | data: {svc.status['mode']}\n")

    async def vector(q):
        return (await svc.semantic(q=q, limit=5))['items']

    async def hybrid(q):
        return (await svc.hybrid(q=q, limit=5))['items']

    async def smart(q):
        return (await ux.find(q=q))['items'][:5]

    paths = {'vector': vector, 'hybrid': hybrid, 'smart': smart}
    totals = {k: {'hit': 0, 'p5': 0.0} for k in paths}
    examples = profile['discoveryExamples']['semantic']
    try:
        for ex in examples:
            cells = []
            for name, run in paths.items():
                rel = [matches_expectation(i, ex['expect']) for i in await run(ex['query'])]
                p5 = sum(rel) / 5
                totals[name]['hit'] += 1 if rel and rel[0] else 0
                totals[name]['p5'] += p5
                cells.append(f"{name} {'✔' if rel and rel[0] else '✘'} {p5:.1f}")
            print(f"{' | '.join(cells)}  \"{ex['query']}\"")
        n = len(examples)
        print('\n' + '  ·  '.join(f"{k}: hit@1 {t['hit']}/{n}, P@5 {t['p5'] / n:.2f}" for k, t in totals.items()))
    finally:
        await svc.engine.close()


asyncio.run(main())
