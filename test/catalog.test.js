import { test, describe, before } from 'node:test';
import assert from 'node:assert/strict';
import { loadProfile, validateProfile, facetFieldsFor, allFacetPaths } from '../src/profile.js';
import { generateCatalog } from '../src/generate.js';
import { createCatalogService } from '../src/catalog.js';
import { validateProduct } from '../src/schema.js';
import { matchesExpectation } from '../src/evaluate.js';
import { searchIndexDefinition, vectorIndexDefinition, vectorPipeline, keywordPipeline, identifierQuery, productIndexes, searchOperator } from '../src/pipelines.js';
import { searchPaths } from '../src/profile.js';
import { buildOffersJsonSchema } from '../src/schema.js';
import { createApp } from '../src/server.js';

const ENV = { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local' };
const masters = loadProfile('masters-pharma');
const northwind = loadProfile('northwind-outdoor');
let svc;
before(async () => { svc = await createCatalogService(masters, ENV); });

describe('retailer profiles', () => {
  test('both profiles are valid and share no hard-coded categories', () => {
    assert.deepEqual(validateProfile(masters), []);
    assert.deepEqual(validateProfile(northwind), []);
    assert.equal(masters.categories.length, 7);
    assert.ok(!northwind.categories.some((c) => masters.categories.find((m) => m.id === c.id)));
  });
  test('profile validation catches a restricted field listed as public', () => {
    const bad = structuredClone(masters);
    bad.visibility.publicProductFields.push('price');
    assert.match(validateProfile(bad).join(), /restricted field price/);
  });
});

describe('synthetic data', () => {
  test('is deterministic, covers every category, and stays schema-valid', () => {
    const a = generateCatalog(masters), b = generateCatalog(masters);
    assert.deepEqual(a.products.map((p) => p.sku), b.products.map((p) => p.sku));
    for (const c of masters.categories) assert.ok(a.products.some((p) => p.category === c.id), c.id);
    for (const p of a.products) assert.deepEqual(validateProduct(masters, p), []);
  });
  test('product documents never contain restricted fields', () => {
    const { products } = generateCatalog(masters);
    for (const f of masters.visibility.restrictedFields) assert.ok(products.every((p) => !(f.key in p)), f.key);
  });
  test('supports the 15,000+ SKU option', () => {
    const r = generateCatalog(masters, { count: 15000 });
    assert.equal(r.products.length, 15000);
    assert.equal(new Set(r.products.map((p) => p.sku)).size, 15000);
  });
  test('validator rejects a record missing category-required attributes', () => {
    const [p] = generateCatalog(masters).products.filter((x) => x.category === 'ancillary-supplies');
    const bad = { ...p, attributes: { ...p.attributes } }; delete bad.attributes.supplyType;
    assert.match(validateProduct(masters, bad).join(), /requires attributes.supplyType/);
  });
});

describe('keyword search, autocomplete and facets', () => {
  test('ranks ingredient matches first', async () => {
    const r = await svc.search({ q: 'atorvastatin' });
    assert.equal(r.kind, 'keyword');
    assert.ok(r.items.slice(0, 10).every((i) => /atorvastatin/i.test(i.activeIngredient)));
  });
  test('"unit dose" ranks unit-dose packaging first', async () => {
    const r = await svc.search({ q: 'unit dose' });
    assert.ok(r.items.slice(0, 10).every((i) => i.handlingFlags.includes('Unit dose')), r.items.slice(0, 10).map((i) => i.name).join('\n'));
  });
  test('synonyms expand "ud" to unit-dose products', async () => {
    const r = await svc.search({ q: 'ud' });
    assert.ok(r.items.slice(0, 5).every((i) => i.handlingFlags.includes('Unit dose')));
  });
  test('autocomplete suggests from prefixes', async () => {
    const r = await svc.autocomplete('ator');
    assert.ok(r.items.length > 0 && r.items.every((i) => /atorvastatin/i.test(i.name)));
  });
  test('category + attribute filters are authoritative', async () => {
    const r = await svc.search({ q: '', category: 'generic-drugs', filters: { 'attributes.packageType': ['Unit-dose blister'] } });
    assert.ok(r.total > 0);
    assert.ok(r.items.every((i) => i.category === 'generic-drugs' && i.attributes.packageType === 'Unit-dose blister'));
  });
  test('facets adapt to the selected category', async () => {
    const paths = (cat) => facetFieldsFor(masters, cat).map((f) => f.path);
    assert.ok(paths('generic-drugs').includes('attributes.dosageForm'));
    assert.ok(paths('ancillary-supplies').includes('attributes.supplyType'));
    assert.ok(!paths(undefined).some((p) => p.startsWith('attributes.')));
    const r = await svc.search({ q: '', category: 'ancillary-supplies' });
    assert.ok(r.facets.find((f) => f.path === 'attributes.supplyType').buckets.some((b) => b.value === 'Syringe'));
  });
});

describe('exact identifier lookup', () => {
  test('SKU returns exactly one deterministic match (case-insensitive)', async () => {
    for (const q of ['MP-100001', 'mp-100001', '  MP-100001 ']) {
      const r = await svc.search({ q });
      assert.equal(r.kind, 'identifier');
      assert.equal(r.items.length, 1);
      assert.equal(r.items[0].sku, 'MP-100001');
    }
  });
  test('unknown SKU returns no results instead of fuzzy guesses', async () => {
    const r = await svc.search({ q: 'MP-999999' });
    assert.equal(r.kind, 'identifier');
    assert.equal(r.items.length, 0);
  });
  test('identifier typed into semantic search uses exact lookup, not vectors', async () => {
    const r = await svc.semantic({ q: 'MP-100001' });
    assert.equal(r.kind, 'identifier');
  });
});

describe('public vs authorized response boundary', () => {
  const restrictedKeys = masters.visibility.restrictedFields.map((f) => f.key);
  const hasRestrictedValue = (obj) => JSON.stringify(obj).match(new RegExp(`"(${restrictedKeys.join('|')})":(?!"[a-zA-Z]+")`));
  test('public and pending personas receive no restricted values', async () => {
    for (const personaId of ['public', 'pending', undefined, 'nonexistent']) {
      const r = await svc.search({ q: 'syringe', personaId });
      assert.ok(r.items.every((i) => !i.account), personaId);
      assert.ok(r.items.every((i) => i.restricted.every((f) => !f.visible)));
      assert.ok(!JSON.stringify(r.items).includes('"price":'));
      const d = await svc.product('MP-100001', personaId);
      assert.equal(d.product.account, undefined);
    }
  });
  test('licensed buyers see only configured fields, with account-specific prices', async () => {
    const a = await svc.product('MP-100001', 'riverbend');
    const b = await svc.product('MP-100001', 'summit');
    assert.deepEqual(Object.keys(a.product.account).sort(), ['accountId', 'currency', ...restrictedKeys].sort());
    assert.equal(a.product.account.accountId, 'ACCT-1001');
    assert.notEqual(a.product.account.price, b.product.account.price);
    assert.ok(!hasRestrictedValue({ ...a.product, account: undefined, restricted: undefined }));
  });
  test('the same code applies a different profile’s restricted fields', async () => {
    const nw = await createCatalogService(northwind, ENV);
    const pub = await nw.product('NW-100001', 'public');
    const mem = await nw.product('NW-100001', 'member');
    assert.equal(pub.product.account, undefined);
    assert.deepEqual(Object.keys(mem.product.account).sort(), ['accountId', 'currency', 'inventoryStatus', 'price']);
    assert.ok(!('quantityBand' in mem.product.account), 'quantityBand is not configured for Northwind');
  });
});

describe('semantic discovery (vector)', () => {
  for (const ex of masters.discoveryExamples.semantic) {
    test(`"${ex.query}" → ${JSON.stringify(ex.expect)}`, async () => {
      const r = await svc.semantic({ q: ex.query, limit: 5 });
      const rel = r.items.map((i) => matchesExpectation(i, ex.expect));
      assert.ok(rel[0], `top result should match; got ${r.items[0]?.name}`);
      // Results are grouped into product families, so relevance is counted per family:
      // P@5 must reach 0.6, or every relevant family if the seed catalog has fewer than 3.
      const available = new Set(generateCatalog(masters).products.filter((p) => matchesExpectation(p, ex.expect)).map((p) => p.productId)).size;
      assert.ok(rel.filter(Boolean).length >= Math.min(3, available), `P@5 too low; got ${rel} (relevant families ${available})`);
      assert.ok(r.items.every((i) => typeof i.why.similarity === 'number'));
    });
  }
  test('example profile semantic queries return their expected category first', async () => {
    const nw = await createCatalogService(northwind, ENV);
    for (const ex of northwind.discoveryExamples.semantic) {
      const r = await nw.semantic({ q: ex.query, limit: 5 });
      assert.ok(matchesExpectation(r.items[0], ex.expect), `${ex.query} → ${r.items[0]?.name}`);
    }
  });
  test('vector results respect structured pre-filters', async () => {
    const r = await svc.semantic({ q: 'individually sealed single doses', category: 'otc' });
    assert.ok(r.items.length && r.items.every((i) => i.category === 'otc'));
  });
  test('clinical-intent queries are refused for the Masters profile', async () => {
    for (const q of ['what treats a headache', 'substitute for Lipravex', 'is this safe for children', 'symptoms of flu']) {
      const r = await svc.semantic({ q });
      assert.equal(r.blocked, true, q);
      assert.equal(r.items.length, 0);
    }
  });
  test('responses carry the relevance disclaimer and say whether vectors are simulated', async () => {
    const r = await svc.semantic({ q: 'refrigerated products' });
    assert.match(r.note, /does not establish equivalence/);
    assert.match(svc.status.vectorLabel, /SIMULATED/);
  });
});

describe('Atlas definitions generated from the profile', () => {
  test('search index maps every facet path as token', () => {
    const def = searchIndexDefinition(masters);
    const lookup = (path) => path.split('.').reduce((o, k, i, arr) => (i < arr.length - 1 ? o[k].fields : o[k]), def.mappings.fields);
    for (const p of allFacetPaths(masters)) {
      const f = [].concat(lookup(p));
      assert.ok(f.some((x) => x.type === 'token'), p);
    }
    assert.equal(def.mappings.dynamic, false);
  });
  test('vector pipeline is first-stage $vectorSearch with indexed filters only', () => {
    const pipe = vectorPipeline(masters, { queryVector: [0.1], limit: 12, category: 'otc', filters: { 'attributes.packageType': ['Bottle'], 'attributes.strength': ['10 mg'] } });
    const vs = pipe[0].$vectorSearch;
    assert.ok(vs.numCandidates <= 10000 && vs.numCandidates >= vs.limit);
    const used = JSON.stringify(vs.filter);
    assert.ok(!used.includes('attributes.strength'), 'non-indexed filter must be dropped');
    const v = vectorIndexDefinition(masters, 1024);
    assert.equal(v.fields[0].numDimensions, 1024);
  });
  test('keyword pipeline: one round trip, grouped should clauses, public projection only', () => {
    const pipe = keywordPipeline(masters, { q: 'syringe' });
    assert.equal(pipe.length, 3, '$search(+facet collector), $addFields score, $facet — no separate $searchMeta call');
    const should = pipe[0].$search.facet.operator.compound.should;
    assert.ok(should.length <= 8, `should clauses: ${should.length}`);
    const facet = pipe.at(-1).$facet;
    assert.deepEqual(facet.meta[0], { $replaceWith: '$$SEARCH_META' });
    assert.ok(facet.docs.some((st) => st.$group?._id === '$productId'), 'results grouped into product families');
    const proj = facet.docs.at(-1).$project;
    for (const f of masters.visibility.restrictedFields) assert.ok(!(f.key in proj));
    assert.ok(!('embedding' in proj));
  });
});

describe('B-tree indexes and validators', () => {
  test('every $or branch of the identifier lookup has an index; sku uses _id', () => {
    const q = identifierQuery(masters, 'X');
    const indexed = new Set(['_id', ...productIndexes(masters).map((i) => Object.keys(i.key)[0])]);
    for (const branch of q.$or) assert.ok(indexed.has(Object.keys(branch)[0]), JSON.stringify(branch));
    assert.ok(q.$or.some((b) => '_id' in b) && !q.$or.some((b) => 'sku' in b));
    assert.ok(!productIndexes(masters).some((i) => 'sku' in i.key), 'no index duplicating _id');
    assert.equal(productIndexes(masters).find((i) => i.key.sapMaterialNumber).unique, true);
  });
  test('grouped text clauses still cover every weighted search path once', () => {
    const op = searchOperator(masters, { q: 'x' }).compound.should.filter((c) => c.text && c.text.synonyms);
    const covered = op.flatMap((c) => [].concat(c.text.path));
    assert.deepEqual(covered.sort(), searchPaths(masters).map((p) => p.path).sort());
  });
  test('offers validator accepts generated offers and rejects bad ones', () => {
    const schema = buildOffersJsonSchema(masters).$jsonSchema;
    const { offers } = generateCatalog(masters);
    const ok = (o) => schema.required.every((k) => o[k] !== undefined) && new RegExp(schema.properties.sku.pattern).test(o.sku)
      && schema.properties.inventoryStatus.enum.includes(o.inventoryStatus) && o.price >= 0;
    assert.ok(offers.every(ok));
    assert.ok(!ok({ ...offers[0], inventoryStatus: 'Maybe' }));
  });
});

describe('HTTP API', () => {
  test('server applies persona header and ignores non-profile filters', async () => {
    const { server } = await createApp({ ...ENV, PROFILE: 'masters-pharma' });
    await new Promise((r) => server.listen(0, r));
    const base = `http://127.0.0.1:${server.address().port}`;
    try {
      const pub = await (await fetch(`${base}/api/search?q=syringe`)).text();
      assert.ok(!pub.includes('"price":'));
      const buyer = await (await fetch(`${base}/api/search?q=syringe`, { headers: { 'x-demo-persona': 'riverbend' } })).json();
      assert.ok(buyer.items[0].account.price > 0);
      const evil = await (await fetch(`${base}/api/search?q=&f.%24where=1&f.attributes.dosageForm=Tablet`)).json();
      assert.ok(evil.items.every((i) => i.attributes.dosageForm === 'Tablet'));
      assert.equal((await fetch(`${base}/api/products/NOPE-1`)).status, 404);
    } finally { server.close(); }
  });
});
