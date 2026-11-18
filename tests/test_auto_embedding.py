from catalog_demo.catalog import create_catalog_service, set_embedding_text
from catalog_demo.pipelines import rank_fusion_pipeline, vector_index_definition, vector_pipeline
from catalog_demo.text import embedding_text

from .conftest import ENV


def test_autoembed_index_definition(masters):
    d = vector_index_definition(masters, 1024, mode='atlas', model='voyage-4-large')
    f = d['fields'][0]
    assert f == {'type': 'autoEmbed', 'modality': 'text', 'path': 'embeddingText', 'model': 'voyage-4-large',
                 'numDimensions': 1024, 'similarity': 'cosine', 'quantization': 'scalar'}
    assert {x['path'] for x in d['fields'][1:]} == set(masters['vectorFilterFields'])
    assert vector_index_definition(masters, 1024, quantization='none', mode='atlas')['fields'][0]['quantization'] == 'float'
    assert vector_index_definition(masters, 1024, mode='app')['fields'][0]['type'] == 'vector'


def test_text_query_uses_autoembed_shape(masters):
    vs = vector_pipeline(masters, 'single doses sealed separately', 6)[0]['$vectorSearch']
    assert vs['path'] == 'embeddingText' and vs['query'] == 'single doses sealed separately' and 'queryVector' not in vs
    vs = vector_pipeline(masters, [0.1, 0.2], 6)[0]['$vectorSearch']
    assert vs['path'] == 'embedding' and vs['queryVector'] == [0.1, 0.2] and 'query' not in vs
    rf = rank_fusion_pipeline(masters, q='bulk bottles', query_vector='bulk bottles')
    assert rf[0]['$rankFusion']['input']['pipelines']['vector'][0]['$vectorSearch']['query'] == 'bulk bottles'


def test_embedding_text_stored_on_products(masters):
    svc_docs = [{'name': 'X', 'category': masters['categories'][0]['id'], 'attributes': {}, 'handlingFlags': []}]
    set_embedding_text(masters, svc_docs)
    assert svc_docs[0]['embeddingText'] == embedding_text(masters, svc_docs[0])


async def test_service_sends_text_when_active_index_is_autoembed(masters):
    svc = await create_catalog_service(masters, ENV)
    seen = {}
    real = svc.engine.vector_search

    async def spy(**opts):
        seen['q'] = opts['query_vector']
        return await real(**{**opts, 'query_vector': await svc.embedder.embed_query(opts['query_vector'])})
    assert await svc.vector_query('x') != 'x'  # app mode: a vector
    svc.engine.vector_mode = 'atlas'
    svc.engine.vector_search = spy
    r = await svc.semantic('unit dose tablets', limit=4)
    assert seen['q'] == 'unit dose tablets', 'Automated Embedding: the query text goes to $vectorSearch'
    assert r['items'] and svc.status['embeddingMode'] == 'atlas' and 'Automated Embedding' in svc.status['vectorLabel']
