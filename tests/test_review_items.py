import math

from bson.binary import Binary

from catalog_demo.catalog import create_catalog_service
from catalog_demo.pipelines import keyword_pipeline, keyword_results_pipeline, rank_fusion_pipeline, vector_pipeline
from catalog_demo.rag import create_rag
from catalog_demo.schema import build_json_schema
from catalog_demo.vectors import approx_vector_bytes, to_stored_vectors, vector_to_array

from .conftest import ENV


# item 5 — compact vector storage
def test_binary_vector_round_trip():
    vec = [math.sin(i) / 10 for i in range(1024)]
    [doc] = to_stored_vectors([{'embedding': vec, 'embeddingMeta': {}}], 'binData')
    assert isinstance(doc['embedding'], Binary)
    assert doc['embedding'].subtype == 9
    assert doc['embeddingMeta']['storage'] == 'binData-float32'
    back = vector_to_array(doc['embedding'])
    assert len(back) == 1024
    assert all(abs(x - y) < 1e-6 for x, y in zip(back, vec))
    assert approx_vector_bytes(1024, 'array') / approx_vector_bytes(1024, 'binData') > 3


def test_array_format_untouched(masters):
    [doc] = to_stored_vectors([{'embedding': [0.1, 0.2]}], 'array')
    assert isinstance(doc['embedding'], list)
    assert build_json_schema(masters)['$jsonSchema']['properties']['embedding']['bsonType'] == ['array', 'binData']


async def test_under_the_hood_does_not_mutate(svc):
    await svc.under('MP-100001')
    await svc.under('MP-100001')
    raw = await svc.engine.raw_document('MP-100001')
    assert all(isinstance(x, float) for x in raw['embedding'])
    assert (await svc.semantic(q='individually sealed unit-dose pouches'))['items']


# item 6 — ENN for selective filters
async def test_no_filter_ann(svc):
    p = await svc.vector_plan()
    assert p['exact'] is False and p['candidateFactor'] == 20


async def test_small_category_exact(svc, masters):
    p = await svc.vector_plan('vaccines')
    assert p['exact'] is True, p['reason']
    vs = vector_pipeline(masters, [0], 12, p, 'vaccines')[0]['$vectorSearch']
    assert vs['exact'] is True and 'numCandidates' not in vs


async def test_broad_category_with_filters(svc, masters):
    p = await svc.vector_plan('generic-drugs', {'attributes.packageType': ['Bottle']})
    assert p['exact'] is False and p['candidateFactor'] == 40
    assert vector_pipeline(masters, [0], 300, p)[0]['$vectorSearch']['numCandidates'] == 10000


async def test_semantic_exposes_plan(svc):
    r = await svc.semantic(q='refrigerated presentation', category='vaccines')
    assert r['debug']['plan']['exact'] is True
    assert all(i['category'] == 'vaccines' for i in r['items'])


# item 7 — leaner RAG retrieval
async def test_app_side_hybrid_results_only(svc):
    h = await svc.hybrid(q='atorvastatin bulk bottles', limit=6)
    assert h['debug']['roundTrips'] == 2
    kw = h['debug']['keyword']['equivalentAtlasPipeline']
    assert 'facet' not in kw[0]['$search'] and 'count' not in kw[0]['$search'] and not any('$facet' in s for s in kw)
    assert len(h['items']) <= 6 and all(i['retrievedVia'] for i in h['items'])


async def test_rag_cited_answers(svc, masters):
    r = await create_rag(masters, svc).ask(q=masters['rag']['exampleQuestions'][2])
    assert any('atorvastatin' in (i.get('activeIngredient') or '').lower() for i in r['items'][:3])
    assert r['citations'] and not r['unsupportedCitations']
    assert 'reciprocal rank fusion' in r['debug']['retrieval']['executedBy']


def test_rank_fusion_shape(masters):
    p = rank_fusion_pipeline(masters, q='unit dose', query_vector=[0.1], limit=6, plan={'exact': False, 'candidateFactor': 20})
    pipelines = p[0]['$rankFusion']['input']['pipelines']
    assert '$vectorSearch' in pipelines['vector'][0]
    assert '$search' in pipelines['keyword'][0] and pipelines['keyword'][1]['$limit']
    for stages in pipelines.values():
        assert not any('$project' in s for s in stages)
    assert p[-1]['$project']['score'] and 'embedding' not in p[-1]['$project']


# item 8 — approximate counts
def test_lower_bound_count(masters):
    assert keyword_pipeline(masters, q='x')[0]['$search']['count'] == {'type': 'lowerBound', 'threshold': 1000}
    assert 'count' not in keyword_results_pipeline(masters, q='x')[0]['$search']


async def test_large_result_sets_flagged(svc, masters):
    big = await create_catalog_service(masters, {**ENV, 'SEED_COUNT': '3000'})
    r = await big.search(q='')
    assert r['totalIsLowerBound'] is (r['total'] > 1000)  # mirrors Atlas count.lowerBound threshold
    assert (await svc.search(q='atorvastatin'))['totalIsLowerBound'] is False
