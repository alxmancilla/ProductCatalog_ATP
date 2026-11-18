import { test, describe } from 'node:test';
import assert from 'node:assert/strict';
import { loadProfile } from '../src/profile.js';
import { createCatalogService } from '../src/catalog.js';
import { createReranker, checkEmbeddingCompatibility } from '../src/embed.js';
import { vectorIndexDefinition, familyPipeline } from '../src/pipelines.js';

const masters = loadProfile('masters-pharma');
const voyage = (model, queryModel = model, dims = 1024) => ({ id: `voyage:${model}`, model, queryModel, dims });

describe('reranker selection', () => {
  test('off without a key, with RERANK=off, or with local embeddings', () => {
    assert.equal(createReranker({}), null);
    assert.equal(createReranker({ VOYAGE_API_KEY: 'k', RERANK: 'off' }), null);
    assert.equal(createReranker({ VOYAGE_API_KEY: 'k', EMBEDDING_PROVIDER: 'local' }), null);
  });
  test('defaults to rerank-3; model is configurable', () => {
    assert.equal(createReranker({ VOYAGE_API_KEY: 'k' }).model, 'rerank-3');
    assert.equal(createReranker({ VOYAGE_API_KEY: 'k', VOYAGE_RERANK_MODEL: 'rerank-3-lite' }).model, 'rerank-3-lite');
  });
});

describe('rerank stage', () => {
  test('over-fetches, reorders by reranker, keeps first-stage score; falls back on error', async () => {
    const svc = await createCatalogService(masters, { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local' });
    let seen = 0;
    const fake = { model: 'fake', id: 'fake', label: 'fake', async rerank(q, docs, k) { seen = docs.length; return docs.map((_, i) => ({ index: docs.length - 1 - i, score: 1 - i / 100 })).slice(0, k); } };
    const plain = await svc.semantic({ q: 'unit dose tablets', limit: 4 });
    const withRr = await createCatalogService(masters, { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local' }, { reranker: fake });
    const r = await withRr.semantic({ q: 'unit dose tablets', limit: 4 });
    assert.equal(seen, 12, 'fetches 3x limit candidates');
    assert.equal(r.items.length, 4);
    assert.ok(r.items.every((i) => typeof i.why.rerankScore === 'number' && typeof i.why.similarity === 'number'));
    assert.equal(r.debug.rerank.model, 'fake');
    assert.equal(plain.debug.rerank, undefined);
    const broken = await createCatalogService(masters, { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local' }, { reranker: { ...fake, async rerank() { throw new Error('boom'); } } });
    const b = await broken.hybrid({ q: 'unit dose tablets', limit: 4 });
    assert.equal(b.items.length, 4);
    assert.match(b.debug.rerank.error, /boom/);
  });
});

describe('embedding compatibility check', () => {
  test('same model ok; voyage-4 family ok; other model warns; dims mismatch is fatal', () => {
    assert.ok(checkEmbeddingCompatibility({ model: 'voyage:voyage-4-large', dims: 1024 }, voyage('voyage-4-large')).ok);
    assert.ok(checkEmbeddingCompatibility({ model: 'voyage:voyage-4-large', dims: 1024 }, voyage('voyage-4-large', 'voyage-4-lite')).ok);
    assert.ok(checkEmbeddingCompatibility({ model: 'voyage:voyage-4-large', dims: 1024 }, voyage('voyage-4-lite')).ok);
    const bad = checkEmbeddingCompatibility({ model: 'voyage:voyage-3-large', dims: 1024 }, voyage('voyage-4-large'));
    assert.equal(bad.ok, false); assert.ok(!bad.fatal);
    assert.equal(checkEmbeddingCompatibility({ model: 'local-hash-512', dims: 512 }, voyage('voyage-4-large')).fatal, true);
    assert.ok(checkEmbeddingCompatibility(null, voyage('voyage-4-large')).ok);
  });
});

describe('index + lookup review items', () => {
  test('vector index uses scalar quantization by default; none omits it', () => {
    assert.equal(vectorIndexDefinition(masters, 1024).fields[0].quantization, 'scalar');
    assert.equal(vectorIndexDefinition(masters, 1024, 'none').fields[0].quantization, undefined);
  });
  test('offers $lookup uses localField/foreignField equality', () => {
    const lk = familyPipeline(masters, { productId: 'MPP-01081', accountId: 'ACCT-1001' }).find((s) => s.$lookup).$lookup;
    assert.deepEqual([lk.localField, lk.foreignField], ['sku', 'sku']);
  });
});
