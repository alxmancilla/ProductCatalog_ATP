import { loadSynthetic } from './profile.js';
import { validateProduct, SCHEMA_VERSION } from './schema.js';

function rng(seed) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}

function setPath(obj, path, value) {
  const parts = path.split('.');
  let o = obj;
  for (const p of parts.slice(0, -1)) o = o[p] ??= {};
  o[parts.at(-1)] = value;
}

function resolvePool(syn, ref) {
  if (ref === undefined) return undefined;
  if (typeof ref === 'string') return resolvePool(syn, syn.pools[ref]);
  if (Array.isArray(ref)) return ref;
  if (ref.fromList) return syn.lists[ref.fromList].map((v) => { const o = {}; setPath(o, ref.field, v); return o; });
  if (ref.field) return ref.values.map((v) => { const o = {}; setPath(o, ref.field, v); return o; });
  throw new Error(`Unsupported pool definition: ${JSON.stringify(ref)}`);
}

function merge(target, patch) {
  for (const [k, v] of Object.entries(patch)) {
    if (k === 'pools') continue;
    if (k === '_priceFactor') target._price = (target._price ?? 1) * v;
    else if (k === 'handlingFlags') target.handlingFlags = [...new Set([...(target.handlingFlags || []), ...v])];
    else if (v && typeof v === 'object' && !Array.isArray(v)) target[k] = merge({ ...(target[k] || {}) }, v);
    else target[k] = v;
  }
  return target;
}

const get = (o, path) => path.split('.').reduce((x, k) => x?.[k], o);
const fill = (tpl, rec) => tpl.replace(/\{([\w.]+)\}/g, (_, p) => get(rec, p) ?? '').replace(/\s+/g, ' ').trim();

function combosFor(syn, catCfg) {
  const out = [];
  catCfg.families.forEach((family, famIdx) => {
    const pools = (catCfg.poolOrder || []).map((name) => resolvePool(syn, family.pools?.[name] ?? catCfg.pools?.[name])).filter(Boolean);
    const walk = (i, picks) => {
      if (i === pools.length) { out.push({ family, famIdx, picks }); return; }
      pools[i].forEach((p, idx) => walk(i + 1, [...picks, { p, idx }]));
    };
    walk(0, []);
  });
  return out;
}

/** Allocate `count` items across categories by profile weight, respecting each category's capacity. */
function allocate(profile, capacities, count) {
  const alloc = Object.fromEntries(profile.categories.map((c) => [c.id, 0]));
  let remaining = Math.min(count, Object.values(capacities).reduce((a, b) => a + b, 0));
  while (remaining > 0) {
    const open = profile.categories.filter((c) => alloc[c.id] < capacities[c.id]);
    const totalW = open.reduce((s, c) => s + (c.weight || 1), 0);
    let given = 0;
    for (const c of open) {
      const share = Math.max(1, Math.floor((remaining * (c.weight || 1)) / totalW));
      const take = Math.min(share, capacities[c.id] - alloc[c.id], remaining - given);
      alloc[c.id] += take; given += take;
      if (given >= remaining) break;
    }
    remaining -= given;
    if (!given) break;
  }
  return alloc;
}

export function externalIdFor(profile, n) {
  const ext = profile.sourceOfRecord.externalId;
  return String(ext.start + n).padStart(ext.padTo, '0');
}

/** Provenance stamp: the profile's system of record (e.g. SAP) or a generic ERP/PIM pair. */
function sourcesFor(profile, n, syncedAt) {
  const sor = profile.sourceOfRecord;
  if (!sor) {
    return {
      erp: { system: 'ERP item master (simulated)', itemId: `ERP-${String(100000 + n)}`, syncedAt },
      pim: { system: 'Catalog/PIM (simulated)', contentVersion: 1 + (n % 4), syncedAt },
    };
  }
  return {
    [sor.key]: {
      system: sor.label, materialNumber: externalIdFor(profile, n), materialType: sor.materialType,
      plant: sor.plant, salesOrg: sor.salesOrg, syncedAt,
    },
  };
}

/**
 * Deterministically generate synthetic catalog products and account-specific offers from a profile.
 * Same profile + count + seed => same SKUs, so demo scripts and tests stay stable.
 */
export function generateCatalog(profile, { count = profile.catalog.defaultSeedCount, seed = 42 } = {}) {
  const syn = loadSynthetic(profile);
  const random = rng(seed);
  const perCat = {};
  for (const c of profile.categories) {
    const cfg = syn.categories[c.id];
    if (!cfg) throw new Error(`synthetic.json has no generator for category ${c.id}`);
    perCat[c.id] = combosFor(syn, cfg);
  }
  const capacities = Object.fromEntries(Object.entries(perCat).map(([k, v]) => [k, v.length]));
  const capacity = Object.values(capacities).reduce((a, b) => a + b, 0);
  if (count > capacity) throw new Error(`Requested ${count} products but the synthetic templates can produce at most ${capacity}. Add families or pool values in synthetic.json.`);
  const alloc = allocate(profile, capacities, count);

  const syncedAt = new Date('2026-11-01T06:00:00Z');
  const products = [];
  const internal = new Map();
  let n = 0;
  profile.categories.forEach((c, catIdx) => {
    const combos = perCat[c.id];
    const cr = rng(seed + catIdx * 7919);
    // Fisher-Yates with a per-category seed, then take the first N; always keep one combo per family first.
    const order = combos.map((_, i) => i);
    for (let i = order.length - 1; i > 0; i--) { const j = Math.floor(cr() * (i + 1)); [order[i], order[j]] = [order[j], order[i]]; }
    const firstPerFamily = new Map();
    for (const i of order) if (!firstPerFamily.has(combos[i].famIdx)) firstPerFamily.set(combos[i].famIdx, i);
    const firsts = new Set(firstPerFamily.values());
    const picked = [...firsts, ...order.filter((i) => !firsts.has(i))].slice(0, alloc[c.id]);
    const cfg = syn.categories[c.id];
    for (const i of picked) {
      const { family, famIdx, picks } = combos[i];
      const rec = merge(merge({}, cfg.defaults || {}), family);
      for (const { p } of picks) merge(rec, p);
      n += 1;
      const sku = `${profile.catalog.skuPrefix}-${String(100000 + n).padStart(6, '0')}`;
      const productId = `${profile.catalog.productIdPrefix}-${String(catIdx + 1).padStart(2, '0')}${String(famIdx + 1).padStart(2, '0')}${picks[0]?.idx ?? 0}`;
      const doc = {
        _id: sku, schemaVersion: SCHEMA_VERSION, productId, sku, retailerId: profile.id, category: c.id,
        name: fill(cfg.nameTemplate, rec),
        title: fill(cfg.titleTemplate || cfg.nameTemplate, rec),
        brand: rec.brand, brandGenericDesignation: rec.brandGenericDesignation,
        ...(rec.activeIngredient ? { activeIngredient: rec.activeIngredient } : {}),
        manufacturer: rec.manufacturer,
        description: fill(cfg.descriptionTemplate, rec),
        attributes: rec.attributes || {},
        handlingFlags: rec.handlingFlags || [],
        status: 'active',
        sources: sourcesFor(profile, n, syncedAt),
        updatedAt: syncedAt,
      };
      const ext = profile.sourceOfRecord?.externalId;
      if (ext) doc[ext.field] = externalIdFor(profile, n);
      const problems = validateProduct(profile, doc);
      if (problems.length) throw new Error(`Generated invalid product ${sku}: ${problems.join('; ')}`);
      products.push(doc);
      internal.set(sku, { basePrice: (family._basePrice || 10) * (rec._price || 1) });
    }
  });

  const offers = [];
  const synthAcct = profile.accountData?.synthetic;
  const accounts = profile.personas.filter((p) => profile.roles[p.role]?.accountFields).map((p) => p.accountId);
  if (synthAcct) {
    const totalW = synthAcct.statuses.reduce((s, x) => s + x.weight, 0);
    for (const accountId of accounts) {
      const factor = synthAcct.accountPriceFactors?.[accountId] ?? 1;
      for (const prod of products) {
        let r = random() * totalW, status = synthAcct.statuses[0];
        for (const s of synthAcct.statuses) { if ((r -= s.weight) < 0) { status = s; break; } }
        offers.push({
          _id: `${accountId}:${prod.sku}`, schemaVersion: SCHEMA_VERSION, accountId, sku: prod.sku, productId: prod.productId,
          price: Math.round(internal.get(prod.sku).basePrice * factor * (0.95 + random() * 0.1) * 100) / 100,
          currency: profile.catalog.currency,
          inventoryStatus: status.value,
          quantityBand: status.bands[Math.floor(random() * status.bands.length)],
          effectiveAt: new Date(syncedAt.getTime() + Math.floor(random() * 86400000 * 10)),
          source: profile.accountData.sourceSystem,
        });
      }
    }
  }
  // Synthetic account reorder lists (account-specific, restricted like offers).
  const accountLists = [];
  const reorderCfg = profile.accountData?.reorder;
  if (reorderCfg) {
    for (const accountId of accounts) {
      const ar = rng(seed + accountId.length * 131 + accountId.charCodeAt(accountId.length - 1));
      const picked = new Set();
      while (picked.size < Math.min(reorderCfg.itemsPerAccount, products.length)) picked.add(products[Math.floor(ar() * products.length)].sku);
      accountLists.push({
        _id: `${accountId}:reorder`, schemaVersion: SCHEMA_VERSION, accountId, type: 'reorder',
        items: [...picked].map((sku, i) => ({ sku, lastOrderedAt: new Date(syncedAt.getTime() - (i + 1) * 3 * 86400000), lastQuantity: 1 + Math.floor(ar() * 12), timesOrdered: 2 + Math.floor(ar() * 20) })),
        source: 'Order history (simulated)',
      });
    }
  }
  return { products, offers, accountLists, stats: { requested: count, generated: products.length, capacity, perCategory: alloc } };
}
