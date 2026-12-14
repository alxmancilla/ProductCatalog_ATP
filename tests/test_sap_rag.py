import json
import re
from pathlib import Path

from catalog_demo.catalog import embed_products
from catalog_demo.embed import create_embedder
from catalog_demo.generate import generate_catalog
from catalog_demo.pipelines import search_index_definition
from catalog_demo.rag import Generator, create_rag, extract_citations, fuse
from catalog_demo.schema import build_json_schema, validate_product
from catalog_demo.sync.source_sync import map_source_record, plan_source_sync

from .conftest import ENV


# ---------------- SAP as source of record ----------------

def test_sap_material_numbers(masters):
    products = generate_catalog(masters)['products']
    for p in products:
        assert re.fullmatch(r'\d{18}', p['sapMaterialNumber'])
        assert p['sources']['sap']['materialNumber'] == p['sapMaterialNumber']
        assert 'erp' not in p['sources']
    assert len({p['sapMaterialNumber'] for p in products}) == len(products)


def test_generic_provenance_without_sor(northwind):
    p = generate_catalog(northwind)['products'][0]
    assert p['sources']['erp'] and 'sapMaterialNumber' not in p


def test_validator_and_index_include_sap_id(masters):
    assert build_json_schema(masters)['$jsonSchema']['properties']['sapMaterialNumber']['pattern']
    d = search_index_definition(masters)['mappings']['fields']['sapMaterialNumber']
    assert any(x['type'] == 'token' for x in (d if isinstance(d, list) else [d]))
    p = generate_catalog(masters)['products'][0]
    assert '18 digits' in ','.join(validate_product(masters, {**p, 'sapMaterialNumber': '123'}))


async def test_sap_lookup_with_or_without_zeros(svc):
    for q in ['000000000004100001', '4100001']:
        r = await svc.search(q=q)
        assert r['kind'] == 'identifier', q
        assert [i['sku'] for i in r['items']] == ['MP-100001']
    assert (await svc.product('4100001'))['product']['sku'] == 'MP-100001'


def test_field_map_conversion(masters):
    m = map_source_record(masters, {'MATNR': '4100001', 'ZZ_PACK_COUNT': '100', 'ZZ_HANDLING': 'Unit dose|Bulk pack', 'LVORM': 'x'})
    assert m['key'] == '000000000004100001'
    assert m['patch']['attributes']['packCount'] == 100
    assert m['patch']['handlingFlags'] == ['Unit dose', 'Bulk pack']
    assert m['deleted'] is True


async def test_sample_sap_delta(masters):
    products = generate_catalog(masters)['products']
    await embed_products(masters, create_embedder(masters, ENV), products)
    by_id = {p['sapMaterialNumber']: p for p in products}
    records = json.loads((Path(masters['_dir']) / 'sap-delta.sample.json').read_text())['records']

    async def get(i):
        return by_id.get(i)
    plan = await plan_source_sync(masters, records, get)
    upd = next(u for u in plan['upserts'] if u['op'] == 'update')
    assert upd['doc']['sku'] == 'MP-100001'
    assert upd['reembed'] is True
    assert upd['doc']['attributes']['strength'] == '5 mg'
    ins = next(u for u in plan['upserts'] if u['op'] == 'insert')['doc']
    assert ins['sku'] == 'MP-199001'
    assert ins['title'] == ins['name'], 'inserted products need a title (browse sort)'
    assert [d['_id'] for d in plan['deactivations']] == ['MP-100002']
    assert 'dosageForm' in ','.join(plan['rejected'][0]['problems'])


async def test_identical_record_is_noop(masters):
    p = generate_catalog(masters)['products'][0]
    await embed_products(masters, create_embedder(masters, ENV), [p])

    async def get(_):
        return p
    plan = await plan_source_sync(masters, [{'MATNR': p['sapMaterialNumber'], 'MAKTX': p['name']}], get)
    assert plan['unchanged'] == [p['sku']]
    assert plan['reembed'] == []


# ---------------- RAG ----------------

def stub(fn):
    async def call(p):
        return fn(p)
    return Generator('stub', call)


async def test_template_mode(svc, masters):
    r = await create_rag(masters, svc).ask(q=masters['rag']['exampleQuestions'][0])
    assert r['kind'] == 'rag'
    assert r['generation']['simulated'] is True
    assert r['citations'] and not r['unsupportedCitations']
    assert any(i['category'] == 'ancillary-supplies' for i in r['items'])
    assert all(i['retrievedVia'] for i in r['items'])


async def test_hybrid_surfaces_keyword_matches(svc, masters):
    r = await create_rag(masters, svc).ask(q=masters['rag']['exampleQuestions'][2])
    assert any('atorvastatin' in (i.get('activeIngredient') or '').lower() for i in r['items'][:3])


async def test_prompt_never_contains_account_data(svc, masters):
    seen = {}

    def gen(p):
        seen.update(p)
        return 'See [MP-100001].'
    r = await create_rag(masters, svc, stub(gen)).ask(q='unit-dose pouches', persona='riverbend')
    assert r['items'][0]['account']
    assert 'ONLY the catalog excerpts' in seen['system']
    user = re.sub('never state or estimate prices', '', seen['user'], flags=re.I)
    assert not re.search(r'price|in stock|backordered|\$\d', user, re.I)


async def test_unsupported_citations_flagged(svc, masters):
    rag = create_rag(masters, svc, stub(lambda p: f"Try [MP-999998] or [{extract_citations(p['user'])[0]}]."))
    r = await rag.ask(q='refrigerated vaccines')
    assert r['unsupportedCitations'] == ['MP-999998']


async def test_clinical_refused_before_generation(svc, masters):
    called = []
    r = await create_rag(masters, svc, stub(lambda p: called.append(1) or '')).ask(q='what is a safe dose for children')
    assert r['blocked'] is True and not called


async def test_identifier_short_circuit(svc, masters):
    assert (await create_rag(masters, svc).ask(q='MP-100001'))['kind'] == 'identifier'


def test_helpers():
    assert extract_citations('a [MP-100001] b [MP-100001] [NW-100002]') == ['MP-100001', 'NW-100002']
    f = fuse([{'name': 'v', 'items': [{'sku': 'A'}, {'sku': 'B'}]}, {'name': 'k', 'items': [{'sku': 'B'}]}], 2)
    assert f[0]['item']['sku'] == 'B'


async def test_http_ask_and_status(http):
    assert 'SIMULATED' in (await http.get('/api/status')).json()['ragLabel']
    r = (await http.get('/api/ask', params={'q': 'prefilled syringe vaccines'})).json()
    assert r['answer'] and r['citations']



def test_anthropic_gateway_config():
    import pytest as _pytest
    from catalog_demo.rag import create_generator
    assert create_generator({}) is None
    g = create_generator({'LLM_PROVIDER': 'anthropic', 'LLM_MODEL': 'm', 'AI_GATEWAY_API_KEY': 'k',
                          'ANTHROPIC_BASE_URL': 'https://gw.example.com/anthropic/v1/'})
    assert g.label == 'Anthropic m via gateway'
    assert create_generator({'LLM_PROVIDER': 'anthropic', 'LLM_MODEL': 'm', 'ANTHROPIC_API_KEY': 'k'}).label == 'Anthropic m'
    with _pytest.raises(ValueError):
        create_generator({'LLM_PROVIDER': 'anthropic', 'LLM_MODEL': 'm', 'ANTHROPIC_API_KEY': ''})


async def test_openai_gateway_responses_api(monkeypatch):
    """LLM_GATEWAY_URL routes to <gateway>/<provider>/v1; Responses API by default; temperature dropped when rejected."""
    import json as _json

    import httpx as _httpx

    from catalog_demo.rag import create_generator
    seen = []

    def handler(req):
        body = _json.loads(req.content)
        seen.append((str(req.url), req.headers.get('authorization'), 'temperature' in body))
        if 'temperature' in body:
            return _httpx.Response(400, json={'error': {'message': "Unsupported parameter: 'temperature'", 'param': 'temperature'}})
        return _httpx.Response(200, json={'output': [{'type': 'reasoning'},
                                                     {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Grounded [NW-100001]'}]}]})

    real = _httpx.AsyncClient
    monkeypatch.setattr(_httpx, 'AsyncClient', lambda **kw: real(transport=_httpx.MockTransport(handler), **kw))
    env = {'LLM_PROVIDER': 'openai', 'LLM_MODEL': 'gpt-x', 'LLM_GATEWAY_URL': 'https://gw.example.com/', 'AI_GATEWAY_API_KEY': 'gk',
           'OPENAI_API_KEY': 'direct', 'ANTHROPIC_BASE_URL': 'https://elsewhere/anthropic'}
    g = create_generator(env)
    assert g.label == 'OpenAI gpt-x via gateway'
    assert await g.generate({'system': 's', 'user': 'u'}) == 'Grounded [NW-100001]'
    assert seen == [('https://gw.example.com/openai/v1/responses', 'Bearer gk', True),
                    ('https://gw.example.com/openai/v1/responses', 'Bearer gk', False)]
    # The same gateway setting serves Anthropic, ahead of a shell-wide ANTHROPIC_BASE_URL.
    assert create_generator({**env, 'LLM_PROVIDER': 'anthropic'}).label == 'Anthropic gpt-x via gateway'
    assert create_generator({'LLM_PROVIDER': 'openai', 'LLM_MODEL': 'm', 'OPENAI_API_KEY': 'k'}).label == 'OpenAI m'
