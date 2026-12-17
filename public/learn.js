// Didactic layer for presenter mode: one lesson card per tab, a step-by-step "What just happened"
// built from the real API response, a glossary, and explanations of the inventory simulation.
// Plain language first; the MongoDB detail sits on a second line of each step.

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const code = (s) => `<code>${esc(s)}</code>`;

/* --------------------------------- glossary --------------------------------- */
export const GLOSSARY = {
  lexical: ['Lexical (keyword) search', 'Finds products that contain the words you typed, using an inverted index — like the index at the back of a book. Fast and exact, but it matches words, not meaning.'],
  inverted: ['Inverted index', 'A map from each word to the documents that contain it. Atlas Search (built on Apache Lucene) keeps one next to your collection and updates it automatically.'],
  synonyms: ['Synonyms', 'Words treated as equivalent at query time (e.g. "head torch" = "headlamp"). Here they live in a MongoDB collection the merchandising team can edit without redeploying.'],
  fuzzy: ['Fuzzy matching', 'Tolerates small typos. This demo allows 1 edit (insert, delete, change or swap one letter) after the first letter, and ranks fuzzy hits below exact ones.'],
  autocomplete: ['Autocomplete', 'Suggestions while you type, from an index of word beginnings (edge n-grams: "he", "hea", "head"…).'],
  facet: ['Facet', 'A filter with counts ("Brand: Northwind (12)"). Atlas Search computes results, facet counts and the total in one query.'],
  filterVsScore: ['Filter vs. score', 'Filters decide which products may appear (yes/no). Scoring only decides the order of the products that passed. Mixing the two is a classic source of "why is this here?" bugs.'],
  embedding: ['Embedding (vector)', 'A list of numbers (here 512 or 1024) produced by an AI model that captures what a text means. Texts with similar meaning get vectors that point in similar directions.'],
  cosine: ['Cosine similarity', 'How closely two vectors point in the same direction: 1 = same meaning, 0 = unrelated. Shown as "similarity" on the cards.'],
  vectorSearch: ['Vector search', 'Finds the products whose embeddings are closest to the query embedding — search by meaning instead of by words. In MongoDB: the $vectorSearch aggregation stage.'],
  preFilter: ['Pre-filter', 'Structured conditions (category, brand, in stock…) applied inside the vector search, so the nearest neighbours are found only among products that qualify.'],
  ann: ['ANN (approximate nearest neighbours)', 'Walks a graph index (HNSW) and examines numCandidates vectors instead of all of them. Very fast; occasionally misses a true neighbour. More candidates = better recall, more work.'],
  enn: ['ENN (exact nearest neighbours)', 'Compares the query with every qualifying vector. Perfect recall, cost grows with the number of products — ideal when a filter leaves only a few.'],
  rerank: ['Reranking', 'A second, slower model (a cross-encoder) reads the query and each candidate together and re-scores them. Typical pattern: fetch 3× the results with vector search, keep the best after reranking.'],
  crossEncoder: ['Cross-encoder', 'A model that looks at query and document side by side, so it can weigh details ("1 person", "lightest") that a single embedding of each text blurs together.'],
  hybrid: ['Hybrid search', 'Runs keyword search and vector search for the same query and merges the two ranked lists, so exact words and meaning both count.'],
  rrf: ['Reciprocal rank fusion (RRF)', 'A way to merge ranked lists: each list gives a product weight ÷ (60 + its rank). Products that rank well in several lists rise to the top. In MongoDB 8.0+: the $rankFusion stage.'],
  rag: ['RAG (retrieval-augmented generation)', 'First retrieve relevant catalog content, then let an LLM write an answer using only that content, with citations you can check.'],
  grounded: ['Grounded answer', 'An answer that only uses the retrieved excerpts. Each claim cites a SKU; citations to anything that was not retrieved are flagged.'],
  family: ['Product family', 'All SKUs of one product (pack sizes, colours, manufacturers) grouped by productId, so results show one card per product.'],
  projection: ['Projection / shaping', 'The server chooses which fields go into the response for each persona. Fields a persona may not see are never sent — not merely hidden in the browser.'],
  atp: ['Available to promise (ATP)', 'What can safely be promised to a new order: on hand − reserved − safety stock. "In stock" is not a promise.'],
  safety: ['Safety stock', 'Units a store keeps back for walk-in customers and counting errors. Online orders cannot use them; a sale at the till can.'],
  conditional: ['Conditional update', 'An update that only applies if a condition still holds, e.g. "take 1 unit only if ATP ≥ 1". MongoDB checks and writes a single document atomically, so two shoppers can never both get the last unit.'],
  transaction: ['Multi-document transaction', 'Several writes that succeed or fail together. Here: take a unit of stock and a pickup slot — both or neither.'],
  ttl: ['TTL index', 'An index that deletes documents automatically once a date field is in the past (the monitor runs about once a minute). Used here to expire 15-minute holds.'],
  changeStream: ['Change stream', 'A live feed of inserts, updates and deletes on a collection. The app reacts to inventory changes and expired holds without polling.'],
  preImage: ['Pre-image', 'The version of a document before it changed or was deleted, delivered with the change-stream event — so the app knows what an expired hold contained.'],
  idempotent: ['Idempotent', 'Doing it twice has the same effect as doing it once. Releases record a marker keyed by the hold, so a redelivered event changes nothing.'],
  hold: ['Hold (cart reservation)', 'Adding to the cart reserves the units for a limited time instead of selling them: other shoppers can\'t take them, but nothing has left the shelf. If the shopper walks away, the hold expires and the units return.'],
  checkout: ['Checkout', 'The moment held units become a sale: they leave the shelf (on hand) and the reservation together, and an order is written. Here it is one transaction: every line succeeds, or nothing changes.'],
  boundedArray: ['Bounded array', 'An embedded list with a maximum size enforced by the schema validator (maxItems), so a document can\'t grow without limit. The cart keeps its lines inside the cart document, capped.'],
};

export function term(key, label) {
  const g = GLOSSARY[key];
  if (!g) return esc(label);
  return `<abbr class="term" tabindex="0" data-term="${key}" title="${esc(`${g[0]}: ${g[1]}`)}">${esc(label ?? g[0])}</abbr>`;
}

export function glossaryHtml() {
  return `<dl class="glossary">${Object.entries(GLOSSARY).sort((a, b) => a[1][0].localeCompare(b[1][0]))
    .map(([k, [t, d]]) => `<div id="g-${k}"><dt>${esc(t)}</dt><dd>${esc(d)}</dd></div>`).join('')}</dl>`;
}

/* ------------------------------- lesson cards ------------------------------- */
// `ex` = profile.discoveryExamples, `rag` = profile.rag. Each "try" item: [query, what to notice].
export function lesson(mode, profile) {
  const ex = profile.discoveryExamples || { keyword: [], sku: [], semantic: [] };
  const sem = (ex.semantic || []).map((s) => s.query);
  const questions = profile.rag?.exampleQuestions || [];
  const typo = ex.keyword.find((k) => /hedlamp|sleping|atorvastatn/.test(k));
  const L = {
    smart: {
      title: 'One search box, the right engine for each query',
      problem: 'Shoppers type item numbers, product names, descriptions and full questions into the same box. Each needs a different kind of search, and the shopper should never have to choose.',
      how: [
        `Looks like a SKU or item number → ${term('lexical', 'exact lookup')} on an indexed field. One result or none, never a guess.`,
        `Ends in “?” or starts with “how/what/which…” → ${term('rag', 'grounded answer')}.`,
        `4 or more content words → ${term('hybrid', 'hybrid search')}: keywords and meaning together.`,
        `Short keywords → ${term('lexical', 'keyword search')} with ${term('facet', 'facets')}.`,
        'Keywords found nothing → falls back to the closest matches by meaning, and says so.',
      ],
      tryIt: [[ex.sku[0], 'exactly one result, labelled “Exact identifier lookup”'], [ex.keyword[0], 'one card per product family, facets on the left'],
        [sem[0], 'route “Keyword + semantic”'], [questions[2] || questions[0], 'an answer with clickable SKU citations']],
      features: ['$search', '$vectorSearch', '$rankFusion', 'indexed find on _id'],
      takeaway: 'The shopper sees one box; the application picks the MongoDB query that fits.',
    },
    keyword: {
      title: 'Atlas Search: matching words, fast and forgiving',
      problem: 'Shoppers search with exact names, brands, abbreviations and typos. They expect instant suggestions and filters with counts.',
      how: [
        `Atlas Search keeps an ${term('inverted', 'inverted index')} next to the collection, updated automatically when products change.`,
        'Each word is looked up in name, brand, description… A match in the name scores higher than one in the description.',
        `${term('synonyms', 'Synonyms')} and ${term('fuzzy', '1-typo tolerance')} widen the match; an exact phrase gets a boost.`,
        `Category and facet choices are ${term('filterVsScore', 'filters')}: they decide what appears, scoring only decides the order.`,
        'Results, facet counts and the total come back in one query.',
      ],
      tryIt: [[typo || ex.keyword[0], typo ? 'the typo still finds the right products' : 'weighted, relevance-ordered results'],
        [ex.keyword[1], 'facets adapt to the category'], [ex.sku[0], 'an exact lookup instead of a ranking'],
        [sem[0], 'the limit: words match, but the intent is missed']],
      features: ['$search compound', 'facet collector', 'synonyms collection', 'fuzzy', 'autocomplete'],
      takeaway: 'Lexical search is precise and explainable, but it only knows the words, not what the shopper needs.',
    },
    semantic: {
      title: 'Vector Search: finding products by meaning',
      problem: 'Shoppers describe a need (“see the trail before sunrise”) rather than the product name. No product contains those words, so keyword search can’t help.',
      how: [
        `Each product’s public text was turned into an ${term('embedding', 'embedding')}: a list of numbers that captures its meaning. Price and stock are never included.`,
        'Your description is turned into a vector with the same model.',
        `${term('vectorSearch', '$vectorSearch')} finds the products whose vectors are closest (${term('cosine', 'cosine similarity')}).`,
        `Category and indexed facets are applied as a ${term('preFilter', 'pre-filter')} inside the search; the others are greyed out.`,
        `A planner chooses ${term('ann', 'approximate (ANN)')} or ${term('enn', 'exact (ENN)')} search depending on how many products the filter leaves.`,
      ],
      tryIt: sem.slice(0, 4).map((q) => [q, 'results that share the meaning, not the words']),
      features: ['$vectorSearch', 'vector index + filter fields', 'Voyage AI embeddings'],
      takeaway: 'Similarity is a discovery signal, not proof of equivalence: always confirm attributes.',
    },
    voyage: {
      title: 'Two-stage retrieval: fast recall, then precise reranking',
      problem: 'An embedding squeezes a whole product into one vector, so small but decisive details (“for one person”, “lightest”) can get lost.',
      how: [
        `Stage 1: one ${term('vectorSearch', 'vector search')} fetches 3× more candidates than are shown (cheap, high recall).`,
        `Stage 2: a ${term('crossEncoder', 'cross-encoder')} reranker reads the query and each candidate together and re-scores them (slower, more precise).`,
        'Left column: similarity order. Right column: the same candidates after reranking. ▲/▼ show what moved.',
        `With Automated Embedding the vector index itself calls Voyage AI: no embedding code in the app.`,
      ],
      tryIt: sem.slice(0, 3).map((q) => [q, 'compare the two columns and look for ▲']),
      features: ['$vectorSearch', 'Voyage AI rerank', 'autoEmbed index type'],
      takeaway: 'Reranking adds roughly 250 ms and is not always better: switch it on per surface, based on measured queries.',
    },
    ask: {
      title: 'Ask: answers written only from catalog content',
      problem: 'Some shoppers ask a question instead of searching. An LLM alone would invent products; it must answer from the catalog and show its sources.',
      how: [
        'A guardrail first refuses questions the retailer doesn’t allow (e.g. clinical advice).',
        `${term('hybrid', 'Hybrid retrieval')} finds relevant products (keywords + meaning, merged with ${term('rrf', 'RRF')}), optionally reranked.`,
        'Only those product excerpts (public fields only) are sent to the LLM, with instructions to cite SKUs.',
        `Each citation is checked: a SKU that wasn’t retrieved is flagged ⚠ (${term('grounded', 'grounding')}).`,
      ],
      tryIt: questions.slice(0, 3).map((q) => [q, 'cited SKUs you can click; the cards below are the evidence']),
      features: ['$rankFusion', '$vectorSearch', '$search', 'LLM via gateway'],
      takeaway: 'The database decides what is true; the model only phrases it. Prices and stock never reach the model.',
    },
  };
  return L[mode];
}

export function lessonHtml(mode, profile, open) {
  const l = lesson(mode, profile);
  if (!l) return '';
  const tryIt = l.tryIt.filter(([q]) => q);
  return `<details class="lesson" ${open ? 'open' : ''} data-lesson="${mode}">
    <summary><span class="lesson-tag">Lesson</span> ${esc(l.title)}</summary>
    <div class="lesson-grid">
      <section><h4>The problem</h4><p>${esc(l.problem)}</p><h4>Takeaway</h4><p class="takeaway">${esc(l.takeaway)}</p></section>
      <section><h4>How it works</h4><ol>${l.how.map((h) => `<li>${h}</li>`).join('')}</ol></section>
      <section><h4>Try this</h4><ul class="try">${tryIt.map(([q, notice]) => `<li><button type="button" class="chip" data-q="${esc(q)}">${esc(q)}</button><span class="muted tiny">Notice: ${esc(notice)}</span></li>`).join('')}</ul>
        <h4>MongoDB features</h4><p>${l.features.map((f) => `<span class="pill tech">${esc(f)}</span>`).join(' ')}</p></section>
    </div></details>`;
}

/* ---------------------------- what just happened ---------------------------- */
const contentWords = (q) => (q || '').toLowerCase().split(/[^\p{L}\p{N}]+/u).filter((t) => t.length > 2);

function planStep(plan) {
  if (!plan) return null;
  return plan.exact
    ? { title: 'Compared against every qualifying product (exact search)', plain: `Your filters leave only about ${plan.estimate} products, so checking each one exactly costs little and can’t miss a match.`, tech: `${term('enn', 'ENN')} · ${esc(plan.reason)}` }
    : { title: 'Searched the nearest neighbours approximately', plain: `The vector index examined ${plan.candidateFactor}× more candidates than it returned: fast, with very high recall.${plan.candidateFactor > 20 ? ' Extra candidates because attribute filters remove many of them.' : ''}`, tech: `${term('ann', 'ANN')} · ${esc(plan.reason)}` };
}

function rerankStep(rr) {
  if (!rr) return null;
  if (rr.skipped) return { title: 'Reranking skipped', plain: 'The order shown is the first-stage order. Toggle “Rerank” to compare.', tech: `${esc(rr.model)} · ${esc(rr.skipped)}`, muted: true };
  if (rr.error) return { title: 'Reranker unavailable — kept the first-stage order', plain: 'Search stays available when the reranker fails.', tech: esc(rr.error), muted: true };
  return { title: `Re-scored ${rr.candidates} candidates, kept the best ${rr.returned}`, plain: `A ${term('crossEncoder', 'cross-encoder')} read your words and each product together.`, tech: `${term('rerank', 'rerank')} · ${esc(rr.model)} · ${rr.ms} ms` };
}

function accessStep(r, profile) {
  const a = r.access;
  if (!a) return null;
  const restricted = (profile.visibility?.restrictedFields || []).map((f) => f.label.toLowerCase()).join(', ');
  return a.restrictedFieldsVisible
    ? { title: `Added account data for ${a.persona.label}`, plain: `The role “${a.persona.roleLabel}” is entitled, so ${restricted} were read from the separate offers collection for these SKUs only.`, tech: `${term('projection', 'server-side shaping')} · offers keyed by {accountId, sku}` }
    : { title: `Shaped the response for ${a.persona.label}`, plain: `The role “${a.persona.roleLabel}” is not entitled: ${restricted} are not in the response at all — not hidden in the browser, never sent.`, tech: `${term('projection', 'projection')} of public fields only` };
}

const ROUTES = {
  identifier: (q) => ({ title: 'Recognised an item number', plain: `“${q}” matches the SKU / item-number pattern, so relevance ranking is skipped.` }),
  keyword: (q) => ({ title: 'Short keyword query → keyword search', plain: `${contentWords(q).length} content word(s): treated as keywords.` }),
  browse: () => ({ title: 'No query → browse', plain: 'Lists products of the selected category, sorted by title.' }),
  hybrid: (q) => ({ title: 'Descriptive query → hybrid search', plain: `${contentWords(q).length} content words read like a description, so keywords and meaning are combined.` }),
  answer: () => ({ title: 'Looks like a question → grounded answer', plain: 'It ends in “?” or starts with a question word.' }),
  fallback: (q) => ({ title: 'Keyword search found nothing → closest by meaning', plain: `No product contains “${q}”. Instead of an empty page, the app shows the nearest matches by meaning and says so.` }),
};

function hybridSteps(d, r) {
  const steps = [];
  const parts = [`${term('vectorSearch', 'meaning')} (vector search on the whole sentence)`, `${term('lexical', 'keywords')} on just the content words ${code(d.lexicalQuery || '')}`];
  if (d.intents?.length) parts.push(`attributes recognised in your words (${d.intents.map((i) => esc(i.value)).join(', ')})`);
  steps.push({ title: `Ran ${parts.length} searches in parallel`, plain: `Looked for ${parts.join(', ')}.`, tech: esc(d.executedBy || '') });
  const plan = planStep(d.vector?.plan || r.debug?.plan || d.plan);
  if (plan) steps.push(plan);
  const w = d.weights || {};
  steps.push({ title: 'Merged the ranked lists', plain: `Products ranked high in several lists rise to the top. Weights: meaning ${w.vector ?? 1}, keywords ${w.keyword ?? 1}${d.intents?.length ? `, attributes ${w.attributes ?? 1}` : ''}.`,
    tech: `${term('rrf', 'reciprocal rank fusion')}: score = Σ weight ÷ (60 + rank) · ${d.roundTrips === 1 ? 'one $rankFusion round trip' : `${d.roundTrips} queries fused in app code`}` });
  const top = r.items?.[0];
  if (top?.retrievedVia) steps.push({ title: `Top result found by ${top.retrievedVia.join(' + ')}`, plain: `“${top.title || top.name}”${top.retrievedVia.length > 1 ? ' appeared in more than one list, which is why it ranks first.' : '.'}`, muted: true });
  return steps;
}

export function explainSteps(r, mode, profile) {
  const steps = [];
  const q = r.query || '';
  const d = r.debug || {};
  if (r.strategy && ROUTES[r.strategy.id]) steps.push({ ...ROUTES[r.strategy.id](q), tech: `router · ${esc(r.strategy.label)}`, kind: 'route' });
  if (r.blocked) {
    steps.push({ title: 'Stopped by the content policy', plain: 'This retailer doesn’t allow this kind of question, so no search or LLM call was made.', tech: 'profile.contentPolicy' });
    return steps;
  }
  if (r.kind === 'identifier') {
    steps.push({ title: r.total ? 'Found it by key' : 'No product has this identifier', plain: r.total ? 'An equality lookup returns exactly one product or none: deterministic, no ranking, no guessing.' : 'Nothing is returned rather than a “close” guess: right for reorders.', tech: `indexed find (_id / productId / item number) · ${code(JSON.stringify(d.equivalentAtlasQuery?.find || d.find || {}))}` });
  } else if (r.kind === 'keyword') {
    if (d.merchandising?.pins?.length) {
      steps.push({ title: `Applied ${d.merchandising.pins.length} merchandiser pin(s) for “${q}”`, plain: 'A business user pinned these products for this search. They lead the results, but filters still decide what may appear.', tech: `rule <code>${esc(d.merchandising.rule)}</code> in ${code(d.merchandising.collection)} → constant-score <code>in</code> clause on productId inside $search` });
    }
    if (q) {
      steps.push({ title: 'Looked up your words in the search index', plain: 'Name matches weigh more than brand or description matches; synonyms, an exact-phrase bonus and 1-typo tolerance are included.', tech: `${term('inverted', '$search')} compound.should: weighted text, phrase, ${term('fuzzy', 'fuzzy')}, ${term('autocomplete', 'autocomplete')}` });
    }
    steps.push({ title: 'Filtered, counted and built the facets in the same query', plain: 'Any category or facet you pick is a filter: it decides which products appear; scoring only decides their order. Facet counts and the total came back with the page.', tech: `${term('filterVsScore', 'compound.filter')} (equals on token fields) · ${term('facet', 'facet collector')} · ${d.roundTrips || 1} round trip(s)` });
    if (r.familyTotal) steps.push({ title: `Grouped SKUs into ${r.familyTotal} product${r.familyTotal === 1 ? '' : 's'}`, plain: 'Search runs on a product-family collection, so pack sizes and manufacturers of one product share one card.', tech: `${term('family', 'product_families')} (derived, computed pattern)` });
  } else if (r.kind === 'semantic') {
    steps.push({ title: 'Turned your description into a vector', plain: 'The same model that embedded every product embedded your words.', tech: `${term('embedding', 'embedding')} · ${esc(d.embeddedWith || '')}` });
    const fa = Object.entries(r.filtersApplied || {}).filter(([, v]) => v && (!Array.isArray(v) || v.length));
    steps.push({ title: fa.length ? 'Searched only within your filters' : 'Searched the whole catalog', plain: fa.length ? `Pre-filter: ${fa.map(([k, v]) => `${k} = ${[].concat(v).join(' / ')}`).join(', ')}.` : 'No pre-filter: every active product is eligible.', tech: `${term('preFilter', 'pre-filter')} inside $vectorSearch` });
    const p = planStep(d.plan);
    if (p) steps.push(p);
    const rr = rerankStep(d.rerank);
    if (rr) steps.push(rr);
    const top = r.items?.[0]?.why;
    if (top) steps.push({ title: `Top similarity ${top.similarity.toFixed(2)}`, plain: top.matchedTerms?.length ? `Shares the words ${top.matchedTerms.join(', ')} — but the match is about meaning, not those words.` : 'It shares none of your words: a pure meaning match.', tech: term('cosine', 'cosine similarity (0–1)'), muted: true });
  } else if (r.kind === 'hybrid') {
    steps.push(...hybridSteps(d, r));
    const rr = rerankStep(d.rerank);
    if (rr) steps.push(rr);
  } else if (r.kind === 'rag') {
    steps.push({ title: 'Passed the content-policy check', plain: 'The question is about product characteristics, so it may be answered.', tech: 'profile.contentPolicy' });
    if (d.retrieval) steps.push(...hybridSteps(d.retrieval, r));
    const rr = rerankStep(d.retrieval?.rerank);
    if (rr) steps.push(rr);
    if (r.generation) {
      steps.push({ title: r.generation.simulated ? 'Wrote a template answer (no LLM configured)' : `Generated the answer with ${r.generation.provider}`,
        plain: `Only the ${r.items?.length || 0} retrieved product excerpts (public fields, no prices or stock) were in the prompt.`, tech: `${term('rag', 'RAG')} · retrieval ${r.timings?.retrievalMs} ms · generation ${r.timings?.generationMs} ms` });
      steps.push({ title: `Checked the citations: ${r.citations?.length || 0} supported${r.unsupportedCitations?.length ? `, ${r.unsupportedCitations.length} not` : ''}`, plain: 'Every SKU in the answer must be one that was retrieved; anything else is flagged ⚠.', tech: term('grounded', 'grounding check') });
    }
  } else if (r.kind === 'voyage' && q) {
    steps.push({ title: `One vector search returned ${r.total} candidates`, plain: 'More than are shown, so the reranker has something to choose from.', tech: `$vectorSearch · ${r.timings?.vectorSearchMs} ms` });
    const moved = (r.reranked || []).map((x) => ({ x, up: x.vectorRank - x.rank })).sort((a, b) => b.up - a.up)[0];
    if (moved?.up > 0) steps.push({ title: `Biggest move: “${moved.x.title || moved.x.name}” ▲${moved.up}`, plain: `Was #${moved.x.vectorRank} by similarity, #${moved.x.rank} after the reranker read the query and the product together.`, tech: `${term('rerank', 'rerank')} · ${r.timings?.rerankMs} ms` });
    else if (r.reranked?.length) steps.push({ title: 'The reranker agreed with the vector order', plain: 'No rank changes for this query: the embedding already captured what matters.', muted: true });
  }
  const a = accessStep(r, profile);
  if (a) steps.push(a);
  return steps;
}

export function explainHtml(r, mode, profile, open) {
  const steps = explainSteps(r, mode, profile);
  if (!steps.length) return '';
  const total = r.ms ?? (r.timings ? (r.timings.retrievalMs || 0) + (r.timings.generationMs || 0) || r.timings.vectorSearchMs : undefined);
  return `<details class="explain" ${open ? 'open' : ''}>
    <summary><span class="lesson-tag alt">What just happened</span> ${steps.length} steps${total !== undefined ? ` · ${total} ms` : ''}</summary>
    <ol class="steps">${steps.map((s) => `<li class="${s.muted ? 'muted-step' : ''}"><strong>${esc(s.title)}</strong><p>${s.plain}</p>${s.tech ? `<p class="tech-line">${s.tech}</p>` : ''}</li>`).join('')}</ol>
    <p class="tiny muted">The exact pipeline is under <button type="button" class="link tiny" data-hood>Under the hood → Last query</button>.</p>
  </details>`;
}

/* ------------------------------ under the hood ------------------------------ */
export const HOOD_NOTES = {
  'Last query': 'The exact MongoDB query or aggregation pipeline behind the results on screen. In mock mode it is the pipeline that would run on Atlas.',
  'Product document': 'One document per SKU. Core fields are the same for every product; `attributes` differs by category, so new attributes need no migration. Prices and stock are not here: they live in separate collections.',
  'Embedding input text': 'The public text that was turned into this product’s vector. Prices and stock are deliberately left out, so they can never influence or leak through similarity.',
  'Atlas Search index': 'Which fields are searchable as text, which support autocomplete, and which are exact-match (token) fields for filters and facets. Generated from the retailer profile.',
  'Vector Search index': 'Where the vectors are (or, with autoEmbed, which text Atlas embeds), how many dimensions, the similarity function, and which fields can be used as pre-filters.',
  'Schema validator': 'Rules the database enforces on every write ($jsonSchema): required fields per category and types. A bad record is rejected even if application code is wrong.',
  'Engine status': 'Which engines are live or simulated, collection statistics and how vectors are stored.',
};

/* ------------------------------ cart & checkout ------------------------------ */
export function cartLessonHtml(open, holdMinutes) {
  return `<details class="lesson" ${open ? 'open' : ''} data-lesson="cart">
    <summary><span class="lesson-tag">Lesson</span> A cart that can't oversell</summary>
    <div class="lesson-grid">
      <section><h4>The problem</h4><p>Two shoppers want the last unit. If “add to cart” only remembers the item, both reach checkout and one is disappointed. If it sells the item, abandoned carts lock stock away for ever.</p>
        <h4>Takeaway</h4><p class="takeaway">Hold on add, sell on checkout, release on expiry — each step one atomic write.</p></section>
      <section><h4>How it works</h4><ol>
        <li><strong>Add</strong>: one ${term('transaction', 'transaction')} reserves the units (${term('conditional', 'only if ATP still covers them')}), writes a ${term('hold', 'hold')} that expires in ${holdMinutes} min, takes a pickup slot if needed, and pushes the line into the cart (${term('boundedArray', 'a bounded array')}).</li>
        <li><strong>Change quantity</strong>: stock, hold and slot move by the difference, together.</li>
        <li><strong>Remove</strong>: the units go back at once, marked so the expiry path can't return them twice (${term('idempotent', 'idempotent')}).</li>
        <li><strong>Walk away</strong>: a ${term('ttl', 'TTL index')} deletes the hold; a ${term('changeStream', 'change stream')} returns the units.</li>
        <li><strong>${term('checkout', 'Checkout')}</strong>: every hold must still be valid; held units become sales, the order is written, the cart deleted — all or nothing.</li>
      </ol></section>
      <section><h4>Try this</h4><ul class="try">
        <li>Add a product, then open its page: <span class="muted tiny">Notice: ATP dropped, “Reserved” went up, a hold is listed.</span></li>
        <li>Press + on a line beyond what's left: <span class="muted tiny">Notice: refused, nothing changed.</span></li>
        <li>“Let holds expire now”, then check out: <span class="muted tiny">Notice: refused, no order, other lines untouched.</span></li>
        <li>Check out: <span class="muted tiny">Notice: On hand drops, Reserved returns, the cart is gone.</span></li></ul>
        <h4>MongoDB features</h4><p>${['multi-document transaction', 'conditional update', 'TTL index', 'change stream + pre-images', '$jsonSchema maxItems'].map((f) => `<span class="pill tech">${esc(f)}</span>`).join(' ')}</p></section>
    </div></details>`;
}

export const CART_LESSONS = {
  add: (ok) => ok
    ? `One ${term('transaction', 'transaction')}: the units were ${term('conditional', 'reserved only because ATP still covered them')}, a ${term('hold', 'hold')} was written with an expiry, and the line was pushed into your cart document. Nothing is sold yet: on hand is unchanged.`
    : `Refused, and nothing changed: the stock, the hold, the slot and the cart are written together or not at all.`,
  update: (ok) => ok
    ? `Stock, the hold (and a pickup slot) moved by the difference in one transaction; the hold's timer restarted.`
    : `Refused, and nothing changed: there weren't enough units left to hold the extra quantity.`,
  remove: (released) => released
    ? `The units went back immediately. A release marker keyed by the hold was written in the same transaction, so when the change stream later sees the deleted hold it does nothing — ${term('idempotent', 'exactly once')}.`
    : `Its hold had already expired and the change stream had given the units back, so only the cart line was removed.`,
  checkout: (ok) => ok
    ? `One transaction for the whole cart: each hold was checked, its units left the shelf and the reservation together (on hand −qty, reserved −qty, so ATP didn't move), the order was inserted and the cart deleted.`
    : `Refused, and nothing changed: no order, no stock movement, the other lines are still held. A transaction is all or nothing.`,
};

/* ------------------------ available to promise (ATP) ------------------------ */
export function atpFormula(breakdown, homeId) {
  const online = breakdown.filter((x) => x.onlineEnabled);
  const b = breakdown.find((x) => x.locationId === homeId)
    || online.reduce((best, x) => (!best || x.atp > best.atp ? x : best), null) || breakdown[0];
  if (!b) return '';
  const calc = b.onlineEnabled
    ? `${b.onHand} on hand − ${b.reserved} reserved − ${b.safetyStock} safety stock = <strong>${b.atp} available to promise</strong>`
    : `${b.onHand} on the shelf, but not selling online yet → <strong>promises 0</strong>`;
  return `<p class="atp-read small"><strong>Read it:</strong> ${esc(b.name)}: ${calc}. ${term('atp', 'What is ATP?')}</p>`;
}

export const ATP_LESSONS = {
  reserve: (slots, ok) => ok
    ? `One ${term('conditional', 'conditional update')}: “add 1 to reserved only if ATP ≥ 1”. It succeeds completely or not at all. A hold that expires in 15 min was written in the same ${term('transaction', 'transaction')}${slots ? ', together with one of today’s pickup slots' : ''}.`
    : `Refused, and nothing changed: the ${term('conditional', 'condition')} no longer held${slots ? ' or today’s pickup slots are full. Stock and slot are taken in one transaction, so a refused slot leaves the stock untouched' : ''}.`,
  sale: (slots, ok, wins, warehouse) => `${warehouse ? 'An order from another channel (phone, EDI) shipping from this DC' : 'A sale at the till'} recomputes ATP from the stored numbers. It may use ${term('safety', 'safety stock')}; an online reservation can’t. Only the inventory document changed — no search re-indexing.`,
  race: (slots, ok, wins) => wins === 1
    ? `Both shoppers sent the same ${term('conditional', 'conditional update')} at the same moment. MongoDB checks the condition and applies the change atomically on the document, so exactly one wins. No locks, no oversell.`
    : `Neither shopper got the units${slots ? ' — this store’s daily pickup slots can’t take that many units. Try a location without a Slots limit, or Reset this SKU, which also clears today’s slots' : ''}. A refused ${term('conditional', 'conditional update')} changes nothing, so stock can’t go negative.`,
  expire: () => `The ${term('ttl', 'TTL index')} deletes expired holds (about once a minute). A ${term('changeStream', 'change stream')} receives each deletion with its ${term('preImage', 'pre-image')} and gives the units back — ${term('idempotent', 'exactly once')}. Click Refresh in a minute.`,
};
