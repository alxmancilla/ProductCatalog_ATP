// Seed MongoDB Atlas with synthetic catalog data generated from the selected retailer profile.
// Usage: node scripts/seed.js [--count 15000] [--profile masters-pharma]
import { loadEnvFile } from '../src/env.js';
import { loadProfile } from '../src/profile.js';
import { generateCatalog } from '../src/generate.js';
import { createEmbedder } from '../src/embed.js';
import { embedProducts } from '../src/catalog.js';
import { buildJsonSchema, buildOffersJsonSchema, buildAccountListsJsonSchema } from '../src/schema.js';
import { synonymDocs, productIndexes } from '../src/pipelines.js';
import { toStoredVectors, storageFormat } from '../src/vectors.js';

loadEnvFile();
// Writes use the dedicated writer user (readWrite + dbAdmin on the demo DB only).
const WRITER_URI = process.env.MONGODB_URI_WRITER || process.env.MONGODB_URI;
const arg = (n, d) => { const i = process.argv.indexOf(`--${n}`); return i > -1 ? process.argv[i + 1] : d; };
const profile = loadProfile(arg('profile', process.env.PROFILE));
const count = Number(arg('count', process.env.SEED_COUNT || profile.catalog.defaultSeedCount));
const dryRun = process.argv.includes('--dry-run');

const t0 = Date.now();
const { products, offers, accountLists, stats } = generateCatalog(profile, { count });
console.log(`Generated ${stats.generated} products (${JSON.stringify(stats.perCategory)}) and ${offers.length} account offers.`);
const embedder = createEmbedder(profile);
console.log(`Embedding with: ${embedder.label}`);
await embedProducts(profile, embedder, products);
console.log(`Embedded in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
if (dryRun) { console.log('Dry run: nothing written.'); process.exit(0); }

if (!WRITER_URI) { console.error('MONGODB_URI is not set. Copy .env.example to .env (mock mode does not need seeding).'); process.exit(1); }
const { MongoClient, Binary } = await import('mongodb');
const client = new MongoClient(WRITER_URI, { appName: 'catalog-discovery-seed' });
await client.connect();
toStoredVectors(products, Binary);
console.log(`Embedding storage: ${storageFormat()}`);
const db = client.db(process.env.MONGODB_DB || `catalog_demo_${profile.id.replace(/-/g, '_')}`);
try {
  const existing = new Set((await db.listCollections({}, { nameOnly: true }).toArray()).map((c) => c.name));
  const ensureValidated = async (name, validator) => {
    if (existing.has(name)) await db.command({ collMod: name, validator, validationLevel: 'strict', validationAction: 'error' });
    else await db.createCollection(name, { validator, validationLevel: 'strict', validationAction: 'error' });
  };
  await ensureValidated('products', buildJsonSchema(profile));
  await ensureValidated(profile.accountData?.collection || 'offers', buildOffersJsonSchema(profile));
  await ensureValidated('account_lists', buildAccountListsJsonSchema(profile));

  const offersName = profile.accountData?.collection || 'offers';
  await db.collection('products').deleteMany({ retailerId: profile.id });
  await db.collection(offersName).deleteMany({});
  await db.collection('synonyms').deleteMany({});

  for (let i = 0; i < products.length; i += 1000) await db.collection('products').insertMany(products.slice(i, i + 1000), { ordered: false });
  for (let i = 0; i < offers.length; i += 5000) await db.collection(offersName).insertMany(offers.slice(i, i + 5000), { ordered: false });
  await db.collection('account_lists').deleteMany({});
  if (accountLists.length) await db.collection('account_lists').insertMany(accountLists);
  await db.collection('account_lists').createIndex({ accountId: 1, type: 1 }, { unique: true, name: 'account_type' });
  const syn = synonymDocs(profile);
  if (syn.length) await db.collection('synonyms').insertMany(syn);

  // _id is the SKU, so no separate sku index (it would duplicate the built-in _id index).
  const current = (await db.collection('products').indexes()).map((i) => i.name);
  for (const old of ['sku_unique', 'productId']) if (current.includes(old)) await db.collection('products').dropIndex(old);
  await db.collection('products').createIndexes(productIndexes(profile));
  await db.collection(offersName).createIndex({ accountId: 1, sku: 1 }, { unique: true, name: 'account_sku' });

  // Show the validator protecting core fields.
  try {
    await db.collection('products').insertOne({ _id: 'BAD-1', sku: 'not-a-sku', category: profile.categories[0].id, name: 'Invalid demo record' });
    console.warn('WARNING: invalid document was accepted — check validator.');
  } catch (e) { console.log(`Validator check OK — invalid product rejected (${e.code === 121 ? 'DocumentValidationFailure' : e.message}).`); }

  console.log(`Seeded db "${db.databaseName}" in ${((Date.now() - t0) / 1000).toFixed(1)}s. Next: npm run indexes`);
} finally { await client.close(); }
