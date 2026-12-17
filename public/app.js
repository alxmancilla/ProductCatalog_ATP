import { lessonHtml, explainHtml, glossaryHtml, term, atpFormula, ATP_LESSONS, HOOD_NOTES, cartLessonHtml, CART_LESSONS } from './learn.js';

const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const state = {
  profile: null, status: null, persona: 'public', mode: 'smart', presenter: false, rerank: {},
  q: '', category: '', filters: {}, page: 1, last: null, lastSku: null, lastFamily: null, categories: [],
  explain: localStorage.getItem('explain') !== 'off', lessonClosed: new Set(), explainOpen: true, cartMessage: null,
};

// Guest checkout: the cart belongs to this browser (a random token), like a guest cart cookie.
function cartToken() {
  const k = 'cartToken';
  let t = localStorage.getItem(k);
  if (!/^[0-9a-f]{32}$/.test(t || '')) { t = crypto.randomUUID().replace(/-/g, ''); localStorage.setItem(k, t); }
  return t;
}
const headers = () => ({ 'x-demo-persona': state.persona, 'x-cart-token': cartToken() });

async function api(path, params = {}) {
  const u = new URL(path, location.origin);
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) v.forEach((x) => u.searchParams.append(k, x));
    else if (v !== undefined && v !== '' && v !== null) u.searchParams.set(k, v);
  }
  const res = await fetch(u, { headers: headers() });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || body.error || `Request failed (${res.status})`);
  return body;
}
const filterParams = () => Object.fromEntries(Object.entries(state.filters).map(([k, v]) => [`f.${k}`, v]));
const catOf = (id) => state.profile.categories.find((c) => c.id === id);
const catLabel = (id) => catOf(id)?.label || id;
const restrictedLabels = () => state.profile.visibility.restrictedFields.map((f) => f.label).join(', ');
const persona = () => state.profile.personas.find((p) => p.id === state.persona);
const isAccount = () => !!persona()?.accountFields;
const hasCart = () => !!state.status?.cart?.enabled;
const canBuy = () => hasCart() && (isAccount() || !!state.profile.ordering?.guestCheckout);

function fmt(value, format, currency) {
  if (value === undefined || value === null) return '—';
  if (format === 'currency') return new Intl.NumberFormat(undefined, { style: 'currency', currency: currency || state.profile.catalog.currency }).format(value);
  if (format === 'datetime') return new Date(value).toLocaleString();
  if (format === 'date') return new Date(value).toLocaleDateString();
  return String(value);
}

/* --------------------------- placeholder imagery --------------------------- */
const ICONS = {
  tablet: '<ellipse cx="40" cy="40" rx="22" ry="13" transform="rotate(-30 40 40)"/><line x1="29" y1="47" x2="51" y2="33" stroke="#fff" stroke-width="2"/>',
  box: '<rect x="20" y="22" width="40" height="36" rx="3"/><rect x="26" y="30" width="28" height="8" fill="#fff" opacity=".7"/>',
  vial: '<rect x="32" y="16" width="16" height="8" rx="2"/><rect x="29" y="24" width="22" height="40" rx="4"/><rect x="29" y="44" width="22" height="20" fill="#fff" opacity=".45"/>',
  tube: '<path d="M26 18h28l-4 40H30z"/><rect x="34" y="58" width="12" height="8" rx="2"/>',
  syringe: '<rect x="18" y="34" width="36" height="12" rx="2"/><rect x="54" y="38" width="12" height="4"/><rect x="10" y="30" width="8" height="20" rx="2"/><line x1="66" y1="40" x2="74" y2="40" stroke-width="2"/>',
  tent: '<path d="M14 60 40 18 66 60z"/><path d="M40 60 40 34 50 60z" fill="#fff" opacity=".6"/>',
  boot: '<path d="M26 18h16v26l20 8v10H22z"/>',
  pack: '<rect x="24" y="20" width="32" height="42" rx="8"/><rect x="30" y="34" width="20" height="12" rx="3" fill="#fff" opacity=".6"/>',
  bag: '<rect x="18" y="26" width="44" height="30" rx="15"/><line x1="30" y1="30" x2="30" y2="52" stroke="#fff" stroke-width="2"/>',
  jacket: '<path d="M30 16h20l14 10-6 10-6-4v30H28V32l-6 4-6-10z"/><line x1="40" y1="20" x2="40" y2="62" stroke="#fff" stroke-width="2"/>',
  stove: '<rect x="22" y="44" width="36" height="16" rx="3"/><path d="M40 22c6 6 6 12 0 18-6-6-6-12 0-18z"/>',
  drop: '<path d="M40 14C50 30 58 40 58 50a18 18 0 0 1-36 0c0-10 8-20 18-36z"/>',
  lamp: '<rect x="16" y="34" width="48" height="8" rx="4"/><circle cx="40" cy="38" r="10"/><circle cx="40" cy="38" r="5" fill="#fff" opacity=".7"/>',
};
function productImage(category, size = 'sm') {
  const c = catOf(category);
  const icon = ICONS[c?.icon] || ICONS.box;
  return `<div class="pimg ${size}" role="img" aria-label="${esc(c?.label || 'Product')} placeholder image">
    <svg viewBox="0 0 80 80" aria-hidden="true"><g fill="currentColor" stroke="currentColor">${icon}</g></svg><span>Image placeholder</span></div>`;
}

/* -------------------------------- favorites -------------------------------- */
const favKey = () => `favorites:${state.profile.id}:${state.persona}`;
const favorites = () => new Set(JSON.parse(localStorage.getItem(favKey()) || '[]'));
function toggleFavorite(productId) {
  const f = favorites();
  f.has(productId) ? f.delete(productId) : f.add(productId);
  localStorage.setItem(favKey(), JSON.stringify([...f]));
}

/* ---------------------------------- boot ---------------------------------- */
async function boot() {
  try {
    [state.profile, state.status] = await Promise.all([api('/api/profile'), api('/api/status')]);
  } catch (e) { $('#results').innerHTML = errorBox(`Could not load the demo: ${e.message}`); return; }
  const p = state.profile;
  document.title = `${p.retailer.name} · Catalog & Discovery Demo`;
  $('#retailerName').textContent = p.retailer.name;
  $('#tagline').textContent = p.retailer.tagline;
  $('#disclaimer').textContent = p.retailer.disclaimer;
  const sim = state.status.mode !== 'atlas';
  $('#searchBadge').className = `badge ${sim ? 'sim' : 'live'}`;
  $('#searchBadge').textContent = sim ? 'Demo data · simulated Atlas (mock mode)' : 'Live on MongoDB Atlas';
  $('#vectorBadge').className = `badge ${state.status.embedder.simulated || sim ? 'sim' : 'live'}`;
  $('#vectorBadge').textContent = `Semantic: ${state.status.vectorLabel}${state.status.reranker ? ` · reranked by ${state.status.reranker.label}` : ''}`;
  if (state.status.embeddingCheck && !state.status.embeddingCheck.ok) $('#vectorBadge').title = `Embedding mismatch: ${state.status.embeddingCheck.reason}`;
  $('#ragBadge').className = `badge ${state.status.ragSimulated ? 'sim' : 'live'}`;
  $('#ragBadge').textContent = state.status.ragLabel;
  $('#tabAsk').hidden = !p.rag?.enabled;
  $('#reorderLabel').textContent = p.reorder?.label || 'Reorder list';
  $('#cartLabel').textContent = p.ordering?.cartLabel || 'Cart';
  if (state.status.authMode === 'oidc') {
    // The server ignores the demo persona header; this UI has no sign-in flow, so it shows public content.
    $('#personaBox').innerHTML = `<span class="tag">Sign-in required for prices · ${esc(state.status.authLabel)}</span>`;
  } else {
    $('#personaSelect').innerHTML = p.personas.map((x) => `<option value="${esc(x.id)}">${esc(x.label)} — ${esc(x.roleLabel)}</option>`).join('');
    $('#personaSelect').addEventListener('change', (e) => {
      state.persona = e.target.value;
      updateAccountUi();
      run();
      if ($('#detail').open && state.lastFamily) openFamily(state.lastFamily, state.lastSku);
    });
  }
  $('#presenterToggle').addEventListener('change', (e) => setPresenter(e.target.checked));
  $('#explainToggle').checked = state.explain;
  $('#explainToggle').addEventListener('change', (e) => {
    state.explain = e.target.checked;
    localStorage.setItem('explain', state.explain ? 'on' : 'off');
    renderLesson();
    if (state.last) renderResults(state.last);
  });
  $('#glossaryBtn').addEventListener('click', () => openGlossary());
  $('#merchBtn').addEventListener('click', () => openMerch());
  // Clicking a dotted-underlined term opens its glossary entry (hover shows it as a tooltip).
  document.addEventListener('click', (e) => { const t = e.target.closest('[data-term]'); if (t) openGlossary(t.dataset.term); });
  document.addEventListener('keydown', (e) => { const t = e.target.closest?.('[data-term]'); if (t && e.key === 'Enter') openGlossary(t.dataset.term); });
  state.rerank = { ...(state.status?.reranker?.defaults || {}) };
  $('#rerankModel').textContent = state.status?.reranker ? `(${state.status.reranker.id.replace(/^voyage:/, '')})` : '';
  $('#rerankToggle').addEventListener('change', (e) => { state.rerank[state.mode] = e.target.checked; if (state.q && RERANK_MODES.includes(state.mode)) run(); });
  $('#tabSmart').addEventListener('click', () => setMode('smart'));
  $('#tabKeyword').addEventListener('click', () => setMode('keyword'));
  $('#tabSemantic').addEventListener('click', () => setMode('semantic'));
  $('#tabVoyage').addEventListener('click', () => setMode('voyage'));
  $('#tabAsk').addEventListener('click', () => setMode('ask'));
  $('#searchForm').addEventListener('submit', (e) => { e.preventDefault(); hideAc(); state.q = $('#q').value.trim(); state.page = 1; run(); });
  $('#clearFilters').addEventListener('click', () => { state.filters = {}; state.page = 1; run(); });
  $('#hoodBtn').addEventListener('click', () => openHood());
  $('#reorderBtn').addEventListener('click', () => openReorder());
  $('#cartBtn').addEventListener('click', () => openCart());
  $('#quickBtn').addEventListener('click', () => openQuick());
  $('#quickLabel').textContent = p.ordering?.quickOrder?.label || 'Quick order';
  document.addEventListener('click', (e) => { if (e.target.matches('[data-close]')) e.target.closest('dialog').close(); });
  setupAutocomplete();
  updateAccountUi();
  setMode('smart', false);
  await loadCategories();
  run();
}

function updateAccountUi() {
  $('#reorderBtn').hidden = !(isAccount() && state.profile.reorder);
  $('#cartBtn').hidden = !canBuy();
  $('#quickBtn').hidden = !(canBuy() && state.profile.ordering?.quickOrder?.enabled);
  refreshCartCount();
}

const RERANK_MODES = ['smart', 'semantic', 'ask'];
// Only shown where it has an effect: presenter mode, a configured reranker, and a reranked tab.
function updateRerankSwitch() {
  $('#rerankSwitch').hidden = !state.presenter || !state.status?.reranker || !RERANK_MODES.includes(state.mode);
  $('#rerankToggle').checked = !!state.rerank[state.mode];
}

function setPresenter(on) {
  state.presenter = on;
  document.body.classList.toggle('presenter-on', on);
  $('#modeTabs').hidden = !on;
  $('#vectorBadge').hidden = !on;
  $('#ragBadge').hidden = !on || !state.profile.rag?.enabled;
  $('#hoodBtn').hidden = !on;
  $('#explainSwitch').hidden = !on;
  $('#glossaryBtn').hidden = !on;
  $('#merchBtn').hidden = !on || !state.status?.merchandising?.enabled;
  updateRerankSwitch();
  renderLesson();
  if (!on && state.mode !== 'smart') setMode('smart');
  else if (state.last) renderResults(state.last);
}

function setMode(mode, rerun = true) {
  state.mode = mode;
  updateRerankSwitch();
  for (const [id, m] of [['#tabSmart', 'smart'], ['#tabKeyword', 'keyword'], ['#tabSemantic', 'semantic'], ['#tabVoyage', 'voyage'], ['#tabAsk', 'ask']]) $(id).setAttribute('aria-selected', mode === m);
  const ex = state.profile.discoveryExamples;
  const ext = state.profile.sourceOfRecord?.externalId;
  $('#q').placeholder = {
    smart: `Search products, describe what you need, ask a question — or enter a SKU${ext ? ` / ${ext.label}` : ''} (e.g. ${ex.sku[0]})`,
    keyword: `Keyword search: name, ingredient, brand, manufacturer… or an exact SKU like ${ex.sku[0]}`,
    semantic: 'Describe product characteristics, e.g. packaging, presentation, handling…',
    voyage: 'Describe what you need — compare Voyage AI embedding order with rerank order',
    ask: 'Ask a question about product characteristics — answered only from catalog content, with SKU citations',
  }[mode];
  const chips = {
    smart: [ex.keyword[0], ex.keyword[1], ex.semantic[0]?.query, state.profile.rag?.exampleQuestions?.[2], ex.sku[0]].filter(Boolean),
    keyword: [...ex.keyword, ...ex.sku],
    semantic: ex.semantic.map((s) => s.query),
    voyage: ex.semantic.map((s) => s.query),
    ask: state.profile.rag?.exampleQuestions || [],
  }[mode];
  $('#examples').innerHTML = `<span class="muted">Try:</span> ` + chips.map((c) => `<button type="button" class="chip" data-q="${esc(c)}">${esc(c)}</button>`).join('');
  $('#examples').querySelectorAll('.chip').forEach((b) => b.addEventListener('click', () => { $('#q').value = b.dataset.q; state.q = b.dataset.q; state.page = 1; run(); }));
  renderLesson();
  if (rerun) { state.q = $('#q').value.trim(); run(); }
}

/* ------------------------------ didactic layer ------------------------------ */
const explaining = () => state.presenter && state.explain;

function renderLesson() {
  const box = $('#lesson');
  if (!explaining()) { box.innerHTML = ''; return; }
  box.innerHTML = lessonHtml(state.mode, state.profile, !state.lessonClosed.has(state.mode));
  const d = box.querySelector('details');
  d?.addEventListener('toggle', () => { d.open ? state.lessonClosed.delete(state.mode) : state.lessonClosed.add(state.mode); });
  box.querySelectorAll('[data-q]').forEach((b) => b.addEventListener('click', () => { $('#q').value = b.dataset.q; state.q = b.dataset.q; state.page = 1; run(); }));
}

function renderExplain(r) {
  const box = $('#explain');
  if (!explaining() || (!r.query && !state.q && r.kind !== 'keyword')) { box.innerHTML = ''; return; }
  box.innerHTML = explainHtml(r, state.mode, state.profile, state.explainOpen);
  const d = box.querySelector('details');
  d?.addEventListener('toggle', () => { state.explainOpen = d.open; });
  box.querySelector('[data-hood]')?.addEventListener('click', () => openHood(undefined, 'Last query'));
}

function openGlossary(key) {
  $('#glossaryBody').innerHTML = glossaryHtml();
  const dlg = $('#glossary');
  if (!dlg.open) dlg.showModal();
  const el = key && document.getElementById(`g-${key}`);
  if (el) { el.classList.add('hl'); el.scrollIntoView({ block: 'center' }); }
}

async function loadCategories() {
  try {
    const r = await api('/api/categories');
    state.categories = r.items;
  } catch { state.categories = state.profile.categories.map((c) => ({ ...c, count: null })); }
  renderCategories();
}
function renderCategories() {
  const all = state.categories.reduce((s, c) => s + (c.count || 0), 0);
  const item = (id, label, count) => `<li><button type="button" class="cat ${state.category === id ? 'active' : ''}" data-cat="${esc(id)}" aria-pressed="${state.category === id}">
    <span>${esc(label)}</span><span class="count">${count ?? ''}</span></button></li>`;
  $('#categoryList').innerHTML = item('', 'All products', all) + state.categories.map((c) => item(c.id, c.label, c.count)).join('');
  $('#categoryList').querySelectorAll('.cat').forEach((b) => b.addEventListener('click', () => { state.category = b.dataset.cat; state.filters = {}; state.page = 1; renderCategories(); run(); }));
}

/* --------------------------------- search --------------------------------- */
let runId = 0;
async function run() {
  const id = ++runId;
  $('#results').setAttribute('aria-busy', 'true');
  $('#results').innerHTML = Array.from({ length: 6 }, () => '<div class="card skeleton" aria-hidden="true"></div>').join('');
  for (const s of ['#notice', '#pager', '#suggestions', '#explain']) $(s).innerHTML = '';
  $('#answer').innerHTML = state.q && (state.mode === 'ask' || (state.mode === 'smart' && /\?\s*$/.test(state.q))) ? '<div class="answer"><p class="muted">Finding catalog content and preparing an answer…</p></div>' : '';
  try {
    const params = { q: state.q, category: state.category, page: state.page, ...filterParams() };
    let r;
    const rr = state.status?.reranker ? { rerank: state.rerank[state.mode] ? '1' : '0' } : {};
    if (state.mode === 'smart') r = await api('/api/find', { ...params, ...rr });
    else if (state.mode === 'voyage') {
      const [x, browse] = await Promise.all([api('/api/voyage', params), api('/api/search', { category: state.category, ...filterParams() })]);
      r = { ...x, facets: browse.facets };
    }
    else if ((state.mode === 'semantic' || state.mode === 'ask') && state.q) {
      const [x, browse] = await Promise.all([api(state.mode === 'ask' ? '/api/ask' : '/api/semantic', { ...params, ...rr }), api('/api/search', { category: state.category, ...filterParams() })]);
      r = { ...x, facets: browse.facets };
    } else r = await api('/api/search', params);
    if (id !== runId) return;
    state.last = r;
    renderAccess(r.access);
    renderFacets(r.kind === 'identifier' ? [] : r.facets || []);
    renderResults(r);
  } catch (e) {
    if (id !== runId) return;
    $('#answer').innerHTML = '';
    $('#results').innerHTML = errorBox(e.message);
  } finally { if (id === runId) $('#results').setAttribute('aria-busy', 'false'); }
}

function renderAccess(access) {
  if (!access) return;
  $('#accessBanner').className = `banner ${access.restrictedFieldsVisible ? 'ok' : 'locked'}`;
  $('#accessBanner').innerHTML = access.restrictedFieldsVisible
    ? `Signed in as <strong>${esc(access.persona.label)}</strong> (${esc(access.persona.roleLabel)}) — your prices and availability are shown.`
    : `<strong>${esc(access.persona.label)}</strong> — ${esc(restrictedLabels())} are shown to verified accounts only.`;
}

function renderFacets(facets) {
  const vf = new Set(state.profile.vectorFilterFields);
  const semantic = ['semantic', 'voyage'].includes(state.mode) && state.q;
  const html = facets.filter((f) => f.key !== 'category' && f.buckets.length).map((f) => {
    const disabled = semantic && !vf.has(f.path);
    return `<fieldset class="facet" ${disabled ? 'disabled' : ''}><legend>${esc(f.label)}${disabled ? ' <small class="muted">(not a vector pre-filter)</small>' : ''}</legend>
      ${f.buckets.slice(0, 10).map((b) => {
        const checked = state.filters[f.path]?.includes(b.value);
        return `<label class="facet-opt"><input type="checkbox" data-path="${esc(f.path)}" value="${esc(b.value)}" ${checked ? 'checked' : ''}/> <span>${esc(b.value)}</span><span class="count">${b.count}</span></label>`;
      }).join('')}</fieldset>`;
  }).join('');
  $('#facets').innerHTML = html || '<p class="muted small">Choose a category to see filters for that product type.</p>';
  $('#facets').querySelectorAll('input[type=checkbox]').forEach((cb) => cb.addEventListener('change', () => {
    const { path } = cb.dataset; const cur = new Set(state.filters[path] || []);
    cb.checked ? cur.add(cb.value) : cur.delete(cb.value);
    if (cur.size) state.filters[path] = [...cur]; else delete state.filters[path];
    state.page = 1; run();
  }));
}

function activeFilterChips() {
  const chips = [];
  if (state.category) chips.push({ label: `Category: ${catLabel(state.category)}`, path: 'category' });
  for (const [p, vals] of Object.entries(state.filters)) for (const v of vals) chips.push({ label: v, path: p, value: v });
  return chips.map((c) => `<button type="button" class="pill removable" data-rm-path="${esc(c.path)}" data-rm-value="${esc(c.value ?? '')}" aria-label="Remove filter ${esc(c.label)}">${esc(c.label)} ✕</button>`).join('');
}

function bindRemovableChips(root) {
  root.querySelectorAll('[data-rm-path]').forEach((b) => b.addEventListener('click', () => {
    const { rmPath, rmValue } = b.dataset;
    if (rmPath === 'category') { state.category = ''; renderCategories(); }
    else {
      state.filters[rmPath] = (state.filters[rmPath] || []).filter((v) => v !== rmValue);
      if (!state.filters[rmPath].length) delete state.filters[rmPath];
    }
    state.page = 1; run();
  }));
}

function renderSuggestions(r) {
  const s = r.suggestions || [];
  const relax = r.relaxFilters || [];
  if (!s.length && !relax.length) return;
  $('#suggestions').innerHTML = `${s.length ? `<span class="muted small">Narrow down:</span> ${s.map((x, i) => `<button type="button" class="chip suggest" data-i="${i}" title="${esc(x.reason)}">+ ${esc(x.facetLabel)}: ${esc(x.label)} <span class="count">${x.count}</span></button>`).join('')}` : ''}
    ${relax.length ? `<span class="muted small">Or remove:</span> ${relax.map((x) => x.values.map((v) => `<button type="button" class="chip" data-rm-path="${esc(x.path)}" data-rm-value="${esc(v)}">✕ ${esc(v)}</button>`).join('')).join('')}` : ''}`;
  $('#suggestions').querySelectorAll('.suggest').forEach((b) => b.addEventListener('click', () => {
    const x = s[Number(b.dataset.i)];
    if (x.path === 'category') { state.category = x.value; state.filters = {}; renderCategories(); }
    else state.filters[x.path] = [...new Set([...(state.filters[x.path] || []), x.value])];
    state.page = 1; run();
  }));
  bindRemovableChips($('#suggestions'));
}

const PICKUP_PATH = 'availability.pickupStores';
const homeStoreName = () => state.profile.fulfillment?.locations?.find((l) => l.id === persona()?.homeStore)?.name;
// One click to "available for pickup at my store": the same filter as the "Pickup today at" facet.
function pickupChip() {
  const name = hasAtp() && homeStoreName();
  if (!name || state.filters[PICKUP_PATH]?.includes(name) || state.last?.kind === 'identifier') return '';
  return `<button type="button" class="chip" id="pickupChip">📍 Pickup today at ${esc(name)}</button>`;
}

function headerText(r) {
  if (r.kind === 'identifier') return `Exact match for “${esc(r.query)}”`;
  if (r.kind === 'rag') return `Answer for “${esc(r.query || state.q)}”`;
  if (r.kind === 'semantic') return `Closest matches for “${esc(r.query || '')}”`;
  if (r.kind === 'hybrid') return `Results for “${esc(r.query)}”`;
  return state.q ? `Results for “${esc(state.q)}”` : esc(state.category ? catLabel(state.category) : 'All products');
}

function renderResults(r) {
  if (r.kind === 'voyage') return renderVoyage(r);
  const fam = r.familyTotal !== undefined;
  const count = fam
    ? `${r.familyTotal.toLocaleString()}${r.familyTotalIsLowerBound ? '+' : ''} products`
    : `${(r.total ?? 0).toLocaleString()}${r.totalIsLowerBound ? '+' : ''} ${r.kind === 'identifier' ? 'SKU' : 'products'}`;
  const plan = r.debug?.plan || r.debug?.retrieval?.plan;
  const tech = state.presenter
    ? `${r.strategy ? `<span class="pill tech">${esc(r.strategy.label)}</span>` : ''}${plan ? `<span class="pill tech" title="${esc(plan.reason)}">Vector: ${plan.exact ? term('enn', 'exact (ENN)') : `${term('ann', 'ANN')} · ${plan.candidateFactor}×`}</span>` : ''}${r.ms !== undefined ? `<span class="pill tech">${r.ms} ms</span>` : ''}`
    : '';
  $('#resultHeader').innerHTML = `<h2>${headerText(r)}</h2><p class="muted">${count} ${activeFilterChips()} ${pickupChip()} ${tech}</p>`;
  bindRemovableChips($('#resultHeader'));
  $('#pickupChip')?.addEventListener('click', () => { state.filters[PICKUP_PATH] = [homeStoreName()]; state.page = 1; run(); });
  renderSuggestions(r);
  if (r.note) $('#notice').innerHTML = `<div class="notice ${r.blocked ? 'warn' : r.kind === 'identifier' ? 'info' : ['semantic', 'rag', 'hybrid'].includes(r.kind) ? 'caution' : ''}">${esc(r.note)}</div>`;
  renderExplain(r);
  $('#answer').innerHTML = r.kind === 'rag' && r.answer ? renderAnswer(r) : '';
  $('#answer').querySelectorAll('[data-cite]').forEach((b) => b.addEventListener('click', () => openBySku(b.dataset.cite)));
  if (!r.items?.length) {
    $('#results').innerHTML = r.blocked ? '' : `<div class="empty"><h3>No matching products</h3><p>Try fewer words, remove a filter, or describe what you need in your own words.</p></div>`;
    return;
  }
  $('#results').innerHTML = r.items.map(card).join('');
  if (hasAtp()) loadDeliveryBadges(r.items.map((i) => i.sku));
  $('#results').querySelectorAll('[data-open]').forEach((b) => b.addEventListener('click', () => openFamily(b.dataset.open, b.dataset.sku)));
  $('#results').querySelectorAll('[data-pin]').forEach((b) => b.addEventListener('click', () => pinProduct(b.dataset.pin, !b.dataset.pinned)));
  $('#results').querySelectorAll('[data-fav]').forEach((b) => b.addEventListener('click', () => { toggleFavorite(b.dataset.fav); b.setAttribute('aria-pressed', favorites().has(b.dataset.fav)); b.textContent = favorites().has(b.dataset.fav) ? '★' : '☆'; }));
  const totalPages = Math.ceil((fam ? r.familyTotal : r.total) / 24);
  if ((r.kind === 'keyword') && totalPages > 1) {
    $('#pager').innerHTML = `<button type="button" class="link" ${state.page <= 1 ? 'disabled' : ''} data-p="-1">← Previous</button><span>Page ${state.page} of ${totalPages}</span><button type="button" class="link" ${state.page >= totalPages ? 'disabled' : ''} data-p="1">Next →</button>`;
    $('#pager').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => { state.page += Number(b.dataset.p); run(); $('#main').focus(); }));
  }
}

/* ------------------------------ Voyage AI tab ------------------------------ */
function renderVoyage(r) {
  const m = r.models;
  const auto = m.embeddingMode === 'atlas';
  $('#resultHeader').innerHTML = `<h2>${r.query ? `Voyage AI on “${esc(r.query)}”` : 'Voyage AI models in this demo'}</h2>
    <p class="muted">${r.total ? `${r.total} candidates from one $vectorSearch` : ''} ${activeFilterChips()}
    ${r.timings ? `<span class="pill tech">vector ${r.timings.vectorSearchMs} ms</span>${r.timings.rerankMs != null ? `<span class="pill tech">rerank ${r.timings.rerankMs} ms</span>` : ''}` : ''}</p>`;
  bindRemovableChips($('#resultHeader'));
  const box = (title, rows) => `<section class="vcard"><h3>${title}</h3><table class="kv"><tbody>${rows.filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `<tr><th scope="row">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('')}</tbody></table></section>`;
  const e = m.embedding;
  $('#answer').innerHTML = `<div class="vgrid">
    ${box(`1 · Embedding model <span class="badge ${e.simulated ? 'sim' : 'live'}">${e.simulated ? 'simulated' : 'Voyage AI'}</span>`, [
      ['Model', e.model], ['Query model', e.queryModel && e.queryModel !== e.model ? e.queryModel : null], ['Dimensions', e.dims], ['Embedded by', e.embeddedBy]])}
    ${box(`2 · Vector index <span class="badge ${auto ? 'live' : ''}">${auto ? 'autoEmbed' : 'vector'}</span>`, [
      ['Active index', m.vectorIndex.name || '(mock / default)'],
      ['Mode', auto ? 'Automated Embedding — Atlas calls Voyage AI for documents and queries' : 'App-supplied vectors in `embedding`']])}
    ${box(`3 · Reranker <span class="badge ${m.reranker ? 'live' : 'sim'}">${m.reranker ? 'Voyage AI' : 'off'}</span>`, m.reranker
      ? [['Model', m.reranker.model], ['Candidates', `${m.reranker.candidatesFactor}× the results shown, rescored by a cross-encoder`]]
      : [['Status', 'Not configured — set VOYAGE_API_KEY']])}
  </div>
  <details class="vdef"><summary>Vector index definition (${auto ? 'autoEmbed' : 'vector'})</summary><pre>${esc(JSON.stringify(m.vectorIndex.definition, null, 2))}</pre></details>`;
  const list = (title, rows, reranked) => `<section class="vcol"><h3>${title}</h3>${rows.length ? `<ol class="vlist">${rows.map((x) => {
      const move = x.vectorRank - x.rank;
      const delta = !reranked ? '' : move > 0 ? `<span class="up">▲${move}</span>` : move < 0 ? `<span class="down">▼${-move}</span>` : '<span class="muted">＝</span>';
      return `<li><button type="button" class="link" data-open="${esc(x.productId)}" data-sku="${esc(x.sku)}">${esc(x.title || x.name)}</button> ${delta}
        <div class="muted tiny">${esc(x.sku)} · similarity ${x.similarity.toFixed(3)}${reranked && x.rerankScore != null ? ` · rerank ${x.rerankScore.toFixed(3)}` : ''}${reranked ? ` · was #${x.vectorRank}` : ''}</div></li>`;
    }).join('')}</ol>` : '<p class="muted small">—</p>'}</section>`;
  $('#notice').innerHTML = r.note ? `<div class="notice ${r.blocked ? 'warn' : 'caution'}">${esc(r.note)}</div>` : '';
  renderExplain(r);
  $('#results').innerHTML = r.query && !r.blocked ? `<div class="vcompare">${explaining() && m.reranker ? `<p class="vread small"><strong>How to read this:</strong> both columns hold the <em>same</em> candidates from one vector search. Left is the order by ${term('cosine', 'embedding similarity')}; right is the order after the ${term('crossEncoder', 'reranker')} read your words and each product together. ▲ moved up, ▼ moved down, “was #n” is the left-hand rank.</p>` : ''}${list(`Embedding similarity <small class="muted">($vectorSearch · ${esc(e.model)})</small>`, r.vector, false)}
    ${m.reranker ? list(`After rerank <small class="muted">(${esc(m.reranker.model)})</small>`, r.reranked, true) : ''}</div>` : '';
  $('#results').querySelectorAll('[data-open]').forEach((b) => b.addEventListener('click', () => openFamily(b.dataset.open, b.dataset.sku)));
}

/* -------------------------------- pricing -------------------------------- */
const listField = () => state.profile.pricing?.listPrice?.field;
const listPrice = (x) => (listField() ? x[listField()] : undefined);
// Price per tablet / dose / unit, so buyers can compare a 30-count bottle with a 1000-count one.
function unitPrice(x, price) {
  const cfg = state.profile.pricing?.unitPrice;
  if (!cfg || price === undefined || price === null) return '';
  const n = cfg.countFrom.map((p) => axisValue(x, p)).find((v) => Number(v) > 1);
  if (!n) return '';
  const unit = String(axisValue(x, cfg.unitLabelFrom) || cfg.defaultUnit || 'unit').toLowerCase();
  return `${fmt(price / Number(n), 'currency', x.account?.currency)} / ${unit} · ${n} per pack`;
}
const savingPct = (list, mine) => (list && mine < list ? Math.round((1 - mine / list) * 100) : 0);

function priceLine(item) {
  const lp = listPrice(item);
  if (lp !== undefined) {  // a store with a public list price: everyone sees it; members see their saving
    const mine = item.account?.price;
    const label = state.profile.pricing.listPrice.memberLabel || 'Member price';
    return mine !== undefined
      ? `<p class="price-line"><span class="was">${esc(fmt(lp, 'currency'))}</span> <strong>${esc(fmt(mine, 'currency', item.account.currency))}</strong> <span class="save">${esc(label)} · save ${savingPct(lp, mine)}%</span></p>`
      : `<p class="price-line"><strong>${esc(fmt(lp, 'currency'))}</strong> <span class="muted tiny">Members pay less</span></p>`;
  }
  if (item.account) {
    const keys = hasAtp() ? ['price'] : ['price', 'inventoryStatus'];
    const show = item.restricted.filter((f) => f.visible && item.account[f.key] !== undefined && keys.includes(f.key));
    const per = unitPrice(item, item.account.price);
    return `<dl class="acct">${show.map((f) => `<div><dt>${esc(f.label)}</dt><dd class="${f.key === 'inventoryStatus' ? `stock ${stockClass(item.account[f.key])}` : ''}">${esc(fmt(item.account[f.key], f.format, item.account.currency))}</dd></div>`).join('')}</dl>${per ? `<p class="muted tiny unit-price">${esc(per)}</p>` : ''}`;
  }
  return `<p class="locked-line">🔒 Sign in as a verified account to see ${esc(restrictedLabels().toLowerCase())}</p>`;
}
const stockClass = (v) => (/in stock|ready/i.test(v) ? 'ok' : /limited|ships|low/i.test(v) ? 'mid' : 'bad');
// Availability for list views: ATP (same source as the buy box) when the profile has stock locations, else the offer's status.
const stockText = (x) => (x.stock ? `${x.stock.band}${x.stock.atp !== undefined ? ` · ${x.stock.atp}` : ''}` : x.account?.inventoryStatus || '—');
const isAvailable = (x) => (x.stock ? x.stock.promisable : /in stock|ready/i.test(x.account?.inventoryStatus || ''));

function card(item) {
  const a = item.attributes || {};
  const keyAttrs = [a.dosageForm, a.presentation, a.supplyType, a.netContents].filter(Boolean).slice(0, 2);
  const variants = item.variantCount > 1
    ? `<p class="variants">${item.variantCount} options${item.variantManufacturers?.length > 1 ? ` · ${item.variantManufacturers.length} manufacturers` : ''}</p>`
    : `<p class="variants">${esc(a.packageDescription || a.packSize || '')}</p>`;
  const rr = typeof item.why?.rerankScore === 'number';
  const bar = rr ? item.why.rerankScore : item.why?.similarity;
  const why = item.why && state.presenter ? `<div class="why"><div class="sim-bar" title="${rr ? 'Voyage AI rerank relevance score' : 'vectorSearchScore'}"><span style="width:${Math.round(bar * 100)}%"></span></div>
      <p><strong>Why it matched:</strong> ${rr ? `${term('rerank', 'rerank')} ${item.why.rerankScore.toFixed(3)} · ` : ''}${term('cosine', 'similarity')} ${item.why.similarity.toFixed(3)}${item.why.matchedTerms.length ? ` · shared terms: ${item.why.matchedTerms.map(esc).join(', ')}` : explaining() ? ' · no shared words: matched by meaning' : ''}</p></div>` : '';
  const isFav = favorites().has(item.productId);
  return `<article class="card">
    <div class="card-media">${productImage(item.category)}
      ${isAccount() ? `<button type="button" class="fav" data-fav="${esc(item.productId)}" aria-pressed="${isFav}" aria-label="Save to favorites">${isFav ? '★' : '☆'}</button>` : ''}</div>
    <div class="card-top"><span class="cat-tag">${esc(catLabel(item.category))}</span>${item.pinned ? '<span class="pin-tag" title="Pinned by a merchandiser for this search">📌 Pinned</span>' : ''}${state.presenter ? `<span class="sku">${esc(item.sku)}</span>` : ''}</div>
    <h3><button type="button" class="title-btn" data-open="${esc(item.productId)}" data-sku="${esc(item.sku)}">${esc(item.title || item.name)}</button></h3>
    ${state.profile.catalog.ndc && item[state.profile.catalog.ndc.field] ? `<p class="muted tiny ndc">${esc(state.profile.catalog.ndc.label)} ${esc(item[state.profile.catalog.ndc.field])}</p>` : ''}
    ${variants}
    <div class="attrs">${keyAttrs.map((x) => `<span class="pill">${esc(x)}</span>`).join('')}${(item.handlingFlags || []).slice(0, 3).map((f) => `<span class="pill flag">${esc(f)}</span>`).join('')}</div>
    ${why}
    ${hasAtp() ? `<p class="delivery tiny" data-dsku="${esc(item.sku)}"></p>` : ''}
    ${priceLine(item)}
    ${canPin() ? `<button type="button" class="link tiny pin-btn" data-pin="${esc(item.productId)}" data-pinned="${item.pinned ? 1 : ''}">${item.pinned ? '✕ Unpin' : `📌 Pin for “${esc(state.q)}”`}</button>` : ''}
    ${item.retrievedVia && state.presenter ? `<p class="muted tiny">Retrieved via ${item.retrievedVia.map(esc).join(' + ')}${explaining() && item.retrievedVia.length > 1 ? ` · ${term('rrf', 'found by several searches')}` : ''}</p>` : ''}
  </article>`;
}

function renderAnswer(r) {
  const sku = new Set(r.citations);
  const body = esc(r.answer).replace(/\[([A-Z0-9]{2,6}-\d{5,6})\]/g, (m, s) => sku.has(s)
    ? `<button type="button" class="cite" data-cite="${s}">${s}</button>`
    : `<span class="cite bad" title="Not in the retrieved catalog excerpts">${s} ⚠</span>`);
  return `<section class="answer" aria-label="Answer from catalog content">
    <div class="answer-head"><strong>${esc(state.profile.rag?.assistantName || 'Assistant')}</strong>
      <span class="badge ${r.generation.simulated ? 'sim' : 'live'}">${esc(r.generation.simulated ? 'Template answer (no LLM configured)' : r.generation.provider)}</span>
      ${state.presenter ? `<span class="muted tiny">retrieval ${r.timings.retrievalMs} ms · generation ${r.timings.generationMs} ms</span>` : ''}</div>
    <div class="answer-body">${body.replace(/\n/g, '<br>')}</div>
    ${r.unsupportedCitations.length ? `<p class="notice warn">The answer referenced ${r.unsupportedCitations.map(esc).join(', ')}, which were not in the retrieved catalog content. Treat those as unsupported.</p>` : ''}
    <p class="muted tiny">Based on ${r.items.length} catalog items shown below · ${r.citations.length} cited.</p>
  </section>`;
}

/* ------------------------------ family page ------------------------------ */
async function openBySku(sku) {
  try {
    const r = await api(`/api/products/${encodeURIComponent(sku)}`);
    openFamily(r.product.productId, r.product.sku);
  } catch (e) { alert(e.message); }
}

async function openFamily(productId, sku) {
  state.lastFamily = productId;
  const dlg = $('#detail');
  $('#detailBody').innerHTML = '<p class="muted">Loading product…</p>';
  if (!dlg.open) dlg.showModal();
  try {
    const f = await api(`/api/families/${encodeURIComponent(productId)}`, { sku });
    renderFamily(f, f.selectedSku);
  } catch (e) {
    $('#detailBody').innerHTML = `<div class="dialog-head"><h2 id="detailTitle">Product</h2><button class="close" data-close aria-label="Close">×</button></div>${errorBox(e.message)}`;
  }
}

const axisValue = (v, key) => key.split('.').reduce((o, k) => o?.[k], v);

function renderFamily(f, selectedSku, tab = 'details') {
  state.lastSku = selectedSku;
  const v = f.variants.find((x) => x.sku === selectedSku) || f.variants[0];
  const ext = state.profile.sourceOfRecord?.externalId;
  const table = (rows) => `<table class="kv"><tbody>${rows.filter(([, val]) => val !== undefined && val !== '').map(([k, val]) => `<tr><th scope="row">${esc(k)}</th><td>${esc(val)}</td></tr>`).join('')}</tbody></table>`;
  const selectors = f.axes.map((ax) => `<label class="axis"><span>${esc(ax.label)}</span>
      <select data-axis="${esc(ax.key)}">${ax.values.map((val) => {
        const match = f.variants.some((x) => axisValue(x, ax.key) === val);
        return `<option value="${esc(val)}" ${axisValue(v, ax.key) === val ? 'selected' : ''} ${match ? '' : 'disabled'}>${esc(val)}</option>`;
      }).join('')}</select></label>`).join('');
  const alternatives = f.inStockAlternatives.filter((s) => s !== v.sku && v.account && !isAvailable(v));
  const restricted = `<section class="buy-box">
      ${listPrice(v) !== undefined
        ? `<div class="price">${esc(fmt(v.account?.price ?? listPrice(v), 'currency'))}<small> ${v.account ? esc(state.profile.pricing.listPrice.memberLabel || 'member price') : 'price'}</small></div>
           ${v.account && savingPct(listPrice(v), v.account.price) ? `<p class="small"><span class="was">${esc(fmt(listPrice(v), 'currency'))}</span> <span class="save">you save ${savingPct(listPrice(v), v.account.price)}%</span></p>` : ''}
           ${!v.account ? '<p class="muted tiny">Members pay less: sign in as a loyalty member.</p>' : ''}`
        : ''}
      ${listPrice(v) !== undefined ? '' : v.account
        ? `<div class="price">${esc(fmt(v.account.price, 'currency', v.account.currency))}<small> your price</small></div>
           ${unitPrice(v, v.account.price) ? `<p class="muted small">${esc(unitPrice(v, v.account.price))}</p>` : ''}
           ${hasAtp() ? '' : `<p class="stock ${stockClass(v.account.inventoryStatus)}">${esc(v.account.inventoryStatus)}${v.account.quantityBand ? ` · ${esc(v.account.quantityBand)} on hand` : ''}</p>`}
           ${v.account.effectiveAt ? `<p class="muted tiny">As of ${esc(fmt(v.account.effectiveAt, 'datetime'))}</p>` : ''}`
        : `<p class="locked-line">🔒 ${esc(restrictedLabels())} are visible to verified accounts only.</p>`}
      ${hasAtp() ? `<div id="atpBox" class="atp" aria-live="polite"><p class="muted small">Checking availability…</p></div>` : ''}
      ${f.ordering ? buyControls(f, v) : ''}
      ${alternatives.length ? `<div class="alts"><p class="small"><strong>In stock in other options:</strong></p>${alternatives.slice(0, 4).map((s) => {
        const alt = f.variants.find((x) => x.sku === s);
        return `<button type="button" class="chip" data-pick="${esc(s)}">${esc(alt.attributes.packageDescription || alt.attributes.packSize || alt.attributes.netContents || alt.sku)} · ${esc(alt.manufacturer)}</button>`;
      }).join('')}<p class="muted tiny">Same product, different pack or manufacturer — not a therapeutic substitute.</p></div>` : ''}
    </section>`;
  const details = `
      <div class="cols">
        <section><h3>Selected option</h3>${table([['SKU', v.sku], ...(state.profile.catalog.ndc ? [[state.profile.catalog.ndc.label, v[state.profile.catalog.ndc.field]]] : []), ...(ext ? [[ext.label, v[ext.field]?.replace(/^0+/, '')]] : []), ['Manufacturer', v.manufacturer], ['Brand / generic', v.brandGenericDesignation], ['Generic name', v.activeIngredient], ['Therapeutic class', v.therapeuticClass], ['Orange Book code (OBC)', v.obc], ['Hazmat', v.hazmat], ['Storage', v.storageCondition], ['Handling', (v.handlingFlags || []).join(', ')]])}</section>
        <section><h3>${esc(f.categoryLabel)} attributes</h3>${table(f.attributeDefs.map((d) => [d.label, v.attributes?.[d.key]]))}</section>
      </div>
      <p class="muted small">${esc(v.description)}</p>`;
  const optionsTable = `<table class="kv variants-table"><thead><tr><th>SKU</th>${f.axes.map((a) => `<th>${esc(a.label)}</th>`).join('')}${v.account ? '<th>Your price</th><th>Availability</th>' : ''}</tr></thead><tbody>
      ${f.variants.map((x) => `<tr class="${x.sku === v.sku ? 'sel' : ''}"><td><button type="button" class="link" data-pick="${esc(x.sku)}">${esc(x.sku)}</button></td>${f.axes.map((a) => `<td>${esc(axisValue(x, a.key))}</td>`).join('')}${x.account ? `<td>${esc(fmt(x.account.price, 'currency', x.account.currency))}${unitPrice(x, x.account.price) ? `<div class="muted tiny">${esc(unitPrice(x, x.account.price).split(' · ')[0])}</div>` : ''}</td><td class="stock ${stockClass(stockText(x))}">${esc(stockText(x))}</td>` : ''}</tr>`).join('')}
    </tbody></table>`;
  const documents = `<ul class="docs">${f.documents.map((d) => `<li><span class="doc-icon" aria-hidden="true">📄</span> ${esc(d)} <span class="muted tiny">(sample — not available in demo)</span></li>`).join('')}</ul>
      <p class="muted small">In production these come from the PIM/DAM and regulatory content sources.</p>`;
  const provenance = `<p class="muted small">${Object.values(v.sources || {}).map((s) => `${esc(s.system)}${s.materialNumber ? ` · material ${esc(s.materialNumber)} · plant ${esc(s.plant)} · sales org ${esc(s.salesOrg)}` : ''}${s.syncedAt ? ` · synced ${esc(new Date(s.syncedAt).toLocaleString())}` : ''}`).join(' · ')}</p>`;
  const tabs = [['details', 'Details'], ['options', `All options (${f.variants.length})`], ['documents', 'Documents']];
  $('#detailBody').innerHTML = `
    <div class="dialog-head"><div class="fam-head">${productImage(f.category, 'lg')}<div><p class="cat-tag">${esc(f.categoryLabel)}</p><h2 id="detailTitle">${esc(f.title)}</h2>
      <p class="muted small">${f.variants.length} option${f.variants.length > 1 ? 's' : ''} · ${new Set(f.variants.map((x) => x.manufacturer)).size} manufacturer(s)</p></div></div>
      <button class="close" data-close aria-label="Close">×</button></div>
    <div class="fam-grid">
      <div>${selectors ? `<div class="axes">${selectors}</div>` : ''}
        <div class="tabs small" role="tablist">${tabs.map(([id, label]) => `<button role="tab" data-tab="${id}" aria-selected="${tab === id}">${esc(label)}</button>`).join('')}</div>
        <div class="tab-body">${{ details, options: optionsTable, documents }[tab]}</div>
        <section><h3 class="small">Provenance</h3>${provenance}</section>
      </div>
      ${restricted}
    </div>
    ${state.presenter ? '<div class="actions"><button type="button" class="link" id="showDoc">Show document, indexes &amp; query →</button></div>' : ''}`;
  $('#detailBody').querySelectorAll('select[data-axis]').forEach((sel) => sel.addEventListener('change', () => {
    const wanted = Object.fromEntries([...$('#detailBody').querySelectorAll('select[data-axis]')].map((s) => [s.dataset.axis, s.value]));
    const changed = sel.dataset.axis;
    const score = (x) => Object.entries(wanted).reduce((n, [k, val]) => n + (axisValue(x, k) === val ? (k === changed ? 100 : 1) : 0), 0);
    const best = [...f.variants].sort((a, b) => score(b) - score(a))[0];
    renderFamily(f, best.sku, tab);
  }));
  $('#detailBody').querySelectorAll('[data-pick]').forEach((b) => b.addEventListener('click', () => renderFamily(f, b.dataset.pick, tab)));
  $('#detailBody').querySelectorAll('[data-tab]').forEach((b) => b.addEventListener('click', () => renderFamily(f, v.sku, b.dataset.tab)));
  $('#showDoc')?.addEventListener('click', () => openHood(v.sku));
  $('#addBtn')?.addEventListener('click', () => addToCart(v.sku, Number($('#buyQty').value || 1), $('#buyMode')?.value || 'ship'));
  if (hasAtp()) loadAvailability(v.sku);
}

/* ------------------------------ buy box: add to cart ------------------------------ */
const pickupStores = () => (state.profile.fulfillment?.locations || []).filter((l) => l.pickup);

function buyControls(f, v) {
  const o = f.ordering;
  if (!canBuy()) {
    return `<button type="button" class="primary" disabled aria-describedby="orderReason">${esc(o.label)}</button><p id="orderReason" class="muted tiny">${esc(o.disabledReason)}</p>`;
  }
  const homeId = persona()?.homeStore;
  const stores = [...pickupStores()].filter((l) => l.onlineEnabled !== false).sort((a, b) => (b.id === homeId) - (a.id === homeId));
  const modes = stores.length
    ? `<label class="buy-field"><span>How</span><select id="buyMode">${stores.map((l) => `<option value="pickup:${esc(l.id)}">Pick up at ${esc(l.name)}${l.id === homeId ? ' (your store)' : ''}</option>`).join('')}<option value="ship" selected>${esc(state.profile.fulfillment?.shipLabel || 'Ship to home')}</option></select></label>`
    : '';
  return `<div class="buy-row"><label class="buy-field"><span>Qty</span><input id="buyQty" type="number" min="1" max="99" value="1" inputmode="numeric"></label>${modes}</div>
    <button type="button" class="primary" id="addBtn">${esc(o.label)}</button>
    <div id="buyMsg" aria-live="polite"></div>
    ${o.note ? `<p class="muted tiny">${esc(o.note)}</p>` : ''}`;
}

async function addToCart(sku, qty, choice) {
  const [mode, location] = (choice || 'ship').split(':');
  const r = await post('/api/cart/add', { sku, qty, mode, location: location || '' });
  const ok = !!r.body.ok;
  const box = $('#buyMsg');
  if (box) {
    box.innerHTML = `<div class="notice ${ok ? 'info' : 'warn'} small">${esc(r.body.message || `Request failed (${r.status})`)}
      ${ok ? ' <button type="button" class="link small" id="viewCart">View cart →</button>' : ''}
      ${explaining() ? `<p class="atp-lesson"><strong>What this shows:</strong> ${CART_LESSONS.add(ok)}</p>` : ''}
      ${state.presenter && r.body.operation ? opDetails(r.body.operation) : ''}</div>`;
    $('#viewCart')?.addEventListener('click', () => openCart());
  }
  refreshCartCount();
  if (hasAtp() && state.lastSku === sku) loadAvailability(sku);
  return r;
}

const opDetails = (op) => `<details class="op"><summary class="tiny">MongoDB operation</summary><pre>${esc(JSON.stringify(op, null, 2))}</pre></details>`;

/* --------------------------- available to promise --------------------------- */
const hasAtp = () => !!state.profile.fulfillment?.locations?.length && !!state.status?.atp?.enabled;
let atpMessage = null;

// Earliest delivery / pickup for the cards on screen: one batched request after the results render.
async function loadDeliveryBadges(skus) {
  if (!skus.length) return;
  const id = runId;
  let r;
  try { r = await api('/api/delivery', { sku: skus }); } catch { return; }
  if (id !== runId) return;
  document.querySelectorAll('[data-dsku]').forEach((el) => {
    const b = r.items[el.dataset.dsku];
    if (!b) return;
    el.innerHTML = [b.pickup ? `<span class="${/today/.test(b.pickup) ? 'ok' : 'mid'}">📍 ${esc(b.pickup)}</span>` : '',
      b.delivery ? `<span>🚚 ${esc(b.delivery)}</span>` : '<span class="muted">Not available to ship</span>'].filter(Boolean).join(' · ');
  });
}

async function post(path, params) {
  const u = new URL(path, location.origin);
  Object.entries(params).forEach(([k, v]) => u.searchParams.set(k, v));
  const res = await fetch(u, { method: 'POST', headers: headers() });
  return { status: res.status, body: await res.json().catch(() => ({})) };
}

async function loadAvailability(sku) {
  const box = $('#atpBox');
  if (!box) return;
  let a;
  try { a = await api('/api/availability', { sku }); } catch (e) { box.innerHTML = `<p class="muted small">Availability unavailable: ${esc(e.message)}</p>`; return; }
  if (state.lastSku !== sku || !$('#atpBox')) return;
  state.lastAtp = a;
  if (a.gated) { box.innerHTML = ''; return; }  // the buy box's lock line already says availability is for verified accounts
  // Nothing anywhere can be promised: say so on the button instead of letting the shopper try.
  const addBtn = $('#addBtn');
  if (addBtn) {
    const none = !a.summary?.shipToHome && !(a.summary?.pickupStores || []).length;
    addBtn.disabled = none;
    addBtn.textContent = none ? 'Out of stock' : (state.profile.ordering?.label || 'Add to cart');
  }
  const p = a.promise;
  const stores = p.stores.map((s) => `<li><span>${esc(s.name)}${s.home ? ' <span class="tag">your store</span>' : ''}</span>
      <span class="stock ${s.pickup === 'today' ? 'ok' : s.pickup ? 'mid' : 'bad'}" title="${esc(s.reason || '')}">${s.pickup ? `Pickup ${s.pickup}` : 'Out of stock'}${s.atp !== undefined && s.atp > 0 ? ` · ${s.atp}` : ''}</span></li>`).join('');
  const sim = state.presenter && a.breakdown && state.status.atp.simulation;
  const table = state.presenter && a.breakdown ? `<details class="atp-math" open><summary>ATP by location <span class="muted tiny">${esc(a.rule)}</span></summary>
      <table class="kv"><thead><tr><th>Location</th><th>On hand</th><th>Reserved</th><th>Safety</th><th>ATP</th><th title="Pickup slots used today / daily capacity">Slots</th>${sim ? '<th></th>' : ''}</tr></thead><tbody>
      ${a.breakdown.map((b) => `<tr class="${b.onlineEnabled ? '' : 'off'}"><td>${esc(b.name)}${b.onlineEnabled ? '' : ' <span class="tag warn">not online</span>'}${b.type === 'warehouse' ? ' <span class="tag">DC</span>' : ''}
          <div class="muted tiny">${[b.shipCutoff && `ships same day before ${b.shipCutoff}`, b.pickupCutoff && `pickup orders before ${b.pickupCutoff}`].filter(Boolean).map(esc).join(' · ')}</div></td>
        <td>${b.onHand}</td><td>−${b.reserved}</td><td>−${b.safetyStock}</td><td><strong>${b.atp}</strong></td>
        <td>${b.slots ? `<span class="${b.slots.used >= b.slots.limit ? 'stock bad' : ''}">${b.slots.used}/${b.slots.limit}</span>` : '—'}</td>
        ${sim ? `<td class="atp-actions"><button type="button" class="link" data-act="reserve" data-loc="${esc(b.locationId)}" ${b.atp < 1 ? 'disabled' : ''}>Reserve 1</button>
          <button type="button" class="link" data-act="sale" data-loc="${esc(b.locationId)}" ${b.onHand < 1 ? 'disabled' : ''}
            title="${b.type === 'warehouse' ? 'An order from another channel (phone, EDI) shipped from this DC' : 'A walk-in sale at the till'}">${b.type === 'warehouse' ? 'Phone/EDI order' : 'POS sale'}</button>
          <button type="button" class="link" data-act="race" data-loc="${esc(b.locationId)}" data-n="${b.atp}" ${b.atp < 1 ? 'disabled' : ''} title="Two shoppers try to reserve all ${b.atp} remaining at once">Race</button></td>` : ''}</tr>`).join('')}
      </tbody></table>
      ${explaining() ? atpFormula(a.breakdown, persona()?.homeStore) : ''}
      ${sim ? '<div class="atp-foot"><button type="button" class="link" data-act="reset">Reset this SKU</button><span class="muted tiny">Simulated writes to the inventory collection</span></div>' : ''}
      ${a.holds ? `<div class="atp-holds small"><strong>Holds</strong> <span class="muted tiny">(expire after ${a.holdMinutes} min · TTL index + change stream)</span>
        ${a.holds.length ? `<ul>${a.holds.map((h) => `<li>${esc(h.locationId)}: ${h.holds} hold(s), ${h.qty} unit(s) · next expiry ${esc(h.expiresIn)}</li>`).join('')}</ul>
          ${sim ? '<button type="button" class="link" data-act="expire">Expire holds now</button>' : ''}` : '<span class="muted tiny"> none</span>'}</div>` : ''}
      ${a.searchSummary ? `<p class="muted tiny">Search summary on the product: pickup at ${esc((a.searchSummary.stored?.pickupStores || []).join(', ') || '—')} · synced by ${esc(a.searchSummary.syncedBy)} · <button type="button" class="link tiny" data-act="refresh">Refresh</button></p>` : ''}
      ${atpMessage ? `<div class="notice ${atpMessage.ok ? 'info' : 'warn'} small">${atpMessage.html}</div>` : ''}</details>` : '';
  box.innerHTML = `${p.pickupLabel ? `<p class="promise"><strong>${esc(p.pickupLabel)}</strong></p>` : ''}
    <p class="promise">${p.pickupLabel ? esc(p.shipLabel) : `<strong>${esc(p.shipLabel)}</strong>`}</p>
    ${stores ? `<ul class="stores">${stores}</ul>` : ''}${table}`;
  box.querySelectorAll('[data-act]').forEach((b) => b.addEventListener('click', () => atpAction(sku, b.dataset.act, b.dataset.loc, Number(b.dataset.n || 1))));
}

async function atpAction(sku, act, loc, n) {
  if (act === 'refresh') return loadAvailability(sku);
  let html, ok = true, wins;
  if (act === 'race') {
    // Two shoppers ask for all remaining units at the same moment: the conditional update lets exactly one win.
    const rs = await Promise.all([post('/api/inventory/reserve', { sku, location: loc, qty: n }), post('/api/inventory/reserve', { sku, location: loc, qty: n })]);
    html = `<strong>Race for the last ${n} at ${esc(loc)}:</strong><br>${rs.map((r, i) => `Shopper ${i + 1}: ${esc(r.body.message || r.status)}`).join('<br>')}`;
    const won = rs.find((r) => r.body.ok);
    if (won?.body.search) html += `<br><span class="muted">${esc(won.body.search.note)}</span>`;
    wins = rs.filter((r) => r.body.ok).length;
  } else {
    const r = await post(`/api/inventory/${act}`, { sku, location: loc || '', qty: 1 });
    ok = !!r.body.ok;
    html = esc(r.body.message || `Request failed (${r.status})`) + (r.body.search ? `<br><span class="muted">${esc(r.body.search.note)}</span>` : '');
  }
  if (explaining() && ATP_LESSONS[act]) {
    const row = state.lastAtp?.breakdown?.find((b) => b.locationId === loc);
    html += `<p class="atp-lesson"><strong>What this shows:</strong> ${ATP_LESSONS[act](!!row?.slots, ok, wins, row?.type === 'warehouse')}</p>`;
  }
  atpMessage = { ok, html };
  await loadAvailability(sku);
  atpMessage = null;
}

/* ------------------------------- cart & checkout ------------------------------- */
let cartTimer = null;

async function refreshCartCount() {
  if (!canBuy()) { $('#cartCount').textContent = ''; return; }
  try {
    const c = await api('/api/cart');
    $('#cartCount').textContent = c.count ? String(c.count) : '';
  } catch { $('#cartCount').textContent = ''; }
}

const fmtMoney = (v, cur) => (v === null || v === undefined ? '—' : fmt(v, 'currency', cur));
const countdown = (secs) => (secs <= 0 ? 'expired' : `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`);

async function openCart(confirmation = null) {
  const dlg = $('#cart');
  if (!dlg.open) dlg.showModal();
  const o = state.profile.ordering || {};
  const head = `<div class="dialog-head"><h2 id="cartTitle">🛒 ${esc(o.cartLabel || 'Cart')}</h2><button class="close" data-close aria-label="Close">×</button></div>`;
  let c, orders;
  try { [c, orders] = await Promise.all([api('/api/cart'), api('/api/orders').catch(() => ({ items: [] }))]); }
  catch (e) { $('#cartBody').innerHTML = head + errorBox(e.message); return; }
  const lesson = explaining() ? cartLessonHtml(!state.cartLessonClosed, c.holdMinutes) : '';
  const msg = state.cartMessage
    ? `<div class="notice ${state.cartMessage.ok ? 'info' : 'warn'} small">${esc(state.cartMessage.text)}
        ${explaining() && state.cartMessage.lesson ? `<p class="atp-lesson"><strong>What this shows:</strong> ${state.cartMessage.lesson}</p>` : ''}
        ${state.presenter && state.cartMessage.operation ? opDetails(state.cartMessage.operation) : ''}</div>` : '';
  state.cartMessage = null;
  const conf = confirmation ? `<section class="order-conf"><h3>✓ Order ${esc(confirmation._id)} placed</h3>
      <table class="kv"><thead><tr><th>Product</th><th>Qty</th><th>Fulfilment</th><th>Line total</th></tr></thead><tbody>
      ${confirmation.lines.map((x) => `<tr><td>${esc(x.title)}<div class="muted tiny">${esc(x.sku)}</div></td><td>${x.qty}</td><td>${esc(x.promise)}</td><td>${esc(fmtMoney(x.lineTotal, x.currency))}</td></tr>`).join('')}
      </tbody></table><p><strong>Total ${esc(fmtMoney(confirmation.totals.amount, confirmation.totals.currency))}</strong> · ${confirmation.totals.units} unit(s)</p></section>` : '';
  const rows = c.lines.map((x) => `<tr class="${x.hold === 'expired' ? 'expired' : ''}">
      <td><button type="button" class="link" data-open="${esc(x.productId)}" data-sku="${esc(x.sku)}">${esc(x.title)}</button><div class="muted tiny">${esc(x.sku)}</div></td>
      <td>${esc(x.promise)}</td>
      <td class="qty-cell"><button type="button" class="qty" data-line="${esc(x.lineId)}" data-q="${x.qty - 1}" aria-label="One fewer" ${x.hold === 'expired' ? 'disabled' : ''}>−</button>
        <span>${x.qty}</span><button type="button" class="qty" data-line="${esc(x.lineId)}" data-q="${x.qty + 1}" aria-label="One more" ${x.hold === 'expired' ? 'disabled' : ''}>+</button></td>
      <td>${esc(fmtMoney(x.unitPrice, x.currency))}</td><td>${esc(fmtMoney(x.lineTotal, x.currency))}</td>
      <td>${x.hold === 'active'
        ? `<span class="hold-ok" data-exp="${esc(x.holdExpiresAt)}" title="Units held for you until the timer runs out">held ${countdown(x.expiresInSeconds)}</span>`
        : `<span class="stock bad">hold expired</span> <button type="button" class="link tiny" data-readd="${esc(x.lineId)}">Add again</button>`}</td>
      <td><button type="button" class="link tiny" data-rm="${esc(x.lineId)}">Remove</button></td></tr>`).join('');
  const body = c.lines.length
    ? `<table class="kv cart-table"><thead><tr><th>Product</th><th>Fulfilment</th><th>Qty</th><th>Unit</th><th>Total</th><th>Hold</th><th></th></tr></thead><tbody>${rows}</tbody></table>
       <div class="cart-foot"><div><strong>Total ${esc(fmtMoney(c.total, c.currency))}</strong> <span class="muted small">· ${c.count} unit(s) · ${c.lines.length}/${c.maxLines} lines</span>
         ${c.savings > 0 ? `<p class="small save">You save ${esc(fmtMoney(c.savings, c.currency))} with member prices</p>` : ''}
         ${c.guest ? '<p class="muted tiny">Guest checkout at list prices. Loyalty members pay less.</p>' : ''}
         ${c.expiredLines.length ? '<p class="small stock bad">A hold expired: remove that line or add it again to check out.</p>' : ''}</div>
         <div class="cart-actions">${state.presenter && state.status.atp?.simulation ? '<button type="button" class="link small" id="expireCart" title="Presenter: move this cart\'s holds into the past">Let holds expire now</button>' : ''}
         <button type="button" class="primary" id="checkoutBtn" ${c.canCheckout ? '' : 'disabled'}>${esc(o.checkoutLabel || 'Checkout')}</button></div></div>
       ${o.note ? `<p class="muted tiny">${esc(o.note)}</p>` : ''}`
    : `<p class="muted">${confirmation ? 'Your cart is empty again: checkout deleted it.' : 'Your cart is empty. Open a product and use “' + esc(o.label || 'Add to cart') + '”.'}</p>`;
  const recent = orders.items?.length ? `<section class="orders"><h3 class="small">Recent orders</h3><ul>${orders.items.map((x) => `<li><strong>${esc(x._id)}</strong> · ${esc(fmt(x.placedAt, 'datetime'))} · ${x.totals.units} unit(s) · ${esc(fmtMoney(x.totals.amount, x.totals.currency))}</li>`).join('')}</ul></section>` : '';
  const hood = state.presenter && c.debug?.document ? `<details class="op"><summary class="tiny">Cart document (${esc(c.debug.collection)})</summary><pre>${esc(JSON.stringify(c.debug.document, null, 2))}</pre></details>` : '';
  $('#cartBody').innerHTML = head + lesson + msg + conf + body + hood + recent;
  $('#cartBody').querySelector('details.lesson')?.addEventListener('toggle', (e) => { state.cartLessonClosed = !e.target.open; });
  $('#cartBody').querySelectorAll('[data-open]').forEach((b) => b.addEventListener('click', () => { dlg.close(); openFamily(b.dataset.open, b.dataset.sku); }));
  $('#cartBody').querySelectorAll('.qty').forEach((b) => b.addEventListener('click', () => cartAction('update', { line: b.dataset.line, qty: b.dataset.q })));
  $('#cartBody').querySelectorAll('[data-rm]').forEach((b) => b.addEventListener('click', () => cartAction('remove', { line: b.dataset.rm })));
  $('#cartBody').querySelectorAll('[data-readd]').forEach((b) => b.addEventListener('click', async () => {
    const x = c.lines.find((l) => l.lineId === b.dataset.readd);
    await post('/api/cart/remove', { line: x.lineId });
    const r = await post('/api/cart/add', { sku: x.sku, qty: x.qty, mode: x.mode, location: x.mode === 'pickup' ? x.locationId : '' });
    state.cartMessage = { ok: !!r.body.ok, text: r.body.message, lesson: CART_LESSONS.add(!!r.body.ok), operation: r.body.operation };
    openCart();
  }));
  $('#checkoutBtn')?.addEventListener('click', () => cartAction('checkout', {}));
  $('#expireCart')?.addEventListener('click', async () => {
    const r = await Promise.all([...new Set(c.lines.map((x) => x.sku))].map((sku) => post('/api/inventory/expire', { sku })));
    state.cartMessage = { ok: true, text: r.map((x) => x.body.message).filter(Boolean)[0] || 'Holds moved into the past.',
      lesson: `The ${term('ttl', 'TTL index')} deletes these holds and a ${term('changeStream', 'change stream')} gives the units back (on Atlas within about a minute; here in mock mode at once). Checkout now refuses the cart.` };
    openCart();
  });
  clearInterval(cartTimer);
  cartTimer = setInterval(() => {
    if (!dlg.open) { clearInterval(cartTimer); return; }
    $('#cartBody').querySelectorAll('[data-exp]').forEach((el) => {
      const secs = Math.round((new Date(el.dataset.exp) - Date.now()) / 1000);
      el.textContent = secs > 0 ? `held ${countdown(secs)}` : 'hold expiring…';
      el.className = secs > 0 ? 'hold-ok' : 'stock bad';
    });
  }, 1000);
}

async function cartAction(act, params) {
  const r = await post(`/api/cart/${act}`, params);
  const ok = !!r.body.ok;
  const lesson = act === 'remove' ? CART_LESSONS.remove(!!r.body.released) : CART_LESSONS[act]?.(ok);
  state.cartMessage = { ok, text: r.body.message || `Request failed (${r.status})`, lesson, operation: r.body.operation };
  await openCart(act === 'checkout' && ok ? r.body.order : null);
  refreshCartCount();
  if (hasAtp() && state.lastSku && $('#atpBox')) loadAvailability(state.lastSku);
}

/* ------------------------------- merchandising ------------------------------- */
// Pins belong to a keyword query, so the link only shows on keyword results for a query (presenter mode).
const canPin = () => state.presenter && state.status?.merchandising?.enabled && state.q && state.last?.kind === 'keyword';

async function pinProduct(productId, pin) {
  const r = await post(`/api/merch/${pin ? 'pin' : 'unpin'}`, { q: state.q, productId });
  await run();
  if (explaining() || !r.body.ok) {
    $('#notice').insertAdjacentHTML('afterbegin', `<div class="notice ${r.body.ok ? 'info' : 'warn'} small">${esc(r.body.message || '')}
      ${explaining() ? `<p class="atp-lesson"><strong>What this shows:</strong> the rule is a document in <code>search_rules</code>. Every search for this query reads it and adds a constant-score clause for the pinned product inside <code>$search</code>, so it leads the results while category and facet filters still apply. No code change, no re-index.</p>` : ''}</div>`);
  }
}

async function openMerch() {
  const dlg = $('#merch');
  if (!dlg.open) dlg.showModal();
  let m;
  try { m = await api('/api/merch'); } catch (e) { $('#merchBody').innerHTML = errorBox(e.message); return; }
  const msg = state.merchMessage ? `<div class="notice ${state.merchMessage.ok ? 'info' : 'warn'} small">${esc(state.merchMessage.text)}
      ${explaining() && state.merchMessage.ok && state.merchMessage.kind === 'syn' ? `<p class="atp-lesson"><strong>What this shows:</strong> synonyms are ordinary documents in the <code>synonyms</code> collection. The Atlas Search index's synonym mapping reads that collection, so search changes without a re-index, a deploy or a developer. Run the search again.</p>` : ''}
      ${state.presenter && state.merchMessage.operation ? opDetails(state.merchMessage.operation) : ''}</div>` : '';
  state.merchMessage = null;
  const syn = m.synonyms.map((d) => `<li><span>${d.synonyms.map(esc).join(' = ')}</span> <button type="button" class="link tiny" data-rmsyn="${esc(d._id)}">Remove</button></li>`).join('');
  const rules = m.rules.length ? m.rules.map((r) => `<li><strong>“${esc(r.query)}”</strong> → ${r.pinned.map((p) => `${esc(p.title)} <button type="button" class="link tiny" data-unpin="${esc(p.productId)}" data-q="${esc(r.query)}">Unpin</button>`).join(', ')}</li>`).join('')
    : '<li class="muted">No pins yet. In presenter mode, search for something and use “📌 Pin” on a result card.</li>';
  $('#merchBody').innerHTML = `<div class="dialog-head"><h2 id="merchTitle">Merchandising</h2><button class="close" data-close aria-label="Close">×</button></div>
    <p class="muted small">What a business user can change without a developer. Both lists are MongoDB collections the search reads directly.</p>
    ${msg}
    <div class="cols">
      <section><h3>Synonyms <span class="muted tiny">(${esc(m.collections.synonyms)})</span></h3>
        <form id="synForm" class="search-row"><input id="synTerms" placeholder="e.g. flashlight, headlamp" aria-label="New synonym group"><button class="primary small" type="submit">Add</button></form>
        <ul class="merch-list">${syn}</ul></section>
      <section><h3>Pinned results <span class="muted tiny">(${esc(m.collections.rules)})</span></h3><ul class="merch-list">${rules}</ul></section>
    </div>`;
  $('#synForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const r = await post('/api/merch/synonyms/add', { terms: $('#synTerms').value });
    state.merchMessage = { ok: !!r.body.ok, text: r.body.message, operation: r.body.operation, kind: 'syn' };
    openMerch();
  });
  $('#merchBody').querySelectorAll('[data-rmsyn]').forEach((b) => b.addEventListener('click', async () => {
    const r = await post('/api/merch/synonyms/remove', { id: b.dataset.rmsyn });
    state.merchMessage = { ok: !!r.body.ok, text: r.body.message, operation: r.body.operation, kind: 'syn' };
    openMerch();
  }));
  $('#merchBody').querySelectorAll('[data-unpin]').forEach((b) => b.addEventListener('click', async () => {
    const r = await post('/api/merch/unpin', { q: b.dataset.q, productId: b.dataset.unpin });
    state.merchMessage = { ok: !!r.body.ok, text: r.body.message, operation: r.body.operation };
    openMerch();
    if (state.q) run();
  }));
}

/* -------------------------------- quick order -------------------------------- */
async function openQuick(prefill = '') {
  const dlg = $('#quick');
  if (!dlg.open) dlg.showModal();
  const q = state.profile.ordering?.quickOrder || {};
  const sample = prefill || (state.last?.items || []).slice(0, 3).map((i, n) => `${i[state.profile.catalog.ndc?.field] || i.sku}, ${[12, 3, 6][n]}`).join('\n');
  $('#quickBody').innerHTML = `<div class="dialog-head"><h2 id="quickTitle">⚡ ${esc(q.label || 'Quick order')}</h2><button class="close" data-close aria-label="Close">×</button></div>
    <p class="muted small">${esc(q.hint || 'One line per item: identifier, quantity.')}</p>
    <textarea id="quickText" rows="8" spellcheck="false" placeholder="99412-0001-01, 12&#10;MP-100018, 3">${esc(sample)}</textarea>
    <div class="cart-actions"><button type="button" class="primary" id="quickGo">Check and add</button><span class="muted tiny">Each available line is held like an “${esc(state.profile.ordering?.label || 'Add')}”.</span></div>
    <div id="quickResult" aria-live="polite"></div>`;
  $('#quickGo').addEventListener('click', async () => {
    const r = await post('/api/cart/quick', { text: $('#quickText').value });
    const rows = (r.body.lines || []).map((x) => `<tr class="${x.ok ? '' : 'expired'}"><td><code>${esc(x.input)}</code></td><td>${esc(x.title || '—')}<div class="muted tiny">${esc(x.sku || '')}</div></td><td>${x.qty ?? ''}</td>
      <td class="${x.ok ? 'stock ok' : 'stock bad'}">${esc(x.ok ? 'held ✓' : x.error || x.message || 'not added')}</td></tr>`).join('');
    $('#quickResult').innerHTML = `<div class="notice ${r.body.ok ? 'info' : 'warn'} small">${esc(r.body.message || `Request failed (${r.status})`)}
        ${explaining() ? `<p class="atp-lesson"><strong>What this shows:</strong> each identifier (NDC, SKU or SAP number) was resolved with an exact indexed lookup; availability for every line came from <em>one</em> <code>$in</code> query on <code>inventory</code>; then each available line was held in its own ${term('transaction', 'transaction')}, so one short line never blocks the rest.</p>` : ''}</div>
      ${rows ? `<table class="kv cart-table"><thead><tr><th>You typed</th><th>Product</th><th>Qty</th><th>Result</th></tr></thead><tbody>${rows}</tbody></table>` : ''}
      ${r.body.added ? '<button type="button" class="link" id="quickCart">Open the order →</button>' : ''}`;
    $('#quickCart')?.addEventListener('click', () => { dlg.close(); openCart(); });
    refreshCartCount();
  });
}

/* ------------------------------- reorder list ------------------------------- */
async function openReorder() {
  const dlg = $('#reorder');
  $('#reorderBody').innerHTML = '<p class="muted">Loading…</p>';
  if (!dlg.open) dlg.showModal();
  try {
    const r = await api('/api/reorder');
    const favIds = favorites();
    const head = `<div class="dialog-head"><h2 id="reorderTitle">${esc(r.label || 'Reorder list')}</h2><button class="close" data-close aria-label="Close">×</button></div>`;
    if (!r.available) { $('#reorderBody').innerHTML = `${head}<p>${esc(r.note)}</p>`; return; }
    const rows = r.items.map((p) => `<tr>
        <td><button type="button" class="link" data-open="${esc(p.productId)}" data-sku="${esc(p.sku)}">${esc(p.title || p.name)}</button><div class="muted tiny">${esc(p.sku)} · ${esc(p.attributes.packageDescription || p.attributes.packSize || '')} · ${esc(p.manufacturer)}</div></td>
        <td>${esc(fmt(p.history.lastOrderedAt, 'date'))}</td><td>${p.history.lastQuantity}</td><td>${p.history.timesOrdered}×</td>
        <td>${esc(fmt(p.account?.price, 'currency', p.account?.currency))}</td>
        <td class="stock ${stockClass(stockText(p))}">${esc(stockText(p))}</td>
        <td>${canBuy()
          ? `<button type="button" class="primary small" data-add="${esc(p.sku)}" data-q="${p.history.lastQuantity}" title="Add ${p.history.lastQuantity} (last quantity) for delivery">${esc(state.profile.ordering?.label || 'Add')}</button>`
          : `<button type="button" class="primary small" disabled title="${esc(state.profile.ordering?.disabledReason || '')}">${esc(state.profile.ordering?.label || 'Add')}</button>`}</td></tr>`).join('');
    $('#reorderBody').innerHTML = `${head}
      <p class="muted small">Account ${esc(r.accountId)} · ${esc(r.source)} · prices and availability are account-specific (synthetic).</p>
      <table class="kv reorder-table"><thead><tr><th>Product</th><th>Last ordered</th><th>Last qty</th><th>Frequency</th><th>Your price</th><th>Availability</th><th></th></tr></thead><tbody>${rows}</tbody></table>
      ${favIds.size ? `<p class="small"><strong>Favorites saved in this browser:</strong> ${favIds.size}. <span class="muted">(Demo: stored locally; production would store them per account.)</span></p>` : ''}`;
    $('#reorderBody').querySelectorAll('[data-open]').forEach((b) => b.addEventListener('click', () => { dlg.close(); openFamily(b.dataset.open, b.dataset.sku); }));
    $('#reorderBody').querySelectorAll('[data-add]').forEach((b) => b.addEventListener('click', async () => {
      const r = await post('/api/cart/add', { sku: b.dataset.add, qty: b.dataset.q, mode: 'ship' });
      b.textContent = r.body.ok ? 'Added ✓' : 'Not available';
      b.disabled = true;
      b.title = r.body.message || '';
      refreshCartCount();
    }));
  } catch (e) { $('#reorderBody').innerHTML = errorBox(e.message); }
}

/* ----------------------------- under the hood ----------------------------- */
async function openHood(sku = state.lastSku || state.last?.items?.[0]?.sku, initial) {
  const dlg = $('#hood');
  $('#hoodPre').textContent = 'Loading…';
  if (!dlg.open) dlg.showModal();
  try {
    const r = await api('/api/under-the-hood', { sku });
    const tabs = {
      'Last query': state.last?.debug || { note: 'Run a search first.' },
      'Product document': r.document || { note: 'Select a product first.' },
      'Embedding input text': r.embeddingText || '—',
      'Atlas Search index': r.indexes.search,
      'Vector Search index': r.indexes.vector,
      'Schema validator': r.validator,
      'Engine status': { ...r.status, stats: r.stats, embeddingStorage: r.embeddingStorage, hybrid: r.hybrid },
    };
    $('#hoodTabs').innerHTML = Object.keys(tabs).map((k, i) => `<button role="tab" aria-selected="${i === 0}" data-k="${esc(k)}">${esc(k)}</button>`).join('');
    const show = (k) => {
      $('#hoodTabs').querySelectorAll('button').forEach((b) => b.setAttribute('aria-selected', b.dataset.k === k));
      $('#hoodPre').textContent = typeof tabs[k] === 'string' ? tabs[k] : JSON.stringify(tabs[k], null, 2);
      $('#hoodNote').hidden = !(explaining() && HOOD_NOTES[k]);
      $('#hoodNote').textContent = HOOD_NOTES[k] || '';
    };
    $('#hoodTabs').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => show(b.dataset.k)));
    show(initial || (sku && r.document ? 'Product document' : 'Last query'));
  } catch (e) { $('#hoodPre').textContent = `Error: ${e.message}`; }
}

/* ------------------------------ autocomplete ------------------------------ */
let acSeq = 0;  // bumped on submit and on every keystroke, so a late suggestion response can't reopen the list
function hideAc() { acSeq++; $('#acList').hidden = true; $('#q').setAttribute('aria-expanded', 'false'); }
function setupAutocomplete() {
  let t, active = -1;
  const input = $('#q'), list = $('#acList');
  input.addEventListener('input', () => {
    clearTimeout(t);
    if (!['smart', 'keyword'].includes(state.mode) || input.value.trim().length < 2) return hideAc();
    const seq = ++acSeq;
    t = setTimeout(async () => {
      try {
        const r = await api('/api/autocomplete', { q: input.value });
        if (seq !== acSeq) return;  // the shopper submitted or kept typing meanwhile
        active = -1;
        if (!r.items.length) return hideAc();
        list.innerHTML = r.items.map((i, n) => `<li role="option" id="ac${n}" data-sku="${esc(i.sku)}"><span>${esc(i.name)}</span><small>${esc(catLabel(i.category))} · ${esc(i.sku)}</small></li>`).join('');
        list.hidden = false; input.setAttribute('aria-expanded', 'true');
        list.querySelectorAll('li').forEach((li) => li.addEventListener('mousedown', (e) => { e.preventDefault(); hideAc(); openBySku(li.dataset.sku); }));
      } catch { hideAc(); }
    }, 150);
  });
  input.addEventListener('keydown', (e) => {
    const items = [...list.querySelectorAll('li')];
    if (list.hidden || !items.length) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      items.forEach((li, i) => li.setAttribute('aria-selected', i === active));
      input.setAttribute('aria-activedescendant', items[active].id);
    } else if (e.key === 'Enter' && active >= 0) { e.preventDefault(); hideAc(); openBySku(items[active].dataset.sku); }
    else if (e.key === 'Escape') hideAc();
  });
  input.addEventListener('blur', () => setTimeout(hideAc, 100));
}

const errorBox = (msg) => `<div class="notice warn" role="alert"><strong>Something went wrong.</strong> ${esc(msg)}</div>`;
boot();
