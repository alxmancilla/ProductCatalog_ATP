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
