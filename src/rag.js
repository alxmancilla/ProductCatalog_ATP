/**
 * Optional RAG step: retrieve catalog products (Atlas Search + Atlas Vector Search, fused with
 * reciprocal-rank fusion in app code), then ask an LLM to answer ONLY from the retrieved public
 * catalog content, citing SKUs. Citations are verified against the retrieved set.
 *
 * Generation providers (env):
 *   LLM_PROVIDER=openai     OPENAI_API_KEY, LLM_MODEL   (Chat Completions API)
 *   LLM_PROVIDER=anthropic  ANTHROPIC_API_KEY, LLM_MODEL (Messages API)
 *   (unset)                 SIMULATED template answer — no LLM is called; labeled in the UI/API.
 * Restricted/account fields (price, stock) are never placed in the prompt.
 */

import { fuse } from './fusion.js';
export { fuse };

export function createGenerator(env = process.env) {
  const provider = (env.LLM_PROVIDER || '').toLowerCase();
  if (!provider) return null;
  if (!env.LLM_MODEL) throw new Error('LLM_PROVIDER is set but LLM_MODEL is missing (set it to a current model ID from your provider).');
  if (provider === 'openai') {
    if (!env.OPENAI_API_KEY) throw new Error('LLM_PROVIDER=openai requires OPENAI_API_KEY');
    return {
      label: `OpenAI ${env.LLM_MODEL}`,
      async generate({ system, user }) {
        const res = await fetch(`${env.OPENAI_BASE_URL || 'https://api.openai.com/v1'}/chat/completions`, {
          method: 'POST',
          headers: { 'content-type': 'application/json', authorization: `Bearer ${env.OPENAI_API_KEY}` },
          body: JSON.stringify({ model: env.LLM_MODEL, temperature: 0, messages: [{ role: 'system', content: system }, { role: 'user', content: user }] }),
        });
        if (!res.ok) throw new Error(`OpenAI request failed: ${res.status} ${await res.text()}`);
        return (await res.json()).choices[0].message.content;
      },
    };
  }
  if (provider === 'anthropic') {
    if (!env.ANTHROPIC_API_KEY) throw new Error('LLM_PROVIDER=anthropic requires ANTHROPIC_API_KEY');
    return {
      label: `Anthropic ${env.LLM_MODEL}`,
      async generate({ system, user }) {
        const res = await fetch('https://api.anthropic.com/v1/messages', {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'x-api-key': env.ANTHROPIC_API_KEY, 'anthropic-version': '2023-06-01' },
          body: JSON.stringify({ model: env.LLM_MODEL, max_tokens: 700, temperature: 0, system, messages: [{ role: 'user', content: user }] }),
        });
        if (!res.ok) throw new Error(`Anthropic request failed: ${res.status} ${await res.text()}`);
        return (await res.json()).content.filter((c) => c.type === 'text').map((c) => c.text).join('\n');
      },
    };
  }
  throw new Error(`Unsupported LLM_PROVIDER "${provider}" (use openai or anthropic)`);
}

/** Public, citation-friendly context block for one product. Account fields are deliberately excluded. */
export function contextFor(profile, item) {
  const cat = profile.categories.find((c) => c.id === item.category);
  const labels = Object.fromEntries((cat?.attributes || []).map((a) => [a.key, a.label]));
  const ext = profile.sourceOfRecord?.externalId;
  return [
    `[${item.sku}] ${item.name}`,
    `Category: ${cat?.label || item.category}`,
    ext && item[ext.field] ? `${ext.label}: ${item[ext.field]}` : null,
    item.brandGenericDesignation ? `Type: ${item.brandGenericDesignation}` : null,
    item.activeIngredient ? `Active ingredient: ${item.activeIngredient}` : null,
    `Manufacturer: ${item.manufacturer}`,
    ...Object.entries(item.attributes || {}).map(([k, v]) => `${labels[k] || k}: ${v}`),
    item.handlingFlags?.length ? `Handling: ${item.handlingFlags.join(', ')}` : null,
    `Description: ${item.description}`,
  ].filter(Boolean).join('\n');
}

export function buildPrompt(profile, question, items) {
  const rag = profile.rag || {};
  const system = [
    `You are the ${rag.assistantName || 'catalog assistant'} for ${profile.retailer.name}.`,
    'Answer using ONLY the catalog excerpts provided. If they do not contain the answer, say so plainly.',
    'Cite every product you mention with its SKU in square brackets, exactly as given, e.g. [ABC-123456]. Do not cite anything else.',
    'Do not infer attributes that are not in the excerpts. Semantic similarity does not mean products are equivalent or interchangeable.',
    ...(rag.instructions || []),
    'Be concise: a short summary sentence, then a bulleted list of the relevant products.',
  ].join('\n');
  const user = `Catalog excerpts:\n\n${items.map((i) => contextFor(profile, i)).join('\n\n---\n\n')}\n\nQuestion: ${question}`;
  return { system, user };
}

/** Deterministic fallback used when no LLM is configured. Clearly labeled SIMULATED. */
function templateAnswer(question, items) {
  if (!items.length) return 'No catalog content matched this question.';
  const lines = items.map((i) => {
    const a = i.attributes || {};
    const detail = [a.packageDescription || a.packSize, a.presentation, a.storageTemperature, ...(i.handlingFlags || [])].filter(Boolean).join('; ');
    return `- ${i.name} — ${i.manufacturer}${detail ? ` (${detail})` : ''} [${i.sku}]`;
  });
  return `These catalog items are the closest matches for your question, based on their catalog descriptions and attributes:\n${lines.join('\n')}\n\nVerify the SKU and attributes on each product page.`;
}

export function extractCitations(text) {
  return [...new Set([...String(text).matchAll(/\[([A-Z0-9]{2,6}-\d{5,6})\]/g)].map((m) => m[1]))];
}

export function createRag(profile, svc, { generator = null } = {}) {
  const topK = profile.rag?.topK || 6;
  return {
    label: generator ? `RAG · ${generator.label}` : 'RAG · SIMULATED generation (template answer, no LLM configured)',
    simulated: !generator,
    async ask({ q = '', category, filters = {}, personaId, intents = [], queryVector }) {
      const question = q.trim();
      if (!profile.rag?.enabled) return { kind: 'rag', disabled: true, items: [], note: 'RAG is not enabled for this profile.' };
      if (!question) return { kind: 'rag', items: [], note: 'Ask a question about product characteristics.' };
      const t0 = Date.now();
      // Guardrails + identifier short-circuit, without running retrieval.
      const lower = question.toLowerCase();
      const blocked = (profile.contentPolicy?.semanticBlockedTerms || []).find((t) => lower.includes(t));
      if (blocked) return { kind: 'rag', blocked: true, items: [], total: 0, note: profile.contentPolicy.blockedMessage };
      if (svc.isIdentifier(question)) return { ...(await svc.search({ q: question, personaId })), kind: 'identifier' };
      const h = await svc.hybrid({ q: question, category, filters, personaId, limit: topK, intents, queryVector });
      const items = h.items;
      const prompt = buildPrompt(profile, question, items);
      const t1 = Date.now();
      const answer = generator ? await generator.generate(prompt) : templateAnswer(question, items);
      const cited = extractCitations(answer);
      const retrieved = new Set(items.map((i) => i.sku));
      return {
        kind: 'rag', query: question, answer,
        citations: cited.filter((s) => retrieved.has(s)),
        unsupportedCitations: cited.filter((s) => !retrieved.has(s)),
        total: items.length, items,
        filtersApplied: { category: category || null, ...filters },
        access: h.access,
        generation: { provider: generator?.label || 'SIMULATED template (no LLM)', simulated: !generator },
        timings: { retrievalMs: t1 - t0, generationMs: Date.now() - t1 },
        note: 'Answer generated only from the public catalog excerpts listed below. It is not clinical advice and does not establish product equivalence; prices and stock are never sent to the model.',
        debug: { retrieval: { ...h.debug, plan: h.plan }, prompt },
      };
    },
  };
}
