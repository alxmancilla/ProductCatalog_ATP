import { readFileSync, existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
export const PROFILES_DIR = join(ROOT, 'profiles');

const REQUIRED = ['id', 'retailer', 'catalog', 'commonAttributes', 'categories', 'identifierFields',
  'roles', 'personas', 'visibility', 'discoveryExamples'];

export function loadProfile(profileId = process.env.PROFILE || 'masters-pharma') {
  const dir = join(PROFILES_DIR, profileId);
  const file = join(dir, 'profile.json');
  if (!existsSync(file)) throw new Error(`Retailer profile not found: ${file}`);
  const profile = JSON.parse(readFileSync(file, 'utf8'));
  const problems = validateProfile(profile);
  if (problems.length) throw new Error(`Invalid profile ${profileId}:\n - ${problems.join('\n - ')}`);
  profile._dir = dir;
  return profile;
}

export function loadSynthetic(profile) {
  return JSON.parse(readFileSync(join(profile._dir, profile.syntheticDataFile || 'synthetic.json'), 'utf8'));
}

export function validateProfile(p) {
  const problems = REQUIRED.filter((k) => p[k] === undefined).map((k) => `missing "${k}"`);
  if (problems.length) return problems;
  if (!p.retailer.name) problems.push('retailer.name is required');
  if (!p.catalog.skuPattern) problems.push('catalog.skuPattern is required');
  const ids = new Set();
  for (const c of p.categories) {
    if (!c.id || !c.label) problems.push('every category needs id and label');
    if (ids.has(c.id)) problems.push(`duplicate category ${c.id}`);
    ids.add(c.id);
  }
  for (const persona of p.personas) {
    if (!p.roles[persona.role]) problems.push(`persona ${persona.id} references unknown role ${persona.role}`);
    if (p.roles[persona.role]?.accountFields && !persona.accountId) problems.push(`persona ${persona.id} needs accountId`);
  }
  if (!p.personas.some((x) => !p.roles[x.role]?.accountFields)) problems.push('at least one public persona is required');
  for (const f of p.visibility.restrictedFields || []) {
    if (p.visibility.publicProductFields.includes(f.key)) problems.push(`restricted field ${f.key} is also listed as public`);
  }
  return problems;
}

export const categoryById = (p, id) => p.categories.find((c) => c.id === id);

/** Facet definitions that apply for the current category (adaptive filters). */
export function facetFieldsFor(p, categoryId) {
  const common = p.commonAttributes.filter((a) => a.facet).map((a) => ({ key: a.key, label: a.label, path: a.path }));
  const facets = [{ key: 'category', label: 'Category', path: 'category' }, ...common];
  const cat = categoryId && categoryById(p, categoryId);
  if (cat) {
    for (const a of cat.attributes.filter((x) => x.facet && x.type !== 'number')) {
      facets.push({ key: `attributes.${a.key}`, label: a.label, path: `attributes.${a.key}` });
    }
  }
  return facets;
}

/** All facetable attribute paths across categories (used for index generation). */
export function allFacetPaths(p) {
  const set = new Set(['category', ...p.commonAttributes.filter((a) => a.facet).map((a) => a.path)]);
  for (const c of p.categories) for (const a of c.attributes) if (a.facet && a.type !== 'number') set.add(`attributes.${a.key}`);
  return [...set];
}

/** Weighted lexical search paths: common + category attributes. */
export function searchPaths(p) {
  const m = new Map();
  for (const a of p.commonAttributes) if (a.search) m.set(a.path, a.search);
  for (const c of p.categories) for (const a of c.attributes) if (a.search) {
    const path = `attributes.${a.key}`;
    m.set(path, Math.max(m.get(path) || 0, a.search));
  }
  return [...m.entries()].map(([path, boost]) => ({ path, boost }));
}

export const autocompletePaths = (p) => p.commonAttributes.filter((a) => a.autocomplete).map((a) => a.path);

/** Public-safe subset of the profile sent to the browser. */
export function publicProfile(p) {
  const { synthetic, _dir, accountData, ...rest } = p;
  return {
    ...rest,
    personas: p.personas.map(({ id, label, role, description }) => ({ id, label, role, description,
      roleLabel: p.roles[role].label, accountFields: !!p.roles[role].accountFields })),
    accountDataSource: accountData?.sourceSystem,
    reorder: accountData?.reorder || null,
  };
}
