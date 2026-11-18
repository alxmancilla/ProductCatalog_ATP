import { test, describe } from 'node:test';
import assert from 'node:assert/strict';
import { loadProfile } from '../src/profile.js';
import { generateCatalog } from '../src/generate.js';
import { buildJsonSchema, buildOffersJsonSchema, buildAccountListsJsonSchema, SCHEMA_VERSION, validateProduct } from '../src/schema.js';
import { familyPipeline, productIndexes, keywordPipeline, searchIndexDefinition, identifierQuery } from '../src/pipelines.js';
import { createApp } from '../src/server.js';

const masters = loadProfile('masters-pharma');
const ENV = { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local', PROFILE: 'masters-pharma' };

describe('schema versioning + bounded account lists (assessment 7, 8)', () => {
  test('all generated documents carry schemaVersion; validators require it', () => {
    const { products, offers, accountLists } = generateCatalog(masters);
    for (const d of [...products, ...offers, ...accountLists]) assert.equal(d.schemaVersion, SCHEMA_VERSION);
    for (const v of [buildJsonSchema(masters), buildOffersJsonSchema(masters), buildAccountListsJsonSchema(masters)]) {
      assert.ok(v.$jsonSchema.required.includes('schemaVersion'));
      assert.equal(v.$jsonSchema.properties.schemaVersion.bsonType, 'int');
    }
    const { schemaVersion, ...noVersion } = products[0];
    assert.match(validateProduct(masters, noVersion).join(), /missing schemaVersion/);
  });
  test('account list items array is bounded and typed', () => {
    const s = buildAccountListsJsonSchema(masters).$jsonSchema;
    assert.ok(s.properties.items.maxItems >= masters.accountData.reorder.itemsPerAccount);
    assert.ok(Number.isInteger(s.properties.items.maxItems));
    assert.equal(s.properties.items.items.properties.sku.pattern, masters.catalog.skuPattern);
  });
});

describe('family page in one query (assessment 3, 4)', () => {
  test('$lookup to offers is added ONLY for an entitled account', () => {
    const pub = familyPipeline(masters, { productId: 'MPP-01081' });
    assert.ok(!pub.some((s) => s.$lookup), 'no offers join for anonymous/pending personas');
    const buyer = familyPipeline(masters, { productId: 'MPP-01081', accountId: 'ACCT-1001' });
    const lk = buyer.find((s) => s.$lookup).$lookup;
    assert.equal(lk.from, 'offers');
    assert.equal(lk.localField, 'sku');
    assert.equal(lk.foreignField, 'sku');
    assert.deepEqual(lk.pipeline[0], { $match: { accountId: 'ACCT-1001' } });
    assert.deepEqual(buyer[0], { $match: { productId: 'MPP-01081', status: 'active' } });
    assert.deepEqual(buyer[1], { $sort: { _id: 1 } });
  });
  test('{productId, _id} index serves equality + sort; identifier $or still fully indexed', () => {
    const idx = productIndexes(masters);
    assert.deepEqual(idx.find((i) => i.name === 'productId_id').key, { productId: 1, _id: 1 });
    const first = new Set(['_id', ...idx.map((i) => Object.keys(i.key)[0])]);
    for (const b of identifierQuery(masters, 'X').$or) assert.ok(first.has(Object.keys(b)[0]));
  });
  test('family endpoint: buyer gets prices from the joined offers; public gets none', async () => {
    const { ux } = await createApp(ENV);
    const b = await ux.family('MPP-01081', { personaId: 'riverbend' });
    assert.ok(b.variants.every((v) => v.account?.price > 0));
    assert.equal(b.debug.roundTrips, 1);
    const p = await ux.family('MPP-01081', { personaId: 'pending' });
    assert.ok(p.variants.every((v) => !v.account));
  });
});

describe('browse sorted by shopper title (assessment 9)', () => {
  test('browse uses $search sort on title (token-indexed)', () => {
    assert.deepEqual(keywordPipeline(masters, { q: '' })[0].$search.sort, { title: 1 });
    const t = [].concat(searchIndexDefinition(masters).mappings.fields.title);
    assert.ok(t.some((d) => d.type === 'token'));
  });
});

describe('parallel descriptive path (assessment 2)', () => {
  test('hybrid accepts a precomputed query vector (no second embedding call)', async () => {
    const { svc } = await createApp(ENV);
    let calls = 0;
    const orig = svc.embedder.embedQuery;
    svc.embedder.embedQuery = async (q) => { calls += 1; return orig(q); };
    const v = await orig('bulk bottles');
    await svc.hybrid({ q: 'bulk bottles', limit: 5, queryVector: v });
    assert.equal(calls, 0);
  });
});

describe('blue/green versioned search indexes', async () => {
  const P = await import('../src/pipelines.js');
  test('index names are content-addressed: same definition → same name; change → new name', () => {
    const def = P.searchIndexDefinition(masters);
    const a = P.versionedIndexName('catalog_search', def);
    assert.match(a, /^catalog_search_[0-9a-f]{8}$/);
    assert.equal(P.versionedIndexName('catalog_search', structuredClone(def)), a);
    const changed = structuredClone(def); changed.mappings.fields.newField = { type: 'token' };
    assert.notEqual(P.versionedIndexName('catalog_search', changed), a);
  });
  test('switching the active pointer changes every $search / $vectorSearch / $rankFusion stage', () => {
    const before = { ...P.INDEX };
    try {
      P.setActiveIndexes({ search: 'catalog_search_v2', vector: 'catalog_vector_v2' });
      const all = JSON.stringify([
        P.keywordPipeline(masters, { q: 'x' }), P.keywordResultsPipeline(masters, { q: 'x' }), P.autocompletePipeline(masters, 'x'),
        P.vectorPipeline(masters, { queryVector: [0] }),
        P.rankFusionPipeline(masters, { q: 'x', queryVector: [0], intents: [{ path: 'category', value: 'otc' }] }),
      ]);
      assert.ok(!/"index":"catalog_(search|vector)"/.test(all), 'no stage may use the unversioned base name');
      assert.equal(all.match(/catalog_search_v2/g).length, 5); // keyword, results-only, autocomplete, 2 fusion inputs
      assert.equal(all.match(/catalog_vector_v2/g).length, 2);
    } finally { P.setActiveIndexes(before); }
  });
});

describe('least-privilege access model', () => {
  test('mock mode reports its access model; Atlas engine requires a public URI', async () => {
    const { svc } = await createApp(ENV);
    assert.match(svc.status.accessModel, /mock/);
    const { createAtlasEngine } = await import('../src/engines/atlas.js');
    await assert.rejects(createAtlasEngine(masters, {}), /MONGODB_URI_PUBLIC/);
  });
});
