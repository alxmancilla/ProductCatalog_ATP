import { createHash } from 'node:crypto';

export const norm = (s) => String(s ?? '').toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');

export function stem(t) {
  if (t.length > 4 && t.endsWith('ies')) return t.slice(0, -3) + 'y';
  if (t.length > 3 && t.endsWith('es') && /(ch|sh|x|ss)es$/.test(t)) return t.slice(0, -2);
  if (t.length > 3 && t.endsWith('s') && !t.endsWith('ss')) return t.slice(0, -1);
  return t;
}

export const tokenize = (s) => norm(s).split(/[^a-z0-9.%]+/).map((t) => t.replace(/^\.+|\.+$/g, '')).filter(Boolean).map(stem);

/** Values from a product used for lexical search and embeddings. */
export function flattenAttributes(attrs = {}) {
  return Object.entries(attrs).map(([k, v]) => `${k}: ${v}`).join('; ');
}

/**
 * Text that is embedded for each product. Built only from public catalog content, so
 * restricted (account-specific) data never leaks into vectors.
 * Profile `embedding.leadAttributes` are placed FIRST (e.g. packaging/presentation) so that the
 * shopper-relevant format signal is not drowned out by product names; `embedding.flagPhrases`
 * render handling flags as plain-language catalog copy.
 */
export function embeddingText(profile, doc) {
  const cat = profile.categories.find((c) => c.id === doc.category);
  const labels = Object.fromEntries((cat?.attributes || []).map((a) => [a.key, a.label]));
  const lead = profile.embedding?.leadAttributes || [];
  const attrs = doc.attributes || {};
  const leadText = lead.filter((k) => attrs[k] !== undefined).map((k) => `${labels[k] || k}: ${attrs[k]}`).join('. ');
  const rest = Object.entries(attrs).filter(([k]) => !lead.includes(k)).map(([k, v]) => `${labels[k] || k}: ${v}`).join('. ');
  const phrases = profile.embedding?.flagPhrases || {};
  const handling = (doc.handlingFlags || []).map((f) => phrases[f] || f);
  return [
    leadText,
    handling.length ? `Handling: ${handling.join('; ')}` : '',
    `Product: ${doc.name}`,
    `Category: ${cat?.label || doc.category}`,
    doc.brandGenericDesignation && `Type: ${doc.brandGenericDesignation}`,
    doc.activeIngredient && `Active ingredient: ${doc.activeIngredient}`,
    rest,
    doc.description,
  ].filter(Boolean).join('. ');
}

const QUERY_STOP = new Set(['a', 'an', 'the', 'and', 'or', 'for', 'of', 'in', 'into', 'to', 'with', 'that', 'this', 'these', 'those',
  'do', 'does', 'did', 'you', 'your', 'we', 'i', 'me', 'my', 'our', 'is', 'are', 'be', 'it', 'its', 'can', 'could', 'would', 'should',
  'what', 'which', 'who', 'how', 'where', 'when', 'any', 'some', 'have', 'has', 'carry', 'sell', 'stock', 'offer', 'available',
  'there', 'please', 'show', 'find', 'need', 'looking', 'want', 'come', 'comes', 'on', 'at', 'by', 'from', 'as', 'about', 'they', 'them']);

/** Reduce a natural-language question to content words for the lexical branch of hybrid retrieval. */
export function keywordify(q) {
  const words = String(q).toLowerCase().replace(/[^a-z0-9%.\- ]+/g, ' ').split(/\s+/).filter((w) => w && !QUERY_STOP.has(w));
  return words.join(' ') || String(q);
}

export const sha1 = (s) => createHash('sha1').update(s).digest('hex').slice(0, 16);

/** Expand a query with profile synonym groups (mirrors the Atlas Search synonyms collection). */
export function expandSynonyms(profile, query) {
  const q = ` ${norm(query)} `;
  const extra = [];
  for (const group of profile.synonyms || []) {
    if (group.some((term) => q.includes(` ${norm(term)} `) || q.includes(` ${norm(term)}`))) extra.push(...group);
  }
  return extra;
}

/** Profile concept hints present in text (used by the simulated embedder and for explanations). */
export function conceptsIn(profile, text) {
  const t = ` ${norm(text).replace(/[^a-z0-9%.\-]+/g, ' ')} `;
  return (profile.semanticHints || []).filter((h) => h.terms.some((term) => t.includes(` ${norm(term)}`))).map((h) => h.concept);
}
