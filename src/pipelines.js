import { createHash } from 'node:crypto';
import { searchPaths, autocompletePaths, allFacetPaths, facetFieldsFor } from './profile.js';
import { publicProjection } from './access.js';

/** Base names; deployed indexes are versioned as `<base>_<definitionHash>` (see scripts/create-indexes.js). */
export const SEARCH_INDEX_BASE = process.env.ATLAS_SEARCH_INDEX || 'catalog_search';
export const VECTOR_INDEX_BASE = process.env.ATLAS_VECTOR_INDEX || 'catalog_vector';
/**
 * Active index names used by every query builder. The Atlas engine sets these from the
 * `catalog_meta` pointer document (blue/green cutover); mock mode keeps the base names.
 */
export const INDEX = { search: SEARCH_INDEX_BASE, vector: VECTOR_INDEX_BASE };
export function setActiveIndexes({ search, vector } = {}) {
  if (search) INDEX.search = search;
  if (vector) INDEX.vector = vector;
}
/** Content-addressed index name: same definition → same name, changed definition → new name. */
export function versionedIndexName(base, definition) {
  return `${base}_${createHash('sha1').update(JSON.stringify(definition)).digest('hex').slice(0, 8)}`;
}
export const SYNONYM_MAPPING = 'catalog_synonyms';

/* ----------------------------- index definitions ----------------------------- */

const STD = 'lucene.standard';
const ac = { type: 'autocomplete', tokenization: 'edgeGram', minGrams: 2, maxGrams: 15, foldDiacritics: true };

/** Atlas Search index generated from the profile: lexical + autocomplete + token (facet/exact) mappings. */
export function searchIndexDefinition(profile) {
  const fields = {};
  const add = (path, def) => {
    const [head, ...rest] = path.split('.');
    if (rest.length) {
      fields[head] ??= { type: 'document', dynamic: false, fields: {} };
      const f = fields[head].fields;
      f[rest.join('.')] = [...(f[rest.join('.')] || []), def];
    } else fields[head] = [...(Array.isArray(fields[head]) ? fields[head] : []), def];
  };
  for (const { path } of searchPaths(profile)) add(path, { type: 'string', analyzer: STD });
  for (const path of autocompletePaths(profile)) add(path, ac);
  for (const path of allFacetPaths(profile)) add(path, { type: 'token' });
  for (const id of profile.identifierFields) { add(id, { type: 'token' }); add(id, { ...ac, tokenization: 'edgeGram', minGrams: 3 }); }
  add('status', { type: 'token' });
  add('title', { type: 'token' }); // browse sort by the shopper-facing title
  // collapse single-definition arrays for readability
  const tidy = (obj) => Object.fromEntries(Object.entries(obj).map(([k, v]) => [k, Array.isArray(v) ? (v.length === 1 ? v[0] : v) : { ...v, fields: tidy(v.fields) }]));
  return {
    analyzer: STD,
    searchAnalyzer: STD,
    mappings: { dynamic: false, fields: tidy(fields) },
    synonyms: [{ name: SYNONYM_MAPPING, analyzer: STD, source: { collection: 'synonyms' } }],
  };
}

/**
 * Vector quantization (VECTOR_QUANTIZATION=scalar|binary|none, default scalar): Atlas keeps int8
 * vectors in the HNSW graph (~4x less search-node RAM) and full-fidelity vectors on disk. Recall
 * loss is small, and the rerank stage restores precision at the top of the list.
 */
export const VECTOR_QUANTIZATION = (process.env.VECTOR_QUANTIZATION || 'scalar').toLowerCase();

export function vectorIndexDefinition(profile, dims, quantization = VECTOR_QUANTIZATION) {
  return {
    fields: [
      { type: 'vector', path: 'embedding', numDimensions: dims, similarity: 'cosine', ...(quantization !== 'none' ? { quantization } : {}) },
      ...profile.vectorFilterFields.map((path) => ({ type: 'filter', path })),
    ],
  };
}

/** Atlas Search synonyms collection documents (equivalent mappings). */
export const synonymDocs = (profile) => (profile.synonyms || []).map((synonyms, i) => ({ _id: `syn-${i + 1}`, mappingType: 'equivalent', synonyms }));

/* ------------------------------- query builders ------------------------------ */

/** filters: { "attributes.dosageForm": ["Tablet"], handlingFlags: ["Unit dose"], ... } */
function searchFilterClauses(category, filters) {
  const clauses = [{ equals: { path: 'status', value: 'active' } }];
  if (category) clauses.push({ equals: { path: 'category', value: category } });
  for (const [path, values] of Object.entries(filters || {})) {
    if (!values?.length) continue;
    clauses.push(values.length === 1
      ? { equals: { path, value: values[0] } }
      : { compound: { should: values.map((value) => ({ equals: { path, value } })), minimumShouldMatch: 1 } });
  }
  return clauses;
}

export function searchOperator(profile, { q, category, filters }) {
  const filter = searchFilterClauses(category, filters);
  if (!q?.trim()) return { compound: { filter } };
  // One text clause per boost tier (not per field) keeps the compound query small.
  const tiers = new Map();
  for (const { path, boost } of searchPaths(profile)) tiers.set(boost, [...(tiers.get(boost) || []), path]);
  const should = [...tiers].sort((a, b) => b[0] - a[0]).map(([boost, paths]) => ({
    text: { query: q, path: paths.length === 1 ? paths[0] : paths, synonyms: SYNONYM_MAPPING, score: { boost: { value: boost } } },
  }));
  should.push({ phrase: { query: q, path: searchPaths(profile).filter((x) => x.boost >= 2).map((x) => x.path), slop: 1, score: { boost: { value: 4 } } } });
  should.push({ text: { query: q, path: ['name', 'description'], fuzzy: { maxEdits: 1, prefixLength: 2 }, score: { boost: { value: 0.5 } } } });
  should.push({ autocomplete: { query: q, path: 'name', score: { boost: { value: 2 } } } });
  return { compound: { should, minimumShouldMatch: 1, filter } };
}

export const facetDefs = (profile, category) => facetFieldsFor(profile, category);

/**
 * Results + facet counts + total in ONE round trip: $search with the facet collector, then
 * $facet splits the page of documents from the $$SEARCH_META metadata.
 */
/** Max SKUs considered when grouping keyword results into product families. */
export const FAMILY_WINDOW = 400;

/**
 * Results + facet counts + total in ONE round trip: $search with the facet collector, then
 * $facet splits (a) the page of product FAMILIES (SKUs grouped by collapseField, e.g. productId),
 * (b) the family count and (c) $$SEARCH_META (facet buckets + SKU count).
 */
export function keywordPipeline(profile, opts) {
  const { page = 1, pageSize = 24 } = opts;
  const defs = facetDefs(profile, opts.category);
  const facets = Object.fromEntries(defs.map((d, i) => [`f${i}`, { type: 'string', path: d.path, numBuckets: 25 }]));
  const key = profile.search?.collapseField;
  const pageStages = [{ $skip: (page - 1) * pageSize }, { $limit: pageSize }];
  const docs = key
    ? [
      { $limit: FAMILY_WINDOW },
      { $group: { _id: `$${key}`, top: { $first: '$$ROOT' }, variantCount: { $sum: 1 }, variantManufacturers: { $addToSet: '$manufacturer' } } },
      { $sort: opts.q ? { 'top.score': -1, _id: 1 } : { 'top.title': 1, _id: 1 } },
      ...pageStages,
      { $replaceWith: { $mergeObjects: ['$top', { variantCount: '$variantCount', variantManufacturers: '$variantManufacturers' }] } },
      { $project: { ...publicProjection(profile), score: 1, variantCount: 1, variantManufacturers: 1 } },
    ]
    : [...pageStages, { $project: { ...publicProjection(profile), score: 1 } }];
  return [
    { $search: {
      index: INDEX.search,
      facet: { operator: searchOperator(profile, opts), facets },
      // lowerBound is exact up to 1,000 matches and approximate above — cheaper than an exact total.
      count: { type: 'lowerBound', threshold: 1000 },
      ...(opts.q ? {} : { sort: { title: 1 } }),
    } },
    { $addFields: { score: { $meta: 'searchScore' } } },
    { $facet: {
      docs,
      ...(key ? { families: [{ $limit: FAMILY_WINDOW }, { $group: { _id: `$${key}` } }, { $count: 'n' }] } : {}),
      meta: [{ $replaceWith: '$$SEARCH_META' }, { $limit: 1 }],
    } },
  ];
}

/**
 * Structured-intent retrieval: products carrying the attribute values recognised in the query
 * (e.g. "bulk bottles" → Package type = Bottle, Handling = Bulk pack) rank by how many they match.
 * Exact `equals` on token fields — a soft ranking signal for hybrid search, not a filter.
 */
export function intentOperator(intents, { category, filters } = {}) {
  return { compound: {
    should: intents.map(({ path, value }) => ({ equals: { path, value } })),
    minimumShouldMatch: 1,
    filter: searchFilterClauses(category, filters),
  } };
}

export function intentResultsPipeline(profile, { intents, limit = 12, ...opts }) {
  return [
    { $search: { index: INDEX.search, ...intentOperator(intents, opts) } },
    { $limit: limit },
    { $project: { ...publicProjection(profile), score: { $meta: 'searchScore' } } },
  ];
}

/** Results-only lexical retrieval (no facet collector, no count) — used by RAG / hybrid retrieval. */
export function keywordResultsPipeline(profile, { limit = 12, ...opts }) {
  return [
    { $search: { index: INDEX.search, ...searchOperator(profile, opts) } },
    { $limit: limit },
    { $project: { ...publicProjection(profile), score: { $meta: 'searchScore' } } },
  ];
}

export function autocompletePipeline(profile, q) {
  return [
    { $search: { index: INDEX.search, compound: {
      should: [
        ...autocompletePaths(profile).map((path) => ({ autocomplete: { query: q, path, fuzzy: { maxEdits: 1, prefixLength: 2 } } })),
        ...profile.identifierFields.map((path) => ({ autocomplete: { query: q, path, score: { boost: { value: 5 } } } })),
      ],
      minimumShouldMatch: 1,
      filter: [{ equals: { path: 'status', value: 'active' } }],
    } } },
    { $limit: 8 },
    { $project: { _id: 0, sku: 1, name: 1, category: 1, manufacturer: 1, score: { $meta: 'searchScore' } } },
  ];
}

export function vectorFilter(profile, { category, filters }) {
  const and = [{ status: { $eq: 'active' } }];
  if (category) and.push({ category: { $eq: category } });
  for (const [path, values] of Object.entries(filters || {})) {
    if (!values?.length) continue;
    if (!profile.vectorFilterFields.includes(path)) continue; // only indexed filter fields are allowed
    and.push(values.length === 1 ? { [path]: { $eq: values[0] } } : { [path]: { $in: values } });
  }
  return and.length === 1 ? and[0] : { $and: and };
}

/**
 * $vectorSearch stage. plan.exact → ENN (exhaustive, used for highly selective pre-filters);
 * otherwise ANN with numCandidates = plan.candidateFactor × limit (default 20×, capped at 10,000).
 */
export function vectorSearchStage(profile, { queryVector, limit = 12, plan = {}, ...opts }) {
  const base = { index: INDEX.vector, path: 'embedding', queryVector, limit, filter: vectorFilter(profile, opts) };
  return plan.exact
    ? { $vectorSearch: { ...base, exact: true } }
    : { $vectorSearch: { ...base, numCandidates: Math.min(10000, Math.max(limit, limit * (plan.candidateFactor || 20))) } };
}

/** How many raw hits to fetch per result when collapsing near-duplicates. */
export { COLLAPSE as COLLAPSE_OVERFETCH } from './fusion.js';
import { COLLAPSE as COLLAPSE_OVERFETCH } from './fusion.js';

/**
 * Collapse near-duplicates (same `collapseField`, e.g. identical item from several labelers):
 * keep the best-scoring document per key and report how many variants were folded in.
 * Input must already be in score order with `score` set.
 */
function collapseStages(profile, limit) {
  const key = profile.search?.collapseField;
  if (!key) return [{ $limit: limit }];
  return [
    { $group: { _id: `$${key}`, top: { $first: '$$ROOT' }, variantCount: { $sum: 1 }, variantManufacturers: { $addToSet: '$manufacturer' } } },
    { $sort: { 'top.score': -1, _id: 1 } },
    { $limit: limit },
    { $replaceWith: { $mergeObjects: ['$top', { variantCount: '$variantCount', variantManufacturers: '$variantManufacturers' }] } },
  ];
}

const shapeStage = (profile, extra = {}) => ({ $project: { ...publicProjection(profile), score: 1, variantCount: 1, variantManufacturers: 1, ...extra } });

export function vectorPipeline(profile, { limit = 12, ...opts }) {
  const collapse = !!profile.search?.collapseField;
  const fetch = collapse ? Math.min(limit * COLLAPSE_OVERFETCH, 10000) : limit;
  return [
    vectorSearchStage(profile, { ...opts, limit: fetch }),
    { $addFields: { score: { $meta: 'vectorSearchScore' } } },
    ...collapseStages(profile, limit),
    shapeStage(profile),
  ];
}

/**
 * Server-side hybrid retrieval with $rankFusion (MongoDB 8.0+): vector + lexical in ONE round trip.
 * Input pipelines may not contain $project; shaping/collapsing happens after fusion.
 * The lexical branch receives the content words of the question (see keywordify) so
 * natural-language filler words don't produce noisy OR matches.
 */
export function rankFusionPipeline(profile, { q, lexicalQuery = q, queryVector, category, filters, limit = 6, plan = {}, weights = { vector: 1, keyword: 1 }, intents = [] }) {
  const collapse = !!profile.search?.collapseField;
  const perPipeline = limit * (collapse ? COLLAPSE_OVERFETCH : 2);
  return [
    { $rankFusion: {
      input: { pipelines: {
        vector: [vectorSearchStage(profile, { queryVector, category, filters, limit: perPipeline, plan })],
        keyword: [{ $search: { index: INDEX.search, ...searchOperator(profile, { q: lexicalQuery, category, filters }) } }, { $limit: perPipeline }],
        ...(intents.length ? { attributes: [{ $search: { index: INDEX.search, ...intentOperator(intents, { category, filters }) } }, { $limit: perPipeline }] } : {}),
      } },
      combination: { weights: intents.length ? weights : { vector: weights.vector, keyword: weights.keyword } },
      scoreDetails: true,
    } },
    { $addFields: { score: { $meta: 'score' }, scoreDetails: { $meta: 'scoreDetails' } } },
    ...collapseStages(profile, limit),
    shapeStage(profile, { scoreDetails: 1 }),
  ];
}

/**
 * Exact identifier lookup: a plain indexed equality query, intentionally not a relevance query.
 * `_id` is the SKU, so SKU lookups use the built-in _id index; each other identifier has its own
 * B-tree index (every $or branch must be indexed to avoid a collection scan).
 */
export const identifierQuery = (profile, id) => ({ $or: profile.identifierFields.map((f) => ({ [f === 'sku' ? '_id' : f]: id })), status: 'active' });

/**
 * Family page in ONE round trip: all active SKUs of a productId (served by {productId, _id}) and, for
 * an entitled account, each SKU's offer via $lookup (served by offers {accountId, sku}).
 */
export function familyPipeline(profile, { productId, accountId, offersCollection = 'offers' }) {
  return [
    { $match: { productId, status: 'active' } },
    { $sort: { _id: 1 } },
    { $limit: 200 },
    { $project: publicProjection(profile) },
    ...(accountId ? [{ $lookup: {
      from: offersCollection,
      localField: 'sku',
      foreignField: 'sku',
      pipeline: [{ $match: { accountId } }, { $limit: 1 }],
      as: 'offer',
    } }] : []),
  ];
}

/** B-tree indexes on `products`, derived from the profile. */
export function productIndexes(profile) {
  const ext = profile.sourceOfRecord?.externalId?.field;
  return [
    ...profile.identifierFields.filter((f) => f !== 'sku').map((f) => (f === 'productId'
      // Family page: equality on productId + sort by _id served by one index (no in-memory SORT).
      ? { key: { productId: 1, _id: 1 }, name: 'productId_id' }
      : { key: { [f]: 1 }, name: f, ...(f === ext ? { unique: true } : {}) })),
    { key: { status: 1, category: 1 }, name: 'status_category' },
  ];
}

export function categoryCountsPipeline() {
  return [{ $match: { status: 'active' } }, { $group: { _id: '$category', count: { $sum: 1 } } }, { $sort: { _id: 1 } }];
}
