import { resolvePersona, canSeeAccountFields, accessSummary } from './access.js';
import { categoryById } from './profile.js';
import { tokenize, expandSynonyms } from './text.js';

/**
 * Shopper-facing experience layer on top of the catalog service:
 *  - find(): ONE search box that routes to exact lookup, keyword, hybrid or a grounded answer
 *  - family(): product family page (all SKUs of a productId) with variant selectors
 *  - reorder(): account-specific reorder list (restricted, like offers)
 *  - suggestFilters(): turn query words into facet suggestions ("bottles" → Package type = Bottle)
 * Retailer specifics come from the profile; nothing here is Masters-specific.
 */
const QUESTION_START = /^(what|which|who|where|when|why|how|do|does|did|is|are|can|could|should|would|will|have|has|tell|show|list|compare)\b/i;
export const isQuestion = (q) => /\?\s*$/.test(q) || QUESTION_START.test(q.trim());

const GENERIC_TOKENS = new Set(['pack', 'case', 'box', 'unit', 'count', 'product', 'supply', 'type']);

export function suggestFilters(profile, q, facets, activeFilters = {}, activeCategory) {
  const qTokens = new Set([...tokenize(q), ...expandSynonyms(profile, q).flatMap(tokenize)]);
  const phrases = profile.embedding?.flagPhrases || {};
  const out = [];
  for (const f of facets) {
    for (const b of f.buckets) {
      if (f.path === 'category' ? activeCategory === b.value : activeFilters[f.path]?.includes(b.value)) continue;
      const label = f.path === 'category' ? (categoryById(profile, b.value)?.label || b.value) : b.value;
      const vTokens = tokenize(label).filter((t) => t.length > 2 && !GENERIC_TOKENS.has(t) && !/^\d/.test(t));
      const direct = vTokens.length > 0 && vTokens.every((t) => qTokens.has(t));
      const viaPhrase = f.path === 'handlingFlags' && phrases[b.value]
        && tokenize(phrases[b.value]).some((t) => t.length >= 5 && !GENERIC_TOKENS.has(t) && qTokens.has(t));
      if (direct || viaPhrase) out.push({ path: f.path, facetLabel: f.label, value: b.value, label, count: b.count, reason: direct ? 'matches your words' : 'related handling term' });
    }
  }
  return out.sort((a, b) => (a.reason === b.reason ? b.count - a.count : a.reason === 'matches your words' ? -1 : 1)).slice(0, 4);
}

export function createExperience(profile, svc, rag) {
  const { engine } = svc;

  // Unfiltered category facets change only when the catalog changes: cache them (5 min) so
  // descriptive/question queries don't spend a round trip rebuilding the sidebar.
  const facetCache = new Map();
  async function browseFacets(category, filters = {}) {
    const cacheable = !Object.values(filters).some((v) => v?.length);
    const key = category || '*';
    const hit = cacheable && facetCache.get(key);
    if (hit && Date.now() - hit.at < 300000) return hit.facets;
    const r = await svc.search({ q: '', category, filters });
    if (cacheable) facetCache.set(key, { at: Date.now(), facets: r.facets });
    return r.facets;
  }

  // Facet-value vocabulary across ALL categories (cached), so suggestions can propose
  // category-specific filters (e.g. Package type = Bottle) even before a category is chosen.
  let vocab = null;
  async function facetVocabulary() {
    if (vocab && Date.now() - vocab.at < 300000) return vocab.facets;
    const merged = new Map();
    for (const c of profile.categories) {
      for (const f of await browseFacets(c.id, {})) {
        if (!merged.has(f.path)) merged.set(f.path, { ...f, buckets: new Map() });
        const m = merged.get(f.path).buckets;
        for (const b of f.buckets) m.set(b.value, (m.get(b.value) || 0) + b.count);
      }
    }
    vocab = { at: Date.now(), facets: [...merged.values()].map((f) => ({ ...f, buckets: [...f.buckets].map(([value, count]) => ({ value, count })) })) };
    return vocab.facets;
  }
  async function suggestionsFor(query, facets, filters, category) {
    return suggestFilters(profile, query, category ? facets : await facetVocabulary(), filters, category);
  }

  async function find({ q = '', category, filters = {}, page = 1, personaId }) {
    const query = q.trim();
    const t0 = Date.now();
    if (query && svc.isIdentifier(query)) {
      const r = await svc.search({ q: query, personaId });
      return { ...r, strategy: { id: 'identifier', label: 'Exact identifier lookup' }, suggestions: [], ms: Date.now() - t0 };
    }
    if (query && isQuestion(query) && profile.rag?.enabled) {
      // Embed the question in parallel with facet/intent detection (independent work).
      const vectorP = svc.isIdentifier(query) ? null : svc.embedder.embedQuery(query);
      vectorP?.catch(() => {});
      const facets = await browseFacets(category, filters);
      const intents = await suggestionsFor(query, facets, filters, category);
      const r = await rag.ask({ q: query, category, filters, personaId, intents, queryVector: await vectorP });
      return { ...r, facets, strategy: { id: 'answer', label: 'Answer from catalog content (hybrid retrieval + grounded generation)' }, suggestions: r.blocked ? [] : intents, ms: Date.now() - t0 };
    }
    const contentWords = tokenize(query).filter((t) => t.length > 2);
    if (query && contentWords.length >= 4) {
      // Start the query embedding immediately; facets + intent detection run meanwhile.
      const vectorP = svc.embedder.embedQuery(query);
      vectorP.catch(() => {});
      const facets = await browseFacets(category, filters);
      const suggestions = await suggestionsFor(query, facets, filters, category);
      const h = await svc.hybrid({ q: query, category, filters, personaId, limit: 24, intents: suggestions, queryVector: await vectorP });
      return {
        kind: 'hybrid', query, total: h.items.length, items: h.items, facets, access: h.access, debug: { ...h.debug, plan: h.plan },
        strategy: { id: 'hybrid', label: `Keyword + semantic${suggestions.length ? ' + recognised attributes' : ''} (descriptive query)` },
        note: `Ranked by combining keyword match, semantic similarity${suggestions.length ? ` and the attributes recognised in your words (${suggestions.map((x) => x.label).join(', ')})` : ''}. Use the filters to confirm attributes.`,
        suggestions, ms: Date.now() - t0,
      };
    }
    const r = await svc.search({ q: query, category, filters, page, personaId });
    if (query && r.total === 0) {
      const [h, facets] = await Promise.all([svc.hybrid({ q: query, category, filters, personaId, limit: 24 }), browseFacets(category, filters)]);
      const relaxed = Object.keys(filters).length ? Object.entries(filters).map(([path, values]) => ({ path, values })) : [];
      return {
        kind: 'hybrid', query, total: h.items.length, items: h.items, facets, access: h.access, debug: { ...h.debug, plan: h.plan },
        strategy: { id: 'fallback', label: 'No keyword matches — showing closest semantic matches' },
        note: `No products contain “${query}”${relaxed.length ? ' with the current filters' : ''}. These are the closest matches by meaning; check attributes before ordering.`,
        relaxFilters: relaxed, suggestions: await suggestionsFor(query, facets, filters, category), ms: Date.now() - t0,
      };
    }
    return { ...r, strategy: { id: query ? 'keyword' : 'browse', label: query ? 'Keyword search' : 'Browse' }, suggestions: query ? await suggestionsFor(query, r.facets, filters, category) : [], ms: Date.now() - t0 };
  }

  async function family(productId, { personaId, sku } = {}) {
    const persona = resolvePersona(profile, personaId);
    const allowed0 = canSeeAccountFields(profile, persona);
    // One round trip: family SKUs + (for entitled accounts only) their offers via $lookup.
    const r = await engine.familyWithOffers(productId, allowed0 ? persona.accountId : null);
    if (!r.items.length) return null;
    const variants = await svc.shapeAll(r.items.map((doc) => ({ doc })), persona, r.offers);
    const cat = categoryById(profile, variants[0].category);
    const labels = Object.fromEntries((cat?.attributes || []).map((a) => [a.key, a.label]));
    const axisKeys = [...new Set(variants.flatMap((v) => Object.keys(v.attributes || {})))]
      .filter((k) => new Set(variants.map((v) => JSON.stringify(v.attributes?.[k]))).size > 1);
    // Drop axes fully determined by another axis (e.g. Package type follows from Package description).
    const determines = (a, b) => { const m = new Map(); return variants.every((v) => { const ka = JSON.stringify(v.attributes?.[a]); const vb = JSON.stringify(v.attributes?.[b]); if (m.has(ka) && m.get(ka) !== vb) return false; m.set(ka, vb); return true; }); };
    const distinct = (k) => new Set(variants.map((v) => JSON.stringify(v.attributes?.[k]))).size;
    const kept = axisKeys.filter((b) => !axisKeys.some((a) => a !== b && determines(a, b) && (distinct(a) > distinct(b) || (distinct(a) === distinct(b) && a < b))));
    const axes = kept.filter((k) => k !== 'packCount' && k !== 'dosesPerPackage').map((k) => ({ key: `attributes.${k}`, label: labels[k] || k, values: [...new Set(variants.map((v) => v.attributes[k]))] }));
    if (new Set(variants.map((v) => v.manufacturer)).size > 1) axes.push({ key: 'manufacturer', label: 'Manufacturer', values: [...new Set(variants.map((v) => v.manufacturer))].sort() });
    const selected = variants.find((v) => v.sku === sku) || variants[0];
    const allowed = canSeeAccountFields(profile, persona);
    const inStockStatus = profile.accountData?.synthetic?.statuses?.[0]?.value;
    return {
      productId, title: selected.title || selected.name, category: selected.category, categoryLabel: cat?.label, icon: cat?.icon,
      documents: cat?.documents || [], attributeDefs: cat?.attributes || [], axes, variants, selectedSku: selected.sku,
      inStockAlternatives: allowed && inStockStatus ? variants.filter((v) => v.account?.inventoryStatus === inStockStatus).map((v) => v.sku) : [],
      ordering: profile.ordering || null,
      access: accessSummary(profile, persona), debug: r.debug,
    };
  }

  async function reorder({ personaId }) {
    const persona = resolvePersona(profile, personaId);
    const cfg = profile.accountData?.reorder;
    if (!cfg) return { available: false, note: 'This retailer profile has no reorder list.' };
    if (!canSeeAccountFields(profile, persona)) return { available: false, label: cfg.label, note: `${cfg.label} is available to signed-in accounts only (demo persona switch).`, items: [] };
    const list = await engine.getAccountList(persona.accountId, 'reorder');
    if (!list) return { available: true, label: cfg.label, items: [] };
    const skus = list.items.map((i) => i.sku);
    const docs = await engine.bySkus(skus); // one indexed $in query on _id
    const shaped = await svc.shapeAll(docs.map((doc) => ({ doc })), persona);
    const bySku = Object.fromEntries(list.items.map((i) => [i.sku, i]));
    return {
      available: true, label: cfg.label, source: list.source, accountId: persona.accountId,
      items: shaped.map((p) => ({ ...p, history: bySku[p.sku] })).sort((a, b) => b.history.timesOrdered - a.history.timesOrdered),
      access: accessSummary(profile, persona),
    };
  }

  return { find, family, reorder, suggestionsFor, browseFacets };
}
