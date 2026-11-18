import { test, describe, before } from 'node:test';
import assert from 'node:assert/strict';
import { loadProfile } from '../src/profile.js';
import { createApp } from '../src/server.js';
import { isQuestion, suggestFilters } from '../src/experience.js';
import { generateCatalog } from '../src/generate.js';

const ENV = { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local', PROFILE: 'masters-pharma' };
const masters = loadProfile('masters-pharma');
let ux;
before(async () => { ({ ux } = await createApp(ENV)); });

describe('product titles and families', () => {
  test('every SKU has a shopper title shared by its family', () => {
    const { products } = generateCatalog(masters);
    const byFamily = new Map();
    for (const p of products) {
      assert.ok(p.title && p.title.length < p.name.length, p.sku);
      if (!byFamily.has(p.productId)) byFamily.set(p.productId, p.title);
      assert.equal(byFamily.get(p.productId), p.title, `family ${p.productId} has mixed titles`);
    }
  });
  test('family page returns all options, varying axes only, no redundant selectors', async () => {
    const f = await ux.family('MPP-01081', {});
    assert.ok(f.variants.length > 1 && f.variants.every((v) => v.productId === 'MPP-01081'));
    const keys = f.axes.map((a) => a.key);
    assert.ok(keys.includes('attributes.packageDescription') && keys.includes('manufacturer'));
    assert.ok(!keys.includes('attributes.packageType'), 'package type is implied by package description');
    assert.ok(!keys.includes('attributes.strength'), 'strength does not vary within a family');
    assert.ok(f.documents.length && f.icon);
  });
  test('family page respects the access boundary and offers in-stock alternatives to buyers', async () => {
    const pub = await ux.family('MPP-01081', { personaId: 'public' });
    assert.ok(pub.variants.every((v) => !v.account));
    assert.deepEqual(pub.inStockAlternatives, []);
    const buyer = await ux.family('MPP-01081', { personaId: 'riverbend' });
    assert.ok(buyer.variants.every((v) => v.account?.price > 0));
    assert.ok(buyer.inStockAlternatives.every((s) => buyer.variants.find((v) => v.sku === s).account.inventoryStatus === 'In stock'));
    assert.equal(buyer.ordering.enabled, false);
  });
  test('keyword results are grouped into families with variant counts', async () => {
    const r = await ux.find({ q: 'atorvastatin' });
    assert.equal(r.strategy.id, 'keyword');
    assert.ok(r.familyTotal < r.total, 'fewer families than SKUs');
    assert.equal(new Set(r.items.map((i) => i.productId)).size, r.items.length, 'one card per family');
    assert.ok(r.items.some((i) => i.variantCount > 1));
  });
});

describe('unified search box routing', () => {
  test('SKU and SAP number → exact lookup', async () => {
    assert.equal((await ux.find({ q: 'MP-100001' })).strategy.id, 'identifier');
    assert.equal((await ux.find({ q: '4100001' })).items[0].sku, 'MP-100001');
  });
  test('short query → keyword; descriptive → hybrid; question → answer; nonsense → fallback with note', async () => {
    assert.equal((await ux.find({ q: 'insulin syringe' })).strategy.id, 'keyword');
    assert.equal((await ux.find({ q: 'single doses sealed separately for medication carts' })).strategy.id, 'hybrid');
    const a = await ux.find({ q: 'Do you carry atorvastatin in bulk bottles?' });
    assert.equal(a.strategy.id, 'answer');
    assert.ok(a.answer && a.citations.length);
    const z = await ux.find({ q: 'zzqx' });
    assert.equal(z.strategy.id, 'fallback');
    assert.match(z.note, /No products contain/);
  });
  test('clinical question through the single box is refused', async () => {
    const r = await ux.find({ q: 'What treats a headache?' });
    assert.equal(r.blocked, true);
    assert.equal(r.items.length, 0);
  });
  test('isQuestion heuristic', () => {
    assert.ok(isQuestion('Which syringes are latex-free?'));
    assert.ok(isQuestion('do you have 1000 count bottles'));
    assert.ok(!isQuestion('unit dose atorvastatin'));
  });
});

describe('query → filter suggestions', () => {
  test('descriptive words become category-specific facet suggestions before a category is chosen', async () => {
    const r = await ux.find({ q: 'large bulk bottles for high-volume counting' });
    const s = r.suggestions.map((x) => `${x.path}=${x.value}`);
    assert.ok(s.includes('attributes.packageType=Bottle'), s.join(', '));
    assert.ok(s.includes('handlingFlags=Bulk pack'), s.join(', '));
  });
  test('handling phrases map to flags; active filters are not re-suggested', async () => {
    const facets = [{ path: 'handlingFlags', label: 'Handling', buckets: [{ value: 'Cold chain', count: 9 }, { value: 'Prefilled', count: 4 }] }];
    const s = suggestFilters(masters, 'products that stay refrigerated', facets, {});
    assert.deepEqual(s.map((x) => x.value), ['Cold chain']);
    assert.deepEqual(suggestFilters(masters, 'refrigerated prefilled', facets, { handlingFlags: ['Cold chain'] }).map((x) => x.value), ['Prefilled']);
  });
});

describe('reorder list (account-specific)', () => {
  test('buyers get their list with prices; public and pending personas do not', async () => {
    const r = await ux.reorder({ personaId: 'riverbend' });
    assert.equal(r.items.length, 12);
    assert.ok(r.items.every((i) => i.account?.price > 0 && i.history.timesOrdered > 0));
    const s = await ux.reorder({ personaId: 'summit' });
    assert.notDeepEqual(r.items.map((i) => i.sku).sort(), s.items.map((i) => i.sku).sort(), 'lists are per account');
    for (const personaId of ['public', 'pending', undefined]) {
      const x = await ux.reorder({ personaId });
      assert.equal(x.available, false);
      assert.equal(x.items.length, 0);
    }
  });
  test('reorder data is not exposed through the public profile', async () => {
    const { server } = await createApp(ENV);
    await new Promise((r) => server.listen(0, r));
    const base = `http://127.0.0.1:${server.address().port}`;
    try {
      const prof = await (await fetch(`${base}/api/profile`)).text();
      assert.ok(!prof.includes('accountPriceFactors') && !prof.includes('ACCT-1001:reorder'));
      const pub = await (await fetch(`${base}/api/reorder`)).json();
      assert.equal(pub.available, false);
      const fam = await (await fetch(`${base}/api/families/MPP-01081`, { headers: { 'x-demo-persona': 'riverbend' } })).json();
      assert.ok(fam.variants[0].account.price > 0);
      assert.equal((await fetch(`${base}/api/families/NOPE`)).status, 404);
    } finally { server.close(); }
  });
});

describe('recognised attributes as a hybrid ranking signal', async () => {
  const { rankFusionPipeline } = await import('../src/pipelines.js');
  test('$rankFusion gets a third "attributes" input (equals on token fields) only when intents exist', () => {
    const base = { q: 'x', queryVector: [0.1], limit: 6, plan: {}, weights: { vector: 0.6, keyword: 0.2, attributes: 0.25 } };
    const without = rankFusionPipeline(masters, base)[0].$rankFusion;
    assert.deepEqual(Object.keys(without.input.pipelines).sort(), ['keyword', 'vector']);
    assert.ok(!('attributes' in without.combination.weights));
    const withI = rankFusionPipeline(masters, { ...base, intents: [{ path: 'attributes.packageType', value: 'Bottle' }] })[0].$rankFusion;
    const attr = withI.input.pipelines.attributes;
    assert.deepEqual(attr[0].$search.compound.should, [{ equals: { path: 'attributes.packageType', value: 'Bottle' } }]);
    assert.ok(attr[1].$limit, '$search inside $rankFusion must be limited');
    assert.equal(withI.combination.weights.attributes, 0.25);
  });
  test('Smart search fixes the two known pure-vector misses via recognised attributes', async () => {
    const bulk = await ux.find({ q: 'large bulk bottles for high-volume counting' });
    assert.equal(bulk.strategy.id, 'hybrid');
    assert.equal(bulk.items[0].attributes.packageType, 'Bottle', bulk.items[0].title);
    assert.match(bulk.note, /attributes recognised/);
    const pf = await ux.find({ q: 'ready-to-use prefilled syringe presentation' });
    assert.ok(pf.items[0].handlingFlags.includes('Prefilled'), pf.items[0].title);
  });
  test('attributes signal is soft: it re-ranks but never removes non-matching results', async () => {
    const r = await ux.find({ q: 'ready-to-use prefilled syringe presentation' });
    assert.ok(r.items.length > 10, 'results are not limited to the few Prefilled products');
    assert.ok(r.items.some((i) => !i.handlingFlags.includes('Prefilled')), 'non-matching products still present');
  });
});
