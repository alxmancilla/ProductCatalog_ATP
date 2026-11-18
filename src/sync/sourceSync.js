import { validateProduct, SCHEMA_VERSION } from '../schema.js';
import { embeddingText, sha1 } from '../text.js';

/**
 * Source-of-record sync (e.g. SAP S/4HANA material master → Atlas `products`).
 * Pure planning logic: maps delta records with the profile's fieldMap, merges onto the existing
 * document, validates, and decides which products need re-embedding. The caller applies the plan
 * (bulkWrite in Atlas; printed in dry-run). Nothing here talks to SAP.
 */

function setPath(obj, path, value) {
  const parts = path.split('.');
  let o = obj;
  for (const p of parts.slice(0, -1)) o = o[p] ??= {};
  o[parts.at(-1)] = value;
}

export function mapSourceRecord(profile, rec) {
  const sor = profile.sourceOfRecord;
  if (!sor) throw new Error(`Profile ${profile.id} has no sourceOfRecord`);
  const ext = sor.externalId;
  const out = {};
  for (const [src, target] of Object.entries(sor.fieldMap)) {
    if (rec[src] === undefined || rec[src] === '') continue;
    const [path, type] = target.split(':');
    let v = rec[src];
    if (type === 'number') v = Number(v);
    else if (type === 'list') v = String(v).split('|').map((s) => s.trim()).filter(Boolean);
    else v = String(v).trim();
    setPath(out, path, v);
  }
  if (out[ext.field]) out[ext.field] = out[ext.field].padStart(ext.padTo, '0');
  if (out.sku) out.sku = out.sku.toUpperCase();
  return { patch: out, key: out[ext.field], deleted: String(rec[sor.deletionFlagField] || '').toUpperCase() === 'X' };
}

function deepMerge(base, patch) {
  const out = { ...base };
  for (const [k, v] of Object.entries(patch)) {
    out[k] = v && typeof v === 'object' && !Array.isArray(v) && !(v instanceof Date) ? deepMerge(base?.[k] || {}, v) : v;
  }
  return out;
}

/**
 * @param getExisting async (externalId) => existing product document or null
 * @returns {{ upserts, deactivations, rejected, unchanged, reembed }}
 */
export async function planSourceSync(profile, records, getExisting, { now = new Date() } = {}) {
  const sor = profile.sourceOfRecord;
  const ext = sor.externalId;
  const plan = { upserts: [], deactivations: [], rejected: [], unchanged: [], reembed: [] };
  for (const rec of records) {
    const { patch, key, deleted } = mapSourceRecord(profile, rec);
    if (!key) { plan.rejected.push({ record: rec, problems: [`missing ${Object.keys(sor.fieldMap).find((k) => sor.fieldMap[k] === ext.field)}`] }); continue; }
    const existing = await getExisting(key);
    if (deleted) {
      if (existing) plan.deactivations.push({ _id: existing._id, [ext.field]: key, set: { status: 'discontinued', updatedAt: now, [`sources.${sor.key}.syncedAt`]: now } });
      else plan.rejected.push({ record: rec, problems: ['deletion flag for a material that is not in the catalog'] });
      continue;
    }
    const base = existing || {
      schemaVersion: SCHEMA_VERSION, retailerId: profile.id, status: 'active', attributes: {}, handlingFlags: [],
      productId: `${profile.catalog.productIdPrefix}-9${key.slice(-6)}`,
    };
    const doc = deepMerge(base, patch);
    doc._id = existing?._id || doc.sku;
    doc.sources = { ...(existing?.sources || {}), [sor.key]: { ...(existing?.sources?.[sor.key] || {}), system: sor.label, materialNumber: key, materialType: rec.MTART || sor.materialType, plant: sor.plant, salesOrg: sor.salesOrg, syncedAt: now } };
    doc.updatedAt = now;
    const { embedding, embeddingMeta, ...forValidation } = doc;
    const problems = validateProduct(profile, forValidation);
    if (problems.length) { plan.rejected.push({ record: rec, sku: doc.sku, problems }); continue; }
    const hash = sha1(embeddingText(profile, doc));
    const contentChanged = !existing || existing.embeddingMeta?.sourceHash !== hash;
    const fieldsChanged = !existing || Object.keys(patch).some((k) => JSON.stringify(existing[k]) !== JSON.stringify(doc[k]));
    if (!fieldsChanged) { plan.unchanged.push(doc.sku); continue; }
    plan.upserts.push({ doc, op: existing ? 'update' : 'insert', reembed: contentChanged });
    if (contentChanged) plan.reembed.push(doc.sku);
  }
  return plan;
}
