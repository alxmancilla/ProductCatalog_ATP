import { test, describe, before } from 'node:test';
import assert from 'node:assert/strict';
import { Binary } from 'mongodb';
import { loadProfile } from '../src/profile.js';
import { createCatalogService } from '../src/catalog.js';
import { createRag } from '../src/rag.js';
import { keywordPipeline, keywordResultsPipeline, vectorPipeline, rankFusionPipeline } from '../src/pipelines.js';
import { toStoredVectors, vectorToArray, approxVectorBytes } from '../src/vectors.js';
import { buildJsonSchema } from '../src/schema.js';

const ENV = { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local' };
const masters = loadProfile('masters-pharma');
let svc;
before(async () => { svc = await createCatalogService(masters, ENV); });

describe('item 5 — compact vector storage (BSON float32 binData)', () => {
  test('round-trips through Binary vector subtype and is ~3× smaller', () => {
    const vec = Array.from({ length: 1024 }, (_, i) => Math.sin(i) / 10);
    const [doc] = toStoredVectors([{ embedding: vec, embeddingMeta: {} }], Binary, 'binData');
    assert.ok(doc.embedding instanceof Binary);
    assert.equal(doc.embedding.sub_type, 9, 'BSON vector subtype');
    assert.equal(doc.embeddingMeta.storage, 'binData-float32');
    const back = vectorToArray(doc.embedding);
    assert.equal(back.length, 1024);
    assert.ok(back.every((x, i) => Math.abs(x - vec[i]) < 1e-6), 'float32 precision preserved');
    assert.ok(approxVectorBytes(1024, 'array') / approxVectorBytes(1024, 'binData') > 3);
  });
  test('array format leaves vectors untouched; validator accepts both', () => {
    const [doc] = toStoredVectors([{ embedding: [0.1, 0.2] }], Binary, 'array');
    assert.ok(Array.isArray(doc.embedding));
    assert.deepEqual(buildJsonSchema(masters).$jsonSchema.properties.embedding.bsonType, ['array', 'binData']);
  });
  test('under-the-hood view no longer mutates the in-memory catalog', async () => {
    await svc.under('MP-100001');
    await svc.under('MP-100001');
    const raw = await svc.engine.rawDocument('MP-100001');
    assert.ok(raw.embedding.every((x) => typeof x === 'number'));
    const r = await svc.semantic({ q: 'individually sealed unit-dose pouches' });
    assert.ok(r.items.length > 0);
  });
});

describe('item 6 — exact (ENN) vector search for selective filters', () => {
  test('no filter → ANN 20×', async () => {
    const p = await svc.vectorPlan({});
    assert.equal(p.exact, false);
    assert.equal(p.candidateFactor, 20);
  });
  test('small category (< 5% of catalog) → exact; pipeline omits numCandidates', async () => {
    const p = await svc.vectorPlan({ category: 'vaccines' });
    assert.equal(p.exact, true, p.reason);
    const vs = vectorPipeline(masters, { queryVector: [0], limit: 12, category: 'vaccines', plan: p })[0].$vectorSearch;
    assert.equal(vs.exact, true);
    assert.ok(!('numCandidates' in vs));
  });
  test('broad category + attribute filters → ANN with 40× candidates (capped at 10,000)', async () => {
    const p = await svc.vectorPlan({ category: 'generic-drugs', filters: { 'attributes.packageType': ['Bottle'] } });
    assert.equal(p.exact, false);
    assert.equal(p.candidateFactor, 40);
    const vs = vectorPipeline(masters, { queryVector: [0], limit: 300, plan: p })[0].$vectorSearch;
    assert.equal(vs.numCandidates, 10000);
  });
  test('semantic responses expose the plan for the presenter', async () => {
    const r = await svc.semantic({ q: 'refrigerated presentation', category: 'vaccines' });
    assert.equal(r.debug.plan.exact, true);
    assert.ok(r.items.every((i) => i.category === 'vaccines'));
  });
});

describe('item 7 — leaner RAG retrieval', () => {
  test('app-side hybrid uses results-only $search (no facet collector, no count)', async () => {
    const h = await svc.hybrid({ q: 'atorvastatin bulk bottles', limit: 6 });
    assert.equal(h.debug.roundTrips, 2);
    const kw = h.debug.keyword.equivalentAtlasPipeline;
    assert.ok(!kw[0].$search.facet && !kw[0].$search.count && !kw.some((s) => s.$facet));
    assert.ok(h.items.length <= 6 && h.items.every((i) => i.retrievedVia.length));
  });
  test('RAG uses hybrid retrieval and still returns cited, verified answers', async () => {
    const r = await createRag(masters, svc).ask({ q: masters.rag.exampleQuestions[2] });
    assert.ok(r.items.slice(0, 3).some((i) => /atorvastatin/i.test(i.activeIngredient)));
    assert.ok(r.citations.length && !r.unsupportedCitations.length);
    assert.match(r.debug.retrieval.executedBy, /reciprocal rank fusion/);
  });
  test('$rankFusion pipeline (8.0+) is one stage with $vectorSearch + limited $search inputs, shaping after fusion', () => {
    const plan = { exact: false, candidateFactor: 20 };
    const p = rankFusionPipeline(masters, { q: 'unit dose', queryVector: [0.1], limit: 6, plan });
    const { pipelines } = p[0].$rankFusion.input;
    assert.ok(pipelines.vector[0].$vectorSearch);
    assert.ok(pipelines.keyword[0].$search && pipelines.keyword[1].$limit, '$search must be limited inside $rankFusion');
    for (const stages of Object.values(pipelines)) assert.ok(!stages.some((s) => s.$project), 'no $project inside fusion inputs');
    assert.ok(p.at(-1).$project.score);
    assert.ok(!('embedding' in p.at(-1).$project));
  });
});

describe('item 8 — approximate counts', () => {
  test('keyword pipeline uses count.lowerBound; results-only pipeline has no count', () => {
    assert.deepEqual(keywordPipeline(masters, { q: 'x' })[0].$search.count, { type: 'lowerBound', threshold: 1000 });
    assert.ok(!keywordResultsPipeline(masters, { q: 'x' })[0].$search.count);
  });
  test('large result sets are flagged as a lower bound (15k catalog browse)', async () => {
    const big = await createCatalogService(masters, { ...ENV, SEED_COUNT: '3000' });
    const r = await big.search({ q: '' });
    assert.equal(r.totalIsLowerBound, true);
    const small = await svc.search({ q: 'atorvastatin' });
    assert.equal(small.totalIsLowerBound, false);
  });
});
