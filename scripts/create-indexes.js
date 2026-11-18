// Blue/green deployment of the Atlas Search + Vector Search indexes.
//
//   npm run indexes                     # create/verify versioned indexes, cut over when READY, keep N-1
//   npm run indexes -- --prune          # also drop every non-active version (after the app has switched)
//   npm run indexes -- --rollback       # point the app back to the previous versions (no rebuild)
//   npm run indexes -- --status         # show versions, status and the active pointer
//
// Index names are content-addressed: `<base>_<sha1(definition)[0:8]>`. An unchanged definition is a
// no-op; a changed one is built ALONGSIDE the live index. Only when the new index is READY and
// queryable is the pointer document `catalog_meta.activeIndexes` switched. Running app instances
// re-read the pointer every INDEX_POINTER_REFRESH_MS (default 30 s), so queries never hit a
// half-built index and the old version stays available for instant rollback.
import { loadEnvFile } from '../src/env.js';
import { loadProfile } from '../src/profile.js';
import { createEmbedder } from '../src/embed.js';
import { searchIndexDefinition, vectorIndexDefinition, versionedIndexName, SEARCH_INDEX_BASE, VECTOR_INDEX_BASE } from '../src/pipelines.js';

loadEnvFile();
const WRITER_URI = process.env.MONGODB_URI_WRITER || process.env.MONGODB_URI;
const flag = (f) => process.argv.includes(`--${f}`);
const profile = loadProfile();
if (!WRITER_URI) { console.error('MONGODB_URI_WRITER (or MONGODB_URI) is not set.'); process.exit(1); }
const embedder = createEmbedder(profile);
const { MongoClient } = await import('mongodb');
const client = new MongoClient(WRITER_URI, { appName: 'catalog-discovery-indexes' });
await client.connect();
const db = client.db(process.env.MONGODB_DB || `catalog_demo_${profile.id.replace(/-/g, '_')}`);
const coll = db.collection('products');
const meta = db.collection('catalog_meta');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const defs = {
  search: { base: SEARCH_INDEX_BASE, type: 'search', definition: searchIndexDefinition(profile) },
  vector: { base: VECTOR_INDEX_BASE, type: 'vectorSearch', definition: vectorIndexDefinition(profile, embedder.dims) },
};
for (const d of Object.values(defs)) d.name = versionedIndexName(d.base, d.definition);

const list = async () => coll.listSearchIndexes().toArray();
const versionsOf = (all, base) => all.filter((i) => i.name === base || i.name.startsWith(`${base}_`));

async function printStatus() {
  const all = await list();
  const active = await meta.findOne({ _id: 'activeIndexes' });
  console.log(`Active pointer: search=${active?.search ?? '(none — app uses base names)'} vector=${active?.vector ?? '(none)'}${active?.previous ? ` · previous: ${active.previous.search}, ${active.previous.vector}` : ''}`);
  for (const i of all) console.log(`  ${i.name.padEnd(28)} ${i.type.padEnd(12)} ${i.status.padEnd(9)} queryable=${i.queryable}${[active?.search, active?.vector].includes(i.name) ? '  ← active' : ''}`);
}

try {
  if (flag('status')) { await printStatus(); process.exit(0); }

  if (flag('rollback')) {
    const active = await meta.findOne({ _id: 'activeIndexes' });
    if (!active?.previous) throw new Error('No previous index versions recorded; nothing to roll back to.');
    const all = await list();
    for (const n of [active.previous.search, active.previous.vector]) {
      if (!all.find((i) => i.name === n && i.queryable)) throw new Error(`Previous index ${n} is not present/queryable (was it pruned?).`);
    }
    await meta.replaceOne({ _id: 'activeIndexes' }, { _id: 'activeIndexes', search: active.previous.search, vector: active.previous.vector, activatedAt: new Date(), previous: { search: active.search, vector: active.vector }, reason: 'rollback' }, { upsert: true });
    console.log(`Rolled back to ${active.previous.search} / ${active.previous.vector}. App instances switch within the pointer refresh interval.`);
    await printStatus();
    process.exit(0);
  }

  // 1) Build any missing versions next to the live ones.
  let all = await list();
  for (const d of Object.values(defs)) {
    if (all.find((i) => i.name === d.name)) console.log(`✔ ${d.type} ${d.name} already exists (definition unchanged)`);
    else { await coll.createSearchIndex({ name: d.name, type: d.type, definition: d.definition }); console.log(`+ creating ${d.type} ${d.name} (live index keeps serving meanwhile)`); }
  }

  // 2) Wait until both new versions are READY and queryable.
  process.stdout.write('Waiting for new versions to be READY');
  for (let i = 0; ; i++) {
    all = await list();
    const ready = Object.values(defs).every((d) => { const x = all.find((y) => y.name === d.name); return x?.queryable && x.status === 'READY'; });
    if (ready) break;
    const failed = Object.values(defs).find((d) => all.find((y) => y.name === d.name)?.status === 'FAILED');
    if (failed) throw new Error(`Index ${failed.name} FAILED to build — pointer NOT switched; live indexes unchanged.`);
    if (i > 180) throw new Error('Timed out waiting for indexes — pointer NOT switched.');
    process.stdout.write('.');
    await sleep(5000);
  }
  console.log(' ready.');

  // 3) Atomically switch the pointer (single-document write).
  const current = await meta.findOne({ _id: 'activeIndexes' });
  const target = { search: defs.search.name, vector: defs.vector.name };
  if (current?.search === target.search && current?.vector === target.vector) {
    console.log('Pointer already targets these versions — no cutover needed.');
  } else {
    const previous = current ? { search: current.search, vector: current.vector } : (all.find((i) => i.name === SEARCH_INDEX_BASE) ? { search: SEARCH_INDEX_BASE, vector: VECTOR_INDEX_BASE } : null);
    await meta.replaceOne({ _id: 'activeIndexes' }, { _id: 'activeIndexes', ...target, activatedAt: new Date(), previous, embeddingModel: embedder.id, dims: embedder.dims }, { upsert: true });
    console.log(`Cutover: pointer → ${target.search} / ${target.vector}${previous ? ` (previous kept for rollback: ${previous.search} / ${previous.vector})` : ''}`);
  }

  // 4) Retention: keep active + previous (N-1) unless --prune; never drop the active versions.
  const active = await meta.findOne({ _id: 'activeIndexes' });
  const keep = new Set([active.search, active.vector, ...(flag('prune') ? [] : [active.previous?.search, active.previous?.vector])]);
  for (const base of [SEARCH_INDEX_BASE, VECTOR_INDEX_BASE]) {
    for (const i of versionsOf(all, base)) {
      if (!keep.has(i.name)) { await coll.dropSearchIndex(i.name); console.log(`- dropped old version ${i.name}`); }
    }
  }
  await printStatus();
} finally { await client.close(); }
