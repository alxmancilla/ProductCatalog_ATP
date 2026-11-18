import { generateCatalog } from './generate.js';
import { createEmbedder } from './embed.js';
import { embeddingText, tokenize, conceptsIn, sha1, keywordify } from './text.js';
import { createMockEngine } from './engines/mock.js';
import { resolvePersona, shapeProduct, accessSummary, canSeeAccountFields } from './access.js';
import { categoryById } from './profile.js';
import { searchIndexDefinition, vectorIndexDefinition } from './pipelines.js';
import { buildJsonSchema } from './schema.js';
import { fuse, collapseItems, COLLAPSE } from './fusion.js';
import { storageFormat, approxVectorBytes } from './vectors.js';

const STOP = new Set(['a', 'an', 'the', 'and', 'or', 'for', 'of', 'in', 'into', 'to', 'with', 'that', 'must', 'by', 'on', 'my', 'is', 'are', 'be', 'from', 'as', 'at', 'it', 'during', 'something', 'product', 'item', 'supplied', 'stay']);

export async function embedProducts(profile, embedder, products) {
  const texts = products.map((d) => embeddingText(profile, d));
  const vectors = await embedder.embedDocuments(texts);
  const embeddedAt = new Date();
  products.forEach((d, i) => {
    d.embedding = vectors[i];
    d.embeddingMeta = { model: embedder.id, dims: embedder.dims, sourceHash: sha1(texts[i]), embeddedAt, simulated: embedder.simulated };
  });
  return products;
}

export async function createCatalogService(profile, env = process.env) {
  const mode = (env.DATA_MODE || 'mock').toLowerCase();
  const embedder = createEmbedder(profile, env);
  let engine;
  if (mode === 'atlas') {
    const { createAtlasEngine } = await import('./engines/atlas.js');
    engine = await createAtlasEngine(profile, env);
  } else {
    const data = generateCatalog(profile, { count: Number(env.SEED_COUNT || profile.catalog.defaultSeedCount) });
    await embedProducts(profile, embedder, data.products);
    engine = createMockEngine(profile, data);
  }
  const skuRe = new RegExp(profile.catalog.skuPattern, 'i');
  const idRe = new RegExp(`^${profile.catalog.productIdPrefix}-\\d+$`, 'i');
  const ext = profile.sourceOfRecord?.externalId;
  const extRe = ext ? new RegExp(ext.pattern) : null;
  const isIdentifier = (q) => skuRe.test(q.trim()) || idRe.test(q.trim()) || !!extRe?.test(q.trim());
  /** Canonical form: upper-case SKU/product IDs; SAP-style numeric IDs are zero-padded (users often omit leading zeros). */
  const normalizeId = (q) => { const t = q.trim().toUpperCase(); return extRe?.test(t) ? t.padStart(ext.padTo, '0') : t; };

  const status = {
    mode,
    retailer: profile.retailer.name,
    profileId: profile.id,
    searchLabel: mode === 'atlas' ? 'Atlas Search' : 'Local mock (simulated Atlas Search)',
    vectorLabel: mode === 'atlas'
      ? (embedder.simulated ? 'Atlas Vector Search over SIMULATED local embeddings' : `Atlas Vector Search · ${embedder.label}`)
      : `SIMULATED vector search (local cosine scan) · ${embedder.label}`,
    embedder: { id: embedder.id, dims: embedder.dims, simulated: embedder.simulated, label: embedder.label },
    accessModel: mode === 'atlas'
      ? (engine.leastPrivilege ? 'least-privilege DB users (public: products only · account: + offers/account lists)' : 'single DB user (MONGODB_URI) — set MONGODB_URI_PUBLIC/_ACCOUNT for DB-enforced boundary')
      : 'mock mode (in-process)',
  };
  if (mode === 'atlas') Object.defineProperty(status, 'activeIndexes', { enumerable: true, get: () => engine.activeIndexes });

  // Cached category counts drive vector-search planning (refreshed every 5 minutes).
  let countsCache = null;
  async function categoryCountsCached() {
    if (!countsCache || Date.now() - countsCache.at > 300000) {
      const r = await engine.categoryCounts();
      countsCache = { at: Date.now(), byCat: Object.fromEntries(r.items.map((x) => [x.category, x.count])) };
      countsCache.total = Object.values(countsCache.byCat).reduce((a, b) => a + b, 0);
    }
    return countsCache;
  }

  /**
   * ANN vs ENN: when the pre-filter keeps < exactThreshold (default 5%) of the catalog, ANN recall
   * suffers, so use exact (ENN) search. Attribute filters can only narrow further; if the category
   * alone isn't selective enough, keep ANN but over-request candidates (40× instead of 20×).
   */
  async function vectorPlan({ category, filters = {} }) {
    const threshold = profile.search?.exactVectorThreshold ?? 0.05;
    const hasAttrFilters = Object.values(filters).some((v) => v?.length);
    if (!category && !hasAttrFilters) return { exact: false, candidateFactor: 20, reason: 'no pre-filter → ANN, numCandidates = 20 × limit' };
    const c = await categoryCountsCached();
    const estimate = category ? (c.byCat[category] || 0) : c.total;
    const selectivity = c.total ? estimate / c.total : 1;
    if (selectivity < threshold) {
      return { exact: true, estimate, selectivity: Number(selectivity.toFixed(4)), reason: `pre-filter keeps ≤ ${estimate} of ${c.total} products (< ${threshold * 100}%) → exact (ENN) search` };
    }
    return hasAttrFilters
      ? { exact: false, candidateFactor: 40, estimate, selectivity: Number(selectivity.toFixed(4)), reason: 'attribute filters narrow the set further → ANN with numCandidates = 40 × limit' }
      : { exact: false, candidateFactor: 20, estimate, selectivity: Number(selectivity.toFixed(4)), reason: 'category pre-filter is broad → ANN, numCandidates = 20 × limit' };
  }

  /** Shape items for a persona. Pass `prefetchedOffers` when offers were already joined (e.g. $lookup). */
  async function shapeAll(items, persona, prefetchedOffers) {
    const allowed = canSeeAccountFields(profile, persona);
    const offers = !allowed ? new Map() : prefetchedOffers || await engine.getOffers(persona.accountId, items.map((i) => i.doc.sku));
    return items.map((i) => ({
      ...shapeProduct(profile, i.doc, persona, offers.get(i.doc.sku)),
      score: i.score ?? null,
      ...(i.doc.variantCount > 1 ? { variantCount: i.doc.variantCount, variantManufacturers: i.doc.variantManufacturers } : {}),
      ...(i.why ? { why: i.why } : {}),
    }));
  }

  async function identifierLookup(id, persona) {
    const r = await engine.findByIdentifier(normalizeId(id));
    return {
      kind: 'identifier', query: id, total: r.items.length,
      items: await shapeAll(r.items.map((doc) => ({ doc, score: null })), persona),
      facets: [], access: accessSummary(profile, persona), debug: r.debug,
      note: r.items.length ? 'Exact identifier match (deterministic equality lookup — no relevance ranking).' : `No active product has identifier "${id}".`,
    };
  }

  return {
    engine, embedder, status, normalizeId, isIdentifier, vectorPlan, shapeAll,
    async search({ q = '', category, filters = {}, page = 1, personaId }) {
      const persona = resolvePersona(profile, personaId);
      if (q && isIdentifier(q)) return identifierLookup(q, persona);
      const r = await engine.keywordSearch({ q, category, filters, page, pageSize: 24 });
      return { kind: 'keyword', query: q, total: r.total, totalIsLowerBound: !!r.totalIsLowerBound, familyTotal: r.familyTotal, familyTotalIsLowerBound: r.familyTotalIsLowerBound, page, items: await shapeAll(r.items, persona), facets: r.facets, access: accessSummary(profile, persona), debug: r.debug };
    },
    async autocomplete(q) { return q?.trim().length >= 2 ? engine.autocomplete(q.trim()) : { items: [] }; },
    async semantic({ q = '', category, filters = {}, personaId, limit = 12 }) {
      const persona = resolvePersona(profile, personaId);
      if (!q.trim()) return { kind: 'semantic', items: [], total: 0, note: 'Describe the product characteristics you are looking for.' };
      if (isIdentifier(q)) return { ...(await identifierLookup(q, persona)), note: 'Looks like an exact identifier — used exact lookup instead of vector similarity.' };
      const lower = q.toLowerCase();
      const blocked = (profile.contentPolicy?.semanticBlockedTerms || []).find((t) => lower.includes(t));
      if (blocked) return { kind: 'semantic', blocked: true, items: [], total: 0, note: profile.contentPolicy.blockedMessage, access: accessSummary(profile, persona) };
      const [queryVector, plan] = await Promise.all([embedder.embedQuery(q), vectorPlan({ category, filters })]);
      const r = await engine.vectorSearch({ queryVector, category, filters, limit, plan });
      const qToks = new Set(tokenize(q).filter((t) => !STOP.has(t)));
      const qConcepts = new Set(conceptsIn(profile, q));
      const items = r.items.map((i) => {
        const text = embeddingText(profile, i.doc);
        const dToks = new Set(tokenize(text));
        return { ...i, why: {
          similarity: Number(i.score.toFixed(4)),
          matchedTerms: [...qToks].filter((t) => dToks.has(t)),
          matchedConcepts: embedder.simulated ? conceptsIn(profile, text).filter((c) => qConcepts.has(c)) : [],
          evidence: [i.doc.attributes?.packageDescription, i.doc.attributes?.presentation, i.doc.attributes?.supplyType, i.doc.attributes?.storageTemperature, ...(i.doc.handlingFlags || [])].filter(Boolean).slice(0, 4),
        } };
      });
      return {
        kind: 'semantic', query: q, total: items.length, items: await shapeAll(items, persona),
        filtersApplied: { category: category || null, ...filters },
        access: accessSummary(profile, persona), debug: { ...r.debug, embeddedWith: embedder.label, embeddedText: 'query text only (input_type=query)' },
        note: 'Similarity is a discovery signal only. It does not establish equivalence, substitutability, clinical suitability, compatibility or safety. Verify SKU and attributes.',
      };
    },
    /**
     * Hybrid retrieval for RAG: one $rankFusion round trip when the cluster supports it (8.0+),
     * otherwise results-only $vectorSearch + $search (no facets/count) fused with RRF in app code.
     */
    async hybrid({ q, category, filters = {}, personaId, limit = 6, intents = [], queryVector: preVector }) {
      const persona = resolvePersona(profile, personaId);
      const [queryVector, plan] = await Promise.all([preVector || embedder.embedQuery(q), vectorPlan({ category, filters })]);
      let items, debug;
      const lexicalQuery = keywordify(q);
      const weights = { vector: 1, keyword: 1, attributes: 1, ...(profile.rag?.hybridWeights || {}) };
      const intentList = intents.map(({ path, value }) => ({ path, value }));
      if (engine.hybridSearch) {
        const r = await engine.hybridSearch({ q, lexicalQuery, queryVector, category, filters, limit, plan, weights, intents: intentList });
        items = r.items.map((i) => ({ doc: i.doc, score: i.score, via: i.via }));
        debug = { ...r.debug, lexicalQuery, weights, intents: intentList };
      } else {
        const [v, k, a] = await Promise.all([
          engine.vectorSearch({ queryVector, category, filters, limit: limit * COLLAPSE, plan }),
          engine.keywordResults({ q: lexicalQuery, category, filters, limit: limit * COLLAPSE }),
          intentList.length ? engine.intentResults({ intents: intentList, category, filters, limit: limit * COLLAPSE }) : { items: [] },
        ]);
        const fused = fuse([
          { name: 'vector', items: v.items, weight: weights.vector },
          { name: 'keyword', items: k.items, weight: weights.keyword },
          { name: 'attributes', items: a.items, weight: weights.attributes },
        ], limit * COLLAPSE)
          .map((f) => ({ doc: f.item.doc, score: Number(f.rrf.toFixed(5)), via: f.via }));
        const key = profile.search?.collapseField;
        items = key ? collapseItems(fused, key, limit) : fused.slice(0, limit);
        debug = { executedBy: `${engine.mode === 'atlas' ? 'MongoDB Atlas' : 'Local mock'} — 2 parallel queries, weighted reciprocal rank fusion in app code (k=60)`, roundTrips: intentList.length ? 3 : 2, lexicalQuery, weights, intents: intentList, vector: v.debug, keyword: k.debug, ...(a.debug ? { attributes: a.debug } : {}) };
      }
      const shaped = await shapeAll(items.map((i) => ({ doc: i.doc, score: i.score })), persona);
      return {
        items: shaped.map((s, n) => ({ ...s, retrievedVia: items[n].via, rrf: items[n].score })),
        access: accessSummary(profile, persona), plan, debug,
      };
    },
    async product(sku, personaId) {
      const persona = resolvePersona(profile, personaId);
      const r = await engine.findByIdentifier(normalizeId(sku));
      if (!r.items.length) return null;
      const [shaped] = await shapeAll([{ doc: r.items[0] }], persona);
      const cat = categoryById(profile, shaped.category);
      return { product: shaped, categoryLabel: cat?.label, attributeDefs: cat?.attributes || [], access: accessSummary(profile, persona), debug: r.debug };
    },
    async categories() {
      const r = await engine.categoryCounts();
      const counts = Object.fromEntries(r.items.map((x) => [x.category, x.count]));
      return { items: profile.categories.map((c) => ({ id: c.id, label: c.label, description: c.description, count: counts[c.id] || 0 })), debug: r.debug };
    },
    async under(sku) {
      const raw = sku ? await engine.rawDocument(sku.toUpperCase()) : null;
      if (raw?.embedding) raw.embedding = [...raw.embedding.slice(0, 6).map((x) => Number(x.toFixed(4))), `… ${raw.embedding.length - 6} more`];
      const fmt = mode === 'atlas' ? storageFormat(env) : 'array (mock, in memory)';
      return {
        status, document: raw, embeddingText: raw ? embeddingText(profile, raw) : null,
        indexes: { search: searchIndexDefinition(profile), vector: vectorIndexDefinition(profile, embedder.dims) },
        validator: buildJsonSchema(profile), stats: await engine.stats(),
        embeddingStorage: {
          format: fmt,
          approxBytesPerVector: { binData: approxVectorBytes(embedder.dims, 'binData'), array: approxVectorBytes(embedder.dims, 'array') },
        },
        hybrid: mode === 'atlas' ? { serverVersion: engine.serverVersion, rankFusion: engine.serverFusion } : { rankFusion: false, note: 'mock mode fuses in app code' },
      };
    },
  };
}
