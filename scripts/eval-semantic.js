// Evaluate discovery quality against the profile's labeled example queries.
// Scores three paths: pure vector ($vectorSearch), hybrid (vector + keyword), and the shopper-facing
// Smart search box (hybrid + recognised attributes). Works in mock mode or DATA_MODE=atlas.
import { loadEnvFile } from '../src/env.js';
import { loadProfile } from '../src/profile.js';
import { createCatalogService } from '../src/catalog.js';
import { createRag } from '../src/rag.js';
import { createExperience } from '../src/experience.js';
import { matchesExpectation } from '../src/evaluate.js';

loadEnvFile();
const profile = loadProfile();
const svc = await createCatalogService(profile);
const ux = createExperience(profile, svc, createRag(profile, svc));
console.log(`Profile: ${profile.retailer.name} | ${svc.status.vectorLabel} | data: ${svc.status.mode}\n`);

const paths = {
  vector: async (q) => (await svc.semantic({ q, limit: 5 })).items,
  hybrid: async (q) => (await svc.hybrid({ q, limit: 5 })).items,
  smart: async (q) => (await ux.find({ q })).items.slice(0, 5),
};
const totals = Object.fromEntries(Object.keys(paths).map((k) => [k, { hit: 0, p5: 0 }]));
for (const ex of profile.discoveryExamples.semantic) {
  const cells = [];
  for (const [name, run] of Object.entries(paths)) {
    const items = await run(ex.query);
    const rel = items.map((i) => matchesExpectation(i, ex.expect));
    const p5 = rel.filter(Boolean).length / 5;
    totals[name].hit += rel[0] ? 1 : 0; totals[name].p5 += p5;
    cells.push(`${name} ${rel[0] ? '✔' : '✘'} ${p5.toFixed(1)}`);
  }
  console.log(`${cells.join(' | ')}  "${ex.query}"`);
}
const n = profile.discoveryExamples.semantic.length;
console.log('\n' + Object.entries(totals).map(([k, t]) => `${k}: hit@1 ${t.hit}/${n}, P@5 ${(t.p5 / n).toFixed(2)}`).join('  ·  '));
await svc.engine.close?.();
