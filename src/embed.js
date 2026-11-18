import { tokenize, conceptsIn } from './text.js';

/**
 * Embedding providers.
 *  - voyage: real Voyage AI embeddings (requires VOYAGE_API_KEY). Documents use input_type=document,
 *    queries use input_type=query, as recommended by Voyage AI.
 *  - local:  SIMULATED embeddings. Feature hashing of tokens, bigrams and profile concept hints into a
 *    fixed-size vector. Deterministic, offline, and clearly NOT a learned semantic model.
 */
export function createEmbedder(profile, env = process.env) {
  const provider = (env.EMBEDDING_PROVIDER || (env.VOYAGE_API_KEY ? 'voyage' : 'local')).toLowerCase();
  if (provider === 'voyage') {
    if (!env.VOYAGE_API_KEY) throw new Error('EMBEDDING_PROVIDER=voyage requires VOYAGE_API_KEY');
    return voyageEmbedder(env);
  }
  return localEmbedder(profile, Number(env.LOCAL_EMBEDDING_DIMS || 512));
}

function voyageEmbedder(env) {
  const model = env.VOYAGE_MODEL || 'voyage-4-lite';
  // voyage-4 family models share an embedding space: documents can be embedded with a larger model
  // and queries with a smaller/faster one. Defaults to the document model.
  const queryModel = env.VOYAGE_QUERY_MODEL || model;
  const dims = Number(env.VOYAGE_DIMS || 1024);
  const baseUrl = (env.VOYAGE_BASE_URL || 'https://api.voyageai.com/v1').replace(/\/$/, '');
  async function call(input, inputType, useModel = model) {
    const res = await fetch(`${baseUrl}/embeddings`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', authorization: `Bearer ${env.VOYAGE_API_KEY}` },
      body: JSON.stringify({ input, model: useModel, input_type: inputType, output_dimension: dims }),
    });
    if (!res.ok) throw new Error(`Voyage AI embeddings failed: ${res.status} ${await res.text()}`);
    const body = await res.json();
    return body.data.sort((a, b) => a.index - b.index).map((d) => d.embedding);
  }
  return {
    id: `voyage:${model}`, model, queryModel, dims, simulated: false,
    label: `Voyage AI ${model}${queryModel !== model ? ` (queries: ${queryModel})` : ''} (${dims} dims)`,
    async embedDocuments(texts) {
      const out = [];
      for (let i = 0; i < texts.length; i += 128) out.push(...(await call(texts.slice(i, i + 128), 'document')));
      return out;
    },
    async embedQuery(text) { return (await call([text], 'query', queryModel))[0]; },
  };
}

/**
 * Voyage AI reranker (cross-encoder). Enabled when VOYAGE_API_KEY is set; disable with RERANK=off.
 * Returns null when unavailable so callers keep the first-stage retrieval order.
 */
export function createReranker(env = process.env) {
  const mode = (env.RERANK || '').toLowerCase();
  if (['off', 'false', '0'].includes(mode) || !env.VOYAGE_API_KEY) return null;
  if ((env.EMBEDDING_PROVIDER || '').toLowerCase() === 'local' && mode !== 'on') return null;
  const model = env.VOYAGE_RERANK_MODEL || 'rerank-3';
  const baseUrl = (env.VOYAGE_BASE_URL || 'https://api.voyageai.com/v1').replace(/\/$/, '');
  return {
    id: `voyage:${model}`, model, label: `Voyage AI ${model}`,
    /** Returns [{ index, score }] sorted by relevance (descending). */
    async rerank(query, documents, topK) {
      if (!documents.length) return [];
      const res = await fetch(`${baseUrl}/rerank`, {
        method: 'POST',
        headers: { 'content-type': 'application/json', authorization: `Bearer ${env.VOYAGE_API_KEY}` },
        body: JSON.stringify({ query, documents, model, ...(topK ? { top_k: topK } : {}), truncation: true }),
      });
      if (!res.ok) throw new Error(`Voyage AI rerank failed: ${res.status} ${await res.text()}`);
      const body = await res.json();
      return body.data.map((d) => ({ index: d.index, score: d.relevance_score }));
    },
  };
}

// voyage-4 family models share one embedding space, so documents and queries may use different members.
const VOYAGE_4_FAMILY = new Set(['voyage-4-large', 'voyage-4', 'voyage-4-lite', 'voyage-4-nano']);

/**
 * Can queries from `embedder` be compared with documents embedded as `stored` ({ model: id, dims })?
 * Returns { ok, reason }. A dimension mismatch makes $vectorSearch fail; a model mismatch silently
 * degrades relevance, which is worse.
 */
export function checkEmbeddingCompatibility(stored, embedder) {
  if (!stored?.model) return { ok: true, reason: 'no stored embedding metadata to compare' };
  if (stored.dims !== embedder.dims) return { ok: false, fatal: true, reason: `stored vectors have ${stored.dims} dims but ${embedder.id} produces ${embedder.dims}. Re-seed or set VOYAGE_DIMS=${stored.dims}.` };
  const docModel = stored.model.replace(/^voyage:/, '');
  const queryModel = embedder.queryModel || embedder.model;
  if (stored.model === embedder.id && queryModel === embedder.model) return { ok: true, reason: `stored embeddings match ${embedder.id}` };
  if (VOYAGE_4_FAMILY.has(docModel) && VOYAGE_4_FAMILY.has(queryModel)) return { ok: true, reason: `voyage-4 shared space (documents: ${docModel}, queries: ${queryModel})` };
  return { ok: false, reason: `documents were embedded with ${stored.model} but queries use ${queryModel}; similarity scores are meaningless. Re-seed (npm run seed) or set VOYAGE_MODEL to match.` };
}

function fnv(str) {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
  return h >>> 0;
}

const STOP = new Set(['a', 'an', 'the', 'and', 'or', 'for', 'of', 'in', 'into', 'to', 'with', 'that', 'must', 'by', 'on', 'my', 'is', 'are', 'be', 'from', 'as', 'at', 'it', 'something', 'product', 'products', 'item', 'items', 'fictional', 'supplied', 'stay']);

export function localEmbedder(profile, dims = 512) {
  function vec(text) {
    const v = new Float64Array(dims);
    const add = (feature, w) => { const h = fnv(feature); v[h % dims] += (h & 0x80000000 ? -1 : 1) * w; };
    const toks = tokenize(text).filter((t) => !STOP.has(t));
    toks.forEach((t, i) => { add(`t:${t}`, 1); if (i) add(`b:${toks[i - 1]}_${t}`, 0.5); });
    for (const c of conceptsIn(profile, text)) add(`c:${c}`, 3);
    let n = 0; for (const x of v) n += x * x; n = Math.sqrt(n) || 1;
    return Array.from(v, (x) => Number((x / n).toFixed(6)));
  }
  return {
    id: `local-hash-${dims}`, model: 'local-hash', dims, simulated: true,
    label: `SIMULATED local hashed embeddings (${dims} dims) — not a learned model`,
    async embedDocuments(texts) { return texts.map(vec); },
    async embedQuery(text) { return vec(text); },
  };
}

export function cosine(a, b) {
  let d = 0, na = 0, nb = 0;
  for (let i = 0; i < a.length; i++) { d += a[i] * b[i]; na += a[i] * a[i]; nb += b[i] * b[i]; }
  return d / (Math.sqrt(na * nb) || 1);
}
