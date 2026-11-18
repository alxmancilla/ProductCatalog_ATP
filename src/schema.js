/**
 * Schema rules generated from the retailer profile.
 * Core fields are strictly typed; category-specific attributes are validated per category
 * (required keys only), so new attributes can be added without a migration.
 */
/** Bump when the product document shape changes; readers/migrations branch on it (schema-versioning pattern). */
export const SCHEMA_VERSION = 1;
export const CORE_REQUIRED = ['_id', 'schemaVersion', 'productId', 'sku', 'retailerId', 'category', 'name', 'description', 'attributes', 'status', 'updatedAt'];

export function buildJsonSchema(profile) {
  return {
    $jsonSchema: {
      bsonType: 'object',
      required: CORE_REQUIRED,
      properties: {
        _id: { bsonType: 'string' },
        schemaVersion: { bsonType: 'int', minimum: 1 },
        productId: { bsonType: 'string' },
        sku: { bsonType: 'string', pattern: profile.catalog.skuPattern },
        retailerId: { enum: [profile.id] },
        category: { enum: profile.categories.map((c) => c.id) },
        name: { bsonType: 'string', minLength: 3 },
        description: { bsonType: 'string' },
        brand: { bsonType: 'string' },
        manufacturer: { bsonType: 'string' },
        handlingFlags: { bsonType: 'array', items: { bsonType: 'string' } },
        attributes: { bsonType: 'object' },
        status: { enum: ['active', 'discontinued', 'draft'] },
        updatedAt: { bsonType: 'date' },
        embedding: { bsonType: ['array', 'binData'] }, // binData = BSON float32 vector (default storage)
        ...(profile.sourceOfRecord?.externalId
          ? { [profile.sourceOfRecord.externalId.field]: { bsonType: 'string', pattern: `^\\d{${profile.sourceOfRecord.externalId.padTo}}$` } }
          : {}),
      },
      oneOf: profile.categories.map((c) => ({
        properties: {
          category: { enum: [c.id] },
          attributes: { bsonType: 'object', required: c.attributes.filter((a) => a.required).map((a) => a.key) },
        },
      })),
    },
  };
}

/** Same rules, evaluated in-process (used by seeding and mock mode). Returns a list of problems. */
export function validateProduct(profile, doc) {
  const problems = CORE_REQUIRED.filter((k) => doc[k] === undefined || doc[k] === null || doc[k] === '').map((k) => `missing ${k}`);
  if (doc.sku && !new RegExp(profile.catalog.skuPattern).test(doc.sku)) problems.push(`sku ${doc.sku} does not match ${profile.catalog.skuPattern}`);
  const cat = profile.categories.find((c) => c.id === doc.category);
  if (!cat) problems.push(`unknown category ${doc.category}`);
  else for (const a of cat.attributes.filter((x) => x.required)) {
    if (doc.attributes?.[a.key] === undefined) problems.push(`category ${cat.id} requires attributes.${a.key}`);
  }
  const ext = profile.sourceOfRecord?.externalId;
  if (ext && doc[ext.field] !== undefined && !new RegExp(`^\\d{${ext.padTo}}$`).test(doc[ext.field])) problems.push(`${ext.field} must be ${ext.padTo} digits`);
  if (doc.handlingFlags && !Array.isArray(doc.handlingFlags)) problems.push('handlingFlags must be an array');
  for (const k of (profile.visibility.restrictedFields || []).map((f) => f.key)) {
    if (k in doc) problems.push(`restricted field "${k}" must not be stored on the public product document`);
  }
  return problems;
}

/** Validator for account-specific offers (restricted price/availability projection). */
export function buildOffersJsonSchema(profile) {
  const statuses = (profile.accountData?.synthetic?.statuses || []).map((x) => x.value);
  return {
    $jsonSchema: {
      bsonType: 'object',
      required: ['_id', 'schemaVersion', 'accountId', 'sku', 'price', 'currency', 'inventoryStatus', 'effectiveAt'],
      properties: {
        _id: { bsonType: 'string' },
        schemaVersion: { bsonType: 'int', minimum: 1 },
        accountId: { bsonType: 'string', minLength: 1 },
        sku: { bsonType: 'string', pattern: profile.catalog.skuPattern },
        productId: { bsonType: 'string' },
        price: { bsonType: ['double', 'int', 'long', 'decimal'], minimum: 0 },
        currency: { bsonType: 'string', pattern: '^[A-Z]{3}$' },
        inventoryStatus: statuses.length ? { enum: statuses } : { bsonType: 'string' },
        quantityBand: { bsonType: 'string' },
        effectiveAt: { bsonType: 'date' },
        source: { bsonType: 'string' },
      },
    },
  };
}

/**
 * Validator for account lists (e.g. reorder list). The embedded items array is BOUNDED (maxItems):
 * full order history belongs in its own collection; this document holds a computed top-N list.
 */
export function buildAccountListsJsonSchema(profile) {
  const max = Math.max(50, profile.accountData?.reorder?.itemsPerAccount || 0);
  return {
    $jsonSchema: {
      bsonType: 'object',
      required: ['_id', 'schemaVersion', 'accountId', 'type', 'items'],
      properties: {
        _id: { bsonType: 'string' },
        schemaVersion: { bsonType: 'int', minimum: 1 },
        accountId: { bsonType: 'string', minLength: 1 },
        type: { enum: ['reorder', 'favorites'] },
        source: { bsonType: 'string' },
        items: {
          bsonType: 'array', maxItems: max,
          items: {
            bsonType: 'object', required: ['sku'],
            properties: {
              sku: { bsonType: 'string', pattern: profile.catalog.skuPattern },
              lastOrderedAt: { bsonType: 'date' },
              lastQuantity: { bsonType: 'int', minimum: 0 },
              timesOrdered: { bsonType: 'int', minimum: 0 },
            },
          },
        },
      },
    },
  };
}
