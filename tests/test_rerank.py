from types import SimpleNamespace

import pytest

from catalog_demo.catalog import create_catalog_service
from catalog_demo.embed import check_embedding_compatibility, create_reranker
from catalog_demo.pipelines import family_pipeline, vector_index_definition

from .conftest import ENV


def voyage(model, query_model=None, dims=1024):
    return SimpleNamespace(id=f'voyage:{model}', model=model, query_model=query_model or model, dims=dims)


def test_reranker_selection():
    assert create_reranker({}) is None
    assert create_reranker({'VOYAGE_API_KEY': 'k', 'RERANK': 'off'}) is None
    assert create_reranker({'VOYAGE_API_KEY': 'k', 'EMBEDDING_PROVIDER': 'local'}) is None
    assert create_reranker({'VOYAGE_API_KEY': 'k'}).model == 'rerank-3'
    assert create_reranker({'VOYAGE_API_KEY': 'k', 'VOYAGE_RERANK_MODEL': 'rerank-3-lite'}).model == 'rerank-3-lite'


class FakeReranker:
    model = id = label = 'fake'

    def __init__(self, fail=False):
        self.fail, self.seen = fail, 0

    async def rerank(self, q, docs, top_k=None):
        if self.fail:
            raise RuntimeError('boom')
        self.seen = len(docs)
        return [{'index': len(docs) - 1 - i, 'score': 1 - i / 100} for i in range(len(docs))][:top_k]


@pytest.mark.asyncio
async def test_rerank_stage(masters):
    fake = FakeReranker()
    svc = await create_catalog_service(masters, ENV, reranker=fake)
    r = await svc.semantic('unit dose tablets', limit=4)
    assert fake.seen == 12
    assert len(r['items']) == 4
    assert all(isinstance(i['why']['rerankScore'], float) and 'similarity' in i['why'] for i in r['items'])
    assert r['debug']['rerank']['model'] == 'fake'
    plain = await (await create_catalog_service(masters, ENV, reranker=None)).semantic('unit dose tablets', limit=4)
    assert 'rerank' not in plain['debug']
    broken = await create_catalog_service(masters, ENV, reranker=FakeReranker(fail=True))
    b = await broken.hybrid('unit dose tablets', limit=4)
    assert len(b['items']) == 4 and 'boom' in b['debug']['rerank']['error']


def test_embedding_compatibility():
    stored = {'model': 'voyage:voyage-4-large', 'dims': 1024}
    assert check_embedding_compatibility(stored, voyage('voyage-4-large'))['ok']
    assert check_embedding_compatibility(stored, voyage('voyage-4-large', 'voyage-4-lite'))['ok']
    assert check_embedding_compatibility(stored, voyage('voyage-4-lite'))['ok']
    bad = check_embedding_compatibility({'model': 'voyage:voyage-3-large', 'dims': 1024}, voyage('voyage-4-large'))
    assert not bad['ok'] and not bad.get('fatal')
    assert check_embedding_compatibility({'model': 'local-hash-512', 'dims': 512}, voyage('voyage-4-large'))['fatal']
    assert check_embedding_compatibility(None, voyage('voyage-4-large'))['ok']


def test_quantization_and_lookup(masters):
    assert vector_index_definition(masters, 1024)['fields'][0]['quantization'] == 'scalar'
    assert 'quantization' not in vector_index_definition(masters, 1024, 'none')['fields'][0]
    lk = next(s for s in family_pipeline(masters, 'MPP-01081', 'ACCT-1001') if '$lookup' in s)['$lookup']
    assert (lk['localField'], lk['foreignField']) == ('sku', 'sku')


async def test_rerank_switch_per_request(masters):
    fake = FakeReranker()
    svc = await create_catalog_service(masters, ENV, reranker=fake)
    off = await svc.hybrid('unit dose tablets for long term care', limit=4, rerank=False)
    assert fake.seen == 0 and len(off['items']) == 4
    assert off['debug']['rerank']['skipped'] and all('rerankScore' not in i for i in off['items'])
    on = await svc.hybrid('unit dose tablets for long term care', limit=4)
    assert fake.seen == 12 and all('rerankScore' in i for i in on['items'])


async def test_rerank_switch_smart_and_rag(masters):
    from catalog_demo.experience import create_experience
    from catalog_demo.rag import create_rag
    fake = FakeReranker()
    svc = await create_catalog_service(masters, ENV, reranker=fake)
    rag = create_rag(masters, svc)
    ux = create_experience(masters, svc, rag)
    smart = await ux.find('sealed single doses for long term care facilities', rerank=False)
    assert smart['strategy']['id'] == 'hybrid' and smart['debug']['rerank'].get('skipped')
    smart = await ux.find('sealed single doses for long term care facilities')
    assert smart['debug']['rerank'].get('skipped'), 'Smart search reranking is off by default'
    smart = await ux.find('sealed single doses for long term care facilities', rerank=True)
    assert smart['debug']['rerank']['model'] == 'fake' and 'skipped' not in smart['debug']['rerank']
    assert svc.status['reranker']['defaults'] == {'smart': False, 'semantic': True, 'ask': True}
    on_env = await create_catalog_service(masters, {**ENV, 'RERANK_SMART': 'on'}, reranker=fake)
    assert on_env.rerank_defaults['smart'] is True
    ask_off = await rag.ask('which products come in sealed single doses?', rerank=False)
    assert ask_off['debug']['retrieval']['rerank'].get('skipped')
    ask_on = await rag.ask('which products come in sealed single doses?', rerank=True)
    assert 'skipped' not in ask_on['debug']['retrieval']['rerank']


def test_rerank_query_param():
    from starlette.requests import Request
    from catalog_demo.server import _rerank_param
    req = lambda qs: Request({'type': 'http', 'query_string': qs.encode(), 'headers': []})  # noqa: E731
    assert _rerank_param(req('rerank=0')) is False
    assert _rerank_param(req('rerank=off')) is False
    assert _rerank_param(req('rerank=1')) is True
    assert _rerank_param(req('')) is None


async def test_rerank_switch_describe_it(masters):
    fake = FakeReranker()
    svc = await create_catalog_service(masters, ENV, reranker=fake)
    off = await svc.semantic('unit dose tablets', limit=4, rerank=False)
    assert fake.seen == 0 and len(off['items']) == 4
    assert off['debug']['rerank'].get('skipped') and all('rerankScore' not in i['why'] for i in off['items'])
    on = await svc.semantic('unit dose tablets', limit=4)
    assert fake.seen == 12 and all('rerankScore' in i['why'] for i in on['items'])


@pytest.mark.asyncio
async def test_voyage_compare(northwind):
    fake = FakeReranker()
    svc = await create_catalog_service(northwind, ENV, reranker=fake)
    q = northwind['discoveryExamples']['semantic'][0]['query']
    r = await svc.voyage_compare(q, limit=4)
    assert r['kind'] == 'voyage' and len(r['vector']) == 4 and len(r['reranked']) == 4
    assert fake.seen == r['total'] == 12
    assert [x['vectorRank'] for x in r['vector']] == [1, 2, 3, 4]
    assert all('rerankScore' in x for x in r['reranked'])
    m = r['models']
    assert m['embeddingMode'] == 'app' and m['reranker']['model'] == 'fake'
    assert m['vectorIndex']['definition']['fields'][0]['type'] == 'vector'
    plain = await (await create_catalog_service(northwind, ENV, reranker=None)).voyage_compare(q, limit=4)
    assert plain['reranked'] == [] and plain['note'] and plain['models']['reranker'] is None
    assert (await svc.voyage_compare(''))['vector'] == []
