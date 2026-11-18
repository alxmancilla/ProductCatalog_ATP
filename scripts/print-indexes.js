// Write the profile-generated Atlas definitions to atlas/<profile>/ for review or manual creation in the Atlas UI.
import { mkdirSync, writeFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadEnvFile } from '../src/env.js';
import { loadProfile } from '../src/profile.js';
import { createEmbedder } from '../src/embed.js';
import { searchIndexDefinition, vectorIndexDefinition, synonymDocs, productIndexes } from '../src/pipelines.js';
import { buildJsonSchema, buildOffersJsonSchema, buildAccountListsJsonSchema } from '../src/schema.js';

loadEnvFile();
const profile = loadProfile();
const dims = createEmbedder(profile).dims;
const out = join(dirname(fileURLToPath(import.meta.url)), '..', 'atlas', profile.id);
mkdirSync(out, { recursive: true });
const files = {
  'search-index.catalog_search.json': searchIndexDefinition(profile),
  // Both sizes: 1024d for Voyage AI (default output_dimension), 512d for SIMULATED local embeddings.
  ...Object.fromEntries([...new Set([dims, 1024, 512])].map((d) => [`vector-index.catalog_vector.${d}d.json`, vectorIndexDefinition(profile, d)])),
  'products.validator.json': buildJsonSchema(profile),
  'synonyms.documents.json': synonymDocs(profile),
  'offers.validator.json': buildOffersJsonSchema(profile),
  'account_lists.validator.json': buildAccountListsJsonSchema(profile),
  'account_lists.indexes.json': [{ key: { accountId: 1, type: 1 }, name: 'account_type', unique: true }],
  'btree-indexes.json': { products: productIndexes(profile), offers: [{ key: { accountId: 1, sku: 1 }, name: 'account_sku', unique: true }] },
};
for (const [name, body] of Object.entries(files)) writeFileSync(join(out, name), JSON.stringify(body, null, 2) + '\n');
console.log(`Wrote ${Object.keys(files).length} files to ${out}`);
