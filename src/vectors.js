/**
 * Embedding storage format for Atlas.
 *  - binData (default): BSON BinData subtype 9 (vector), float32 — ~3× smaller than an array of
 *    doubles (4 bytes/dim vs ~8 bytes/dim + per-element BSON overhead). Indexed by Atlas Vector
 *    Search as-is; queries keep using plain float arrays (full-fidelity float32).
 *  - array: plain array of numbers (easier to read in Compass; used in mock mode).
 */
export function storageFormat(env = process.env) {
  return (env.EMBEDDING_STORAGE || 'binData').toLowerCase() === 'array' ? 'array' : 'binData';
}

/** Convert in place before writing to Atlas. `Binary` comes from the mongodb driver (≥ 6.6). */
export function toStoredVectors(docs, Binary, format = storageFormat()) {
  if (format !== 'binData') return docs;
  for (const d of docs) {
    if (Array.isArray(d.embedding)) {
      d.embedding = Binary.fromFloat32Array(Float32Array.from(d.embedding));
      d.embeddingMeta = { ...d.embeddingMeta, storage: 'binData-float32' };
    }
  }
  return docs;
}

/** Read back either storage format as a plain number array (for display / mock math). */
export function vectorToArray(v) {
  if (!v) return v;
  if (Array.isArray(v)) return v;
  if (typeof v.toFloat32Array === 'function') return Array.from(v.toFloat32Array());
  return v;
}

/** Approximate stored size in bytes of one embedding, for the "under the hood" panel. */
export function approxVectorBytes(dims, format) {
  return format === 'binData' ? dims * 4 + 2 : dims * (8 + 2 + String(dims).length + 1);
}
