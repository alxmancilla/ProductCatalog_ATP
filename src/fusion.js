/** Reciprocal-rank fusion in application code — same formula as $rankFusion (k = 60). */
export const RRF_K = 60;
/** Over-fetch factor when collapsing near-duplicates (keep in sync with pipelines.COLLAPSE_OVERFETCH). */
export const COLLAPSE = 4;

export function fuse(lists, topK) {
  const score = new Map();
  for (const { name, items, weight = 1 } of lists) {
    items.forEach((item, rank) => {
      const key = item.sku ?? item.doc?.sku;
      const cur = score.get(key) || { item, rrf: 0, via: [] };
      cur.rrf += weight / (RRF_K + rank + 1);
      cur.via.push(`${name} #${rank + 1}`);
      score.set(key, cur);
    });
  }
  return [...score.values()].sort((a, b) => b.rrf - a.rrf).slice(0, topK);
}

/**
 * Collapse near-duplicates (e.g. the same item from several labelers) keeping the best-ranked one.
 * Mirrors the $group stage used in Atlas pipelines. Items are { doc, score, ... } in rank order.
 */
export function collapseItems(items, key, limit) {
  const seen = new Map();
  for (const it of items) {
    const k = it.doc[key];
    if (!seen.has(k)) seen.set(k, { ...it, doc: { ...it.doc, variantCount: 1, variantManufacturers: [it.doc.manufacturer] } });
    else {
      const top = seen.get(k).doc;
      top.variantCount += 1;
      if (!top.variantManufacturers.includes(it.doc.manufacturer)) top.variantManufacturers.push(it.doc.manufacturer);
    }
  }
  return [...seen.values()].slice(0, limit);
}
