import { tokenize, norm, expandSynonyms } from '../text.js';
import { searchPaths, autocompletePaths, facetFieldsFor } from '../profile.js';
import { cosine } from '../embed.js';
import { collapseItems, COLLAPSE } from '../fusion.js';
import { keywordPipeline, keywordResultsPipeline, intentResultsPipeline, facetDefs, autocompletePipeline, vectorPipeline, identifierQuery, categoryCountsPipeline } from '../pipelines.js';

const get = (o, path) => path.split('.').reduce((x, k) => x?.[k], o);
const values = (o, path) => { const v = get(o, path); return v === undefined ? [] : Array.isArray(v) ? v : [v]; };

/**
 * LOCAL MOCK ENGINE — an in-memory approximation of the Atlas Search / Vector Search behavior used by
 * the demo so it can run without a cluster. Every response is labeled simulated, and includes the
 * Atlas pipeline that WOULD run in Atlas mode (not executed).
 */
export function createMockEngine(profile, { products, offers, accountLists = [] }) {
  const docs = products.filter((d) => d.status === 'active');
  const paths = searchPaths(profile);
  const index = docs.map((d) => ({ d, fields: paths.map(({ path, boost }) => ({ boost, toks: values(d, path).flatMap(tokenize) })) }));
  const df = new Map();
  for (const { fields } of index) for (const t of new Set(fields.flatMap((f) => f.toks))) df.set(t, (df.get(t) || 0) + 1);
  const idf = (t) => Math.log(1 + docs.length / (1 + (df.get(t) || 0)));
  const offerMap = new Map(offers.map((o) => [`${o.accountId}:${o.sku}`, o]));
  const matchesFilters = (d, category, filters) =>
    (!category || d.category === category) &&
    Object.entries(filters || {}).every(([p, vals]) => !vals?.length || values(d, p).some((v) => vals.includes(String(v))));

  function lexicalScore(entry, qToks, synToks) {
    let score = 0;
    qToks.forEach((qt, i) => {
      const last = i === qToks.length - 1;
      let best = 0;
      for (const f of entry.fields) {
        if (f.toks.includes(qt)) best = Math.max(best, f.boost * idf(qt));
        else if (last && qt.length >= 2 && f.toks.some((t) => t.startsWith(qt))) best = Math.max(best, f.boost * 0.6 * idf(qt));
      }
      score += best;
    });
    if (qToks.length > 1) {
      const phrase = ` ${qToks.join(' ')} `;
      for (const f of entry.fields) if (` ${f.toks.join(' ')} `.includes(phrase)) { score += f.boost * 2; break; }
    }
    for (const st of synToks) for (const f of entry.fields) if (f.toks.includes(st)) { score += f.boost * 0.4 * idf(st); break; }
    return score;
  }

  function lexicalHits(q, category, filters) {
    const qToks = tokenize(q);
    const synToks = [...new Set(expandSynonyms(profile, q).flatMap(tokenize))].filter((t) => !qToks.includes(t));
    let hits = index.filter((e) => matchesFilters(e.d, category, filters));
    if (qToks.length) {
      return hits.map((e) => ({ d: e.d, score: lexicalScore(e, qToks, synToks) })).filter((h) => h.score > 0).sort((a, b) => b.score - a.score || a.d.sku.localeCompare(b.d.sku));
    }
    return hits.map((e) => ({ d: e.d, score: null })).sort((a, b) => a.d.name.localeCompare(b.d.name));
  }

  return {
    mode: 'mock',
    serverFusion: false,
    async keywordResults(opts) {
      const hits = lexicalHits(opts.q || '', opts.category, opts.filters).slice(0, opts.limit || 12);
      return { items: hits.map((h) => ({ doc: h.d, score: h.score })), debug: { executedBy: 'Local mock engine (simulated Atlas Search)', equivalentAtlasPipeline: keywordResultsPipeline(profile, opts) } };
    },
    async intentResults(opts) {
      const { intents, category, filters, limit = 12 } = opts;
      const hits = docs.filter((d) => matchesFilters(d, category, filters))
        .map((d) => ({ doc: d, score: intents.filter(({ path, value }) => values(d, path).map(String).includes(value)).length }))
        .filter((h) => h.score > 0).sort((a, b) => b.score - a.score || a.doc.sku.localeCompare(b.doc.sku)).slice(0, limit);
      return { items: hits, debug: { executedBy: 'Local mock engine', equivalentAtlasPipeline: intentResultsPipeline(profile, opts) } };
    },
    async keywordSearch(opts) {
      const { q = '', category, filters, page = 1, pageSize = 24 } = opts;
      const hits = lexicalHits(q, category, filters);
      const defs = facetDefs(profile, opts.category);
      const facets = defs.map((def) => {
        const counts = new Map();
        for (const h of hits) for (const v of values(h.d, def.path)) counts.set(String(v), (counts.get(String(v)) || 0) + 1);
        return { ...def, buckets: [...counts].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count).slice(0, 25) };
      });
      const key = profile.search?.collapseField;
      let rows = hits.map((h) => ({ doc: h.d, score: h.score }));
      let familyTotal;
      if (key) {
        const window = rows.slice(0, 400);
        rows = collapseItems(window, key, Infinity);
        if (!q) rows.sort((a, b) => (a.doc.title || a.doc.name).localeCompare(b.doc.title || b.doc.name));
        familyTotal = rows.length;
      }
      return {
        total: hits.length,
        totalIsLowerBound: hits.length > 1000, // mirrors Atlas count.lowerBound (exact up to 1,000)
        ...(key ? { familyTotal, familyTotalIsLowerBound: hits.length > 400 } : {}),
        items: rows.slice((page - 1) * pageSize, page * pageSize),
        facets,
        debug: { executedBy: 'Local mock engine (simulated Atlas Search)', equivalentAtlasPipeline: keywordPipeline(profile, opts), roundTrips: 1 },
      };
    },
    async autocomplete(q) {
      const qn = norm(q);
      const fields = [...autocompletePaths(profile), ...profile.identifierFields];
      const seen = new Set();
      const out = [];
      for (const d of docs) {
        const hit = fields.some((p) => values(d, p).some((v) => norm(v).startsWith(qn) || norm(v).split(/[^a-z0-9]+/).some((w) => w.startsWith(qn))));
        if (hit && !seen.has(d.name)) { seen.add(d.name); out.push({ sku: d.sku, name: d.name, category: d.category, manufacturer: d.manufacturer }); }
        if (out.length >= 8) break;
      }
      return { items: out, debug: { executedBy: 'Local mock engine (simulated autocomplete)', equivalentAtlasPipeline: autocompletePipeline(profile, q) } };
    },
    async vectorSearch(opts) {
      const { queryVector, category, filters, limit = 12 } = opts;
      const ranked = docs.filter((d) => d.embedding && matchesFilters(d, category, filters))
        .map((d) => ({ doc: d, score: (cosine(queryVector, d.embedding) + 1) / 2 })) // same normalization Atlas uses for cosine
        .sort((a, b) => b.score - a.score);
      const key = profile.search?.collapseField;
      const hits = key ? collapseItems(ranked.slice(0, limit * COLLAPSE), key, limit) : ranked.slice(0, limit);
      const shown = vectorPipeline(profile, { ...opts, queryVector: [`<${queryVector.length} floats>`] });
      return { items: hits, debug: { executedBy: 'Local mock engine (SIMULATED vector search — exact cosine scan, not Atlas Vector Search)', plan: opts.plan, equivalentAtlasPipeline: shown } };
    },
    async findByIdentifier(id) {
      const q = identifierQuery(profile, id);
      return { items: docs.filter((d) => profile.identifierFields.some((f) => d[f] === id)), debug: { executedBy: 'Local mock engine', equivalentAtlasQuery: { find: q } } };
    },
    async bySkus(skus) { const set = new Set(skus); return docs.filter((d) => set.has(d.sku)); },
    async familyWithOffers(productId, accountId) {
      const items = docs.filter((d) => d.productId === productId).sort((a, b) => a.sku.localeCompare(b.sku));
      return {
        items,
        offers: new Map(accountId ? items.map((d) => [d.sku, offerMap.get(`${accountId}:${d.sku}`)]).filter(([, o]) => o) : []),
        debug: { executedBy: 'Local mock engine', roundTrips: 1 },
      };
    },
    async family(productId) {
      return { items: docs.filter((d) => d.productId === productId).sort((a, b) => a.sku.localeCompare(b.sku)), debug: { executedBy: 'Local mock engine', equivalentAtlasQuery: { find: { productId, status: 'active' } } } };
    },
    async getAccountList(accountId, type) { return accountLists.find((l) => l.accountId === accountId && l.type === type) || null; },
    async getOffers(accountId, skus) {
      return new Map(skus.map((s) => [s, offerMap.get(`${accountId}:${s}`)]).filter(([, o]) => o));
    },
    async categoryCounts() {
      const m = new Map();
      for (const d of docs) m.set(d.category, (m.get(d.category) || 0) + 1);
      return { items: [...m].map(([category, count]) => ({ category, count })), debug: { executedBy: 'Local mock engine', equivalentAtlasPipeline: categoryCountsPipeline() } };
    },
    async rawDocument(sku) { const d = docs.find((x) => x.sku === sku); return d ? structuredClone(d) : null; },
    async stats() { return { products: docs.length, offers: offers.length }; },
  };
}

export { facetFieldsFor };
