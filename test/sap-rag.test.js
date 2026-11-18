import { test, describe, before } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadProfile } from '../src/profile.js';
import { generateCatalog } from '../src/generate.js';
import { createCatalogService, embedProducts } from '../src/catalog.js';
import { createEmbedder } from '../src/embed.js';
import { validateProduct, buildJsonSchema } from '../src/schema.js';
import { mapSourceRecord, planSourceSync } from '../src/sync/sourceSync.js';
import { createRag, extractCitations, fuse } from '../src/rag.js';
import { searchIndexDefinition } from '../src/pipelines.js';
import { createApp } from '../src/server.js';

const ENV = { DATA_MODE: 'mock', EMBEDDING_PROVIDER: 'local' };
const masters = loadProfile('masters-pharma');
const northwind = loadProfile('northwind-outdoor');
let svc;
before(async () => { svc = await createCatalogService(masters, ENV); });

describe('SAP as source of record', () => {
  test('every product carries an 18-digit SAP material number and SAP provenance', () => {
    const { products } = generateCatalog(masters);
    for (const p of products) {
      assert.match(p.sapMaterialNumber, /^\d{18}$/);
      assert.equal(p.sources.sap.materialNumber, p.sapMaterialNumber);
      assert.ok(!('erp' in p.sources));
    }
    assert.equal(new Set(products.map((p) => p.sapMaterialNumber)).size, products.length);
  });
  test('profiles without a source of record keep generic provenance', () => {
    const [p] = generateCatalog(northwind).products;
    assert.ok(p.sources.erp && !p.sapMaterialNumber);
  });
  test('validator and search index include the SAP identifier', () => {
    assert.ok(buildJsonSchema(masters).$jsonSchema.properties.sapMaterialNumber.pattern);
    const def = searchIndexDefinition(masters).mappings.fields.sapMaterialNumber;
    assert.ok([].concat(def).some((d) => d.type === 'token'));
    const [p] = generateCatalog(masters).products;
    assert.match(validateProduct(masters, { ...p, sapMaterialNumber: '123' }).join(), /18 digits/);
  });
  test('exact lookup by SAP material number works with or without leading zeros', async () => {
    for (const q of ['000000000004100001', '4100001']) {
      const r = await svc.search({ q });
      assert.equal(r.kind, 'identifier', q);
      assert.deepEqual(r.items.map((i) => i.sku), ['MP-100001']);
    }
    assert.equal((await svc.product('4100001')).product.sku, 'MP-100001');
  });
  test('field map converts SAP records (padding, numbers, lists, deletion flag)', () => {
    const m = mapSourceRecord(masters, { MATNR: '4100001', ZZ_PACK_COUNT: '100', ZZ_HANDLING: 'Unit dose|Bulk pack', LVORM: 'x' });
    assert.equal(m.key, '000000000004100001');
    assert.equal(m.patch.attributes.packCount, 100);
    assert.deepEqual(m.patch.handlingFlags, ['Unit dose', 'Bulk pack']);
    assert.equal(m.deleted, true);
  });
  test('sample SAP delta → update+re-embed, insert, discontinue, reject invalid', async () => {
    const { products } = generateCatalog(masters);
    await embedProducts(masters, createEmbedder(masters, ENV), products);
    const byId = new Map(products.map((p) => [p.sapMaterialNumber, p]));
    const { records } = JSON.parse(readFileSync(`${masters._dir}/sap-delta.sample.json`, 'utf8'));
    const plan = await planSourceSync(masters, records, async (id) => byId.get(id) || null);
    const upd = plan.upserts.find((u) => u.op === 'update');
    assert.equal(upd.doc.sku, 'MP-100001');
    assert.equal(upd.reembed, true, 'packaging text changed → embedding must refresh');
    assert.equal(upd.doc.attributes.strength, '5 mg', 'unchanged attributes are preserved');
    assert.equal(plan.upserts.find((u) => u.op === 'insert').doc.sku, 'MP-199001');
    assert.deepEqual(plan.deactivations.map((d) => d._id), ['MP-100002']);
    assert.match(plan.rejected[0].problems.join(), /dosageForm/);
  });
  test('re-sending an identical record is a no-op (no needless re-embedding)', async () => {
    const [p] = generateCatalog(masters).products;
    await embedProducts(masters, createEmbedder(masters, ENV), [p]);
    const plan = await planSourceSync(masters, [{ MATNR: p.sapMaterialNumber, MAKTX: p.name }], async () => p);
    assert.deepEqual(plan.unchanged, [p.sku]);
    assert.equal(plan.reembed.length, 0);
  });
});

describe('RAG', () => {
  test('template mode answers only with retrieved, cited SKUs and is labeled simulated', async () => {
    const rag = createRag(masters, svc);
    const r = await rag.ask({ q: masters.rag.exampleQuestions[0] });
    assert.equal(r.kind, 'rag');
    assert.equal(r.generation.simulated, true);
    assert.ok(r.citations.length > 0 && r.unsupportedCitations.length === 0);
    assert.ok(r.items.some((i) => i.category === 'ancillary-supplies'));
    assert.ok(r.items.every((i) => i.retrievedVia.length));
  });
  test('hybrid retrieval surfaces exact keyword matches (atorvastatin bulk bottles)', async () => {
    const r = await createRag(masters, svc).ask({ q: masters.rag.exampleQuestions[2] });
    assert.ok(r.items.slice(0, 3).some((i) => /atorvastatin/i.test(i.activeIngredient)), r.items.map((i) => i.name).join('\n'));
  });
  test('prompt contains catalog content but never account price or stock, even for buyers', async () => {
    let seen;
    const rag = createRag(masters, svc, { generator: { label: 'stub', generate: async (p) => { seen = p; return 'See [MP-100001].'; } } });
    const r = await rag.ask({ q: 'unit-dose pouches', personaId: 'riverbend' });
    assert.ok(r.items[0].account, 'buyer still sees offers in the result cards');
    assert.match(seen.system, /ONLY the catalog excerpts/);
    assert.ok(!/price|in stock|backordered|\$\d/i.test(seen.user.replace(/never state or estimate prices/i, '')));
  });
  test('citations not in the retrieved set are flagged as unsupported', async () => {
    const rag = createRag(masters, svc, { generator: { label: 'stub', generate: async (p) => `Try [MP-999998] or [${extractCitations(p.user)[0]}].` } });
    const r = await rag.ask({ q: 'refrigerated vaccines' });
    assert.deepEqual(r.unsupportedCitations, ['MP-999998']);
  });
  test('clinical questions are refused before retrieval or generation', async () => {
    let called = false;
    const rag = createRag(masters, svc, { generator: { label: 'stub', generate: async () => { called = true; return ''; } } });
    const r = await rag.ask({ q: 'what is a safe dose for children' });
    assert.equal(r.blocked, true);
    assert.equal(called, false);
  });
  test('identifier questions short-circuit to exact lookup', async () => {
    const r = await createRag(masters, svc).ask({ q: 'MP-100001' });
    assert.equal(r.kind, 'identifier');
  });
  test('helpers: citation extraction and RRF fusion', () => {
    assert.deepEqual(extractCitations('a [MP-100001] b [MP-100001] [NW-100002]'), ['MP-100001', 'NW-100002']);
    const f = fuse([{ name: 'v', items: [{ sku: 'A' }, { sku: 'B' }] }, { name: 'k', items: [{ sku: 'B' }] }], 2);
    assert.equal(f[0].item.sku, 'B');
  });
  test('/api/ask works over HTTP and status reports simulated generation', async () => {
    const { server } = await createApp({ ...ENV, PROFILE: 'masters-pharma' });
    await new Promise((r) => server.listen(0, r));
    const base = `http://127.0.0.1:${server.address().port}`;
    try {
      const status = await (await fetch(`${base}/api/status`)).json();
      assert.match(status.ragLabel, /SIMULATED/);
      const r = await (await fetch(`${base}/api/ask?q=${encodeURIComponent('prefilled syringe vaccines')}`)).json();
      assert.ok(r.answer && r.citations.length);
    } finally { server.close(); }
  });
});
