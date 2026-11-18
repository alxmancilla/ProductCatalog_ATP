// Apply a source-of-record delta (e.g. SAP S/4HANA material master extract) to the catalog.
// Usage: node scripts/sap-sync.js [--file profiles/masters-pharma/sap-delta.sample.json] [--dry-run]
// Mock mode (no MONGODB_URI / DATA_MODE!=atlas) always runs as a dry run against the generated catalog.
import { readFileSync } from 'node:fs';
import { loadEnvFile } from '../src/env.js';
import { loadProfile } from '../src/profile.js';
import { generateCatalog } from '../src/generate.js';
import { createEmbedder } from '../src/embed.js';
import { embedProducts } from '../src/catalog.js';
import { planSourceSync } from '../src/sync/sourceSync.js';
import { toStoredVectors } from '../src/vectors.js';

loadEnvFile();
// Writes use the dedicated writer user (readWrite + dbAdmin on the demo DB only).
const WRITER_URI = process.env.MONGODB_URI_WRITER || process.env.MONGODB_URI;
const arg = (n, d) => { const i = process.argv.indexOf(`--${n}`); return i > -1 ? process.argv[i + 1] : d; };
const profile = loadProfile(arg('profile', process.env.PROFILE));
if (!profile.sourceOfRecord) { console.error(`Profile ${profile.id} defines no sourceOfRecord.`); process.exit(1); }
const file = arg('file', `${profile._dir}/sap-delta.sample.json`);
const { records } = JSON.parse(readFileSync(file, 'utf8'));
const atlas = (process.env.DATA_MODE || 'mock') === 'atlas';
const dryRun = process.argv.includes('--dry-run') || !atlas;
const field = profile.sourceOfRecord.externalId.field;
const embedder = createEmbedder(profile);

let client, coll, getExisting, Binary;
if (atlas) {
  const driver = await import('mongodb');
  const { MongoClient } = driver;
  Binary = driver.Binary;
  client = new MongoClient(WRITER_URI, { appName: 'catalog-source-sync' });
  await client.connect();
  coll = client.db(process.env.MONGODB_DB || `catalog_demo_${profile.id.replace(/-/g, '_')}`).collection('products');
  getExisting = (id) => coll.findOne({ [field]: id });
} else {
  const { products } = generateCatalog(profile);
  await embedProducts(profile, embedder, products);
  const byId = new Map(products.map((p) => [p[field], p]));
  getExisting = async (id) => byId.get(id) || null;
}

console.log(`${profile.sourceOfRecord.label} → Atlas products | ${records.length} delta records from ${file}`);
const plan = await planSourceSync(profile, records, getExisting);
for (const u of plan.upserts) console.log(`  ${u.op.toUpperCase().padEnd(10)} ${u.doc.sku}  ${u.doc[field]}  re-embed=${u.reembed}  "${u.doc.name}"`);
for (const d of plan.deactivations) console.log(`  DISCONTINUE ${d._id}  ${d[field]}  (SAP deletion flag)`);
for (const r of plan.rejected) console.log(`  REJECTED   ${r.sku || r.record.MATNR}: ${r.problems.join('; ')}`);
for (const s of plan.unchanged) console.log(`  UNCHANGED  ${s}`);

if (dryRun) {
  console.log(`\nDry run${atlas ? '' : ' (mock mode)'} — no writes. Set DATA_MODE=atlas and omit --dry-run to apply.`);
} else {
  const toEmbed = plan.upserts.filter((u) => u.reembed).map((u) => u.doc);
  await embedProducts(profile, embedder, toEmbed);
  toStoredVectors(toEmbed, Binary);
  const ops = [
    ...plan.upserts.map((u) => ({ replaceOne: { filter: { _id: u.doc._id }, replacement: u.doc, upsert: true } })),
    ...plan.deactivations.map((d) => ({ updateOne: { filter: { _id: d._id }, update: { $set: d.set } } })),
  ];
  if (ops.length) {
    const r = await coll.bulkWrite(ops, { ordered: false });
    console.log(`\nApplied: ${r.upsertedCount} inserted, ${r.modifiedCount} modified, ${toEmbed.length} re-embedded. Atlas Search & Vector indexes update automatically from the collection.`);
  }
}
await client?.close();
