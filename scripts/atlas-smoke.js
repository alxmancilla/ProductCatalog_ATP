// First-run Atlas verification. Read-only against the seeded demo database.
// Usage: DATA_MODE=atlas node scripts/atlas-smoke.js
import { loadEnvFile } from '../src/env.js';
import { loadProfile } from '../src/profile.js';
import { createCatalogService } from '../src/catalog.js';
import { createRag } from '../src/rag.js';
import { identifierQuery } from '../src/pipelines.js';
import { createExperience } from '../src/experience.js';

loadEnvFile();
process.env.DATA_MODE = 'atlas';
const profile = loadProfile();
const svc = await createCatalogService(profile);
const results = [];
async function check(name, fn) {
  const t = Date.now();
  try { const detail = await fn(); results.push({ ok: true, name, ms: Date.now() - t, detail }); }
  catch (e) { results.push({ ok: false, name, ms: Date.now() - t, detail: e.message }); }
}
const assert = (c, m) => { if (!c) throw new Error(m); };
const db = svc.engine.client.db(process.env.MONGODB_DB || `catalog_demo_${profile.id.replace(/-/g, '_')}`);

await check('DB-enforced access: public client cannot read offers', async () => {
  assert(svc.engine.leastPrivilege, `single-user mode: ${svc.status.accessModel}`);
  let denied = false;
  try { await svc.engine.client.db(db.databaseName).collection('offers').findOne({}); } catch (e) { denied = e.codeName === 'Unauthorized'; }
  assert(denied, 'public user could read offers');
  const viaAccount = await svc.engine.accountClient.db(db.databaseName).collection('offers').findOne({}, { projection: { _id: 1 } });
  assert(viaAccount, 'account user cannot read offers');
  return 'public user → Unauthorized on offers; account user → allowed';
});
await check('blue/green: app queries the active versioned indexes', async () => {
  const a = svc.engine.activeIndexes;
  assert(a.source === 'catalog_meta.activeIndexes', a.source);
  const r = await svc.search({ q: 'syringe' });
  assert(JSON.stringify(r.debug.pipeline).includes(a.search), 'pipeline not using active search index');
  return `search=${a.search}, vector=${a.vector}`;
});
await check('server version / $rankFusion', async () => `MongoDB ${svc.engine.serverVersion}; server fusion=${svc.engine.serverFusion}`);
await check('embeddings stored as binData float32', async () => {
  const d = await db.collection('products').findOne({}, { projection: { embedding: 1, embeddingMeta: 1 } });
  assert(d.embedding?._bsontype === 'Binary' && d.embedding.sub_type === 9, `got ${d.embedding?._bsontype}`);
  return `${d.embeddingMeta.model}, ${d.embedding.toFloat32Array().length} dims, ${d.embedding.buffer.length} bytes`;
});
await check('browse (no query): $search sort + facet collector', async () => {
  const r = await svc.search({ q: '', category: 'generic-drugs' });
  assert(r.items.length && r.facets.some((f) => f.buckets.length), 'no items or facets');
  const names = r.items.map((i) => i.name);
  assert(names.every((n, i) => !i || names[i - 1].localeCompare(n, 'en', { sensitivity: 'base' }) <= 0 || names[i - 1] <= n), 'not sorted by name');
  return `${r.total}${r.totalIsLowerBound ? '+' : ''} items, ${r.facets.length} facets, roundTrips=${r.debug.roundTrips}`;
});
await check('keyword "unit dose" (synonyms, ranking)', async () => {
  const r = await svc.search({ q: 'unit dose' });
  const top = r.items.slice(0, 10);
  const hits = top.filter((i) => i.handlingFlags.includes('Unit dose')).length;
  assert(hits >= 8, `only ${hits}/10 unit-dose in top 10: ${top.map((i) => i.name).join(' | ')}`);
  return `${r.total} results; ${hits}/10 top results flagged Unit dose`;
});
await check('keyword "ud" synonym', async () => {
  const r = await svc.search({ q: 'ud' });
  const hits = r.items.slice(0, 5).filter((i) => i.handlingFlags.includes('Unit dose')).length;
  assert(hits >= 4, `${hits}/5`);
  return `${hits}/5 top results flagged Unit dose`;
});
await check('keyword "atorvastatin" + facet filter', async () => {
  const r = await svc.search({ q: 'atorvastatin', category: 'generic-drugs', filters: { 'attributes.packageType': ['Bottle'] } });
  assert(r.items.length && r.items.every((i) => /atorvastatin/i.test(i.activeIngredient) && i.attributes.packageType === 'Bottle'), 'filter/ranking mismatch');
  return `${r.total} results, all atorvastatin bottles`;
});
await check('typo tolerance (fuzzy) "atorvastatn"', async () => {
  const r = await svc.search({ q: 'atorvastatn' });
  assert(/atorvastatin/i.test(r.items[0]?.activeIngredient || ''), `top: ${r.items[0]?.name}`);
  return `top: ${r.items[0].name}`;
});
await check('autocomplete "ator"', async () => {
  const r = await svc.autocomplete('ator');
  assert(r.items.length && r.items.every((i) => /atorvastatin/i.test(i.name)), JSON.stringify(r.items.slice(0, 2)));
  return `${r.items.length} suggestions`;
});
await check('exact SKU + unknown SKU', async () => {
  const a = await svc.search({ q: 'mp-100001' });
  const b = await svc.search({ q: 'MP-999999' });
  assert(a.kind === 'identifier' && a.items.length === 1 && b.items.length === 0, 'identifier mismatch');
  return 'MP-100001 → 1, MP-999999 → 0';
});
await check('SAP material # without leading zeros', async () => {
  const r = await svc.search({ q: '4100001' });
  assert(r.items[0]?.sku === 'MP-100001', `got ${r.items[0]?.sku}`);
  return '4100001 → MP-100001';
});
await check('identifier lookup uses indexes (explain)', async () => {
  const plan = await db.collection('products').find(identifierQuery(profile, 'MP-100001')).explain('executionStats');
  const s = JSON.stringify(plan.queryPlanner.winningPlan);
  assert(!s.includes('COLLSCAN'), 'COLLSCAN in winning plan');
  return `docsExamined=${plan.executionStats.totalDocsExamined}, keysExamined=${plan.executionStats.totalKeysExamined}`;
});
await check('access boundary: public vs buyer', async () => {
  const pub = await svc.search({ q: 'syringe' });
  const buyer = await svc.search({ q: 'syringe', personaId: 'riverbend' });
  assert(!JSON.stringify(pub.items).includes('"price":') && buyer.items[0].account?.price > 0, 'boundary failed');
  return `buyer price ${buyer.items[0].account.price} ${buyer.items[0].account.currency}; public has none`;
});
let semScores = [];
const uxEval = createExperience(profile, svc, createRag(profile, svc));
for (const ex of profile.discoveryExamples.semantic) {
  await check(`discovery: "${ex.query.slice(0, 48)}…"`, async () => {
    const { matchesExpectation } = await import('../src/evaluate.js');
    const v = (await svc.semantic({ q: ex.query, limit: 5 })).items.map((i) => matchesExpectation(i, ex.expect));
    const smartRes = (await uxEval.find({ q: ex.query })).items.slice(0, 5);
    const s = smartRes.map((i) => matchesExpectation(i, ex.expect));
    semScores.push({ hit: v[0], p5: v.filter(Boolean).length / 5, smartHit: s[0], smartP5: s.filter(Boolean).length / 5 });
    assert(s[0], `smart top: ${smartRes[0]?.title}`);
    return `smart ✔ P@5=${(s.filter(Boolean).length / 5).toFixed(1)} · pure vector ${v[0] ? '✔' : '✘'} P@5=${(v.filter(Boolean).length / 5).toFixed(1)} · top: ${smartRes[0].title}`;
  });
}
const hyb = [];
for (const ex of profile.discoveryExamples.semantic) {
  const { matchesExpectation } = await import('../src/evaluate.js');
  const rel = (await svc.hybrid({ q: ex.query, limit: 5 })).items.map((i) => matchesExpectation(i, ex.expect));
  hyb.push({ hit: rel[0], p5: rel.filter(Boolean).length / 5 });
}
await check('vector ENN plan on small category', async () => {
  const r = await svc.semantic({ q: 'refrigerated presentation', category: 'vaccines' });
  assert(r.debug.plan.exact && r.debug.pipeline[0].$vectorSearch.exact === true && r.items.every((i) => i.category === 'vaccines'), 'ENN not used');
  return `exact=true, ${r.items.length} results`;
});
await check('RAG hybrid via $rankFusion', async () => {
  const r = await createRag(profile, svc).ask({ q: 'Do you carry atorvastatin in bulk bottles, and in what counts?' });
  assert(r.items.length && r.items.slice(0, 3).some((i) => /atorvastatin/i.test(i.activeIngredient)), r.items.map((i) => i.name).join(' | '));
  const via = r.items.map((i) => i.retrievedVia?.join('+') || '(none)');
  return `${r.debug.retrieval.executedBy}; via: ${via.slice(0, 3).join(', ')}`;
});
const ux = createExperience(profile, svc, createRag(profile, svc));
await check('UX: keyword results grouped into families (one round trip)', async () => {
  const r = await ux.find({ q: 'atorvastatin' });
  assert(r.strategy.id === 'keyword' && r.familyTotal < r.total && new Set(r.items.map((i) => i.productId)).size === r.items.length, 'not grouped');
  return `${r.familyTotal} products / ${r.total} SKUs; top "${r.items[0].title}" (${r.items[0].variantCount} options)`;
});
await check('UX: single box routing (SKU / descriptive / question)', async () => {
  const a = await ux.find({ q: '4100001' });
  const b = await ux.find({ q: 'single doses sealed separately for medication carts' });
  const c = await ux.find({ q: 'Do you carry atorvastatin in bulk bottles?' });
  assert(a.strategy.id === 'identifier' && b.strategy.id === 'hybrid' && c.strategy.id === 'answer' && c.citations.length, `${a.strategy.id}/${b.strategy.id}/${c.strategy.id}`);
  return `identifier ${a.ms} ms · hybrid ${b.ms} ms · answer ${c.ms} ms`;
});
await check('UX: query → filter suggestions', async () => {
  const r = await ux.find({ q: 'large bulk bottles for high-volume counting' });
  const s = r.suggestions.map((x) => `${x.facetLabel}=${x.value}`);
  assert(s.includes('Package type=Bottle'), s.join(', '));
  return s.join(', ');
});
await check('UX: family page + in-stock alternatives (buyer)', async () => {
  const f = await ux.family('MPP-01081', { personaId: 'riverbend' });
  assert(f.variants.length > 1 && f.variants.every((v) => v.account) && f.axes.length, 'family incomplete');
  return `${f.variants.length} options; axes ${f.axes.map((a) => a.label).join(', ')}; ${f.inStockAlternatives.length} in stock`;
});
await check('UX: reorder list gated to accounts', async () => {
  const b = await ux.reorder({ personaId: 'summit' });
  const p = await ux.reorder({ personaId: 'public' });
  assert(b.items.length && b.items.every((i) => i.account?.price) && !p.available, 'gating failed');
  return `${b.items.length} items for ACCT-1002; public blocked`;
});
await check('clinical query refused', async () => {
  const r = await svc.semantic({ q: 'what treats a headache' });
  assert(r.blocked, 'not blocked');
  return 'blocked';
});

for (const r of results) console.log(`${r.ok ? '✔' : '✘'} ${r.name} (${r.ms} ms)\n    ${typeof r.detail === 'string' ? r.detail : JSON.stringify(r.detail)}`);
const n = semScores.length;
if (hyb.length) console.log(`\nHybrid ($rankFusion, weights ${JSON.stringify(profile.rag?.hybridWeights)}): hit@1 ${hyb.filter((s) => s.hit).length}/${hyb.length}, mean P@5 ${(hyb.reduce((a, s) => a + s.p5, 0) / hyb.length).toFixed(2)}`);
if (n) console.log(`Smart search (hybrid + recognised attributes): hit@1 ${semScores.filter((s) => s.smartHit).length}/${n}, mean P@5 ${(semScores.reduce((a, s) => a + s.smartP5, 0) / n).toFixed(2)}`);
if (n) console.log(`Pure vector (Voyage on Atlas): hit@1 ${semScores.filter((s) => s.hit).length}/${n}, mean P@5 ${(semScores.reduce((a, s) => a + s.p5, 0) / n).toFixed(2)}`);
console.log(`\n${results.filter((r) => r.ok).length}/${results.length} checks passed`);
await svc.engine.close();
process.exit(results.every((r) => r.ok) ? 0 : 1);
