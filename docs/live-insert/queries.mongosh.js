// Live insert demo: add one product, then find it four ways.
// Run in mongosh (or the Atlas UI / Compass mongosh shell) connected to the demo cluster:
//   mongosh "$MONGODB_URI" docs/live-insert/queries.mongosh.js        (runs every step)
// or paste the steps one at a time during the session.

use('catalog_demo_northwind_outdoor');

// The app uses versioned (blue/green) index names; read the live ones from the pointer.
const active = db.catalog_meta.findOne({ _id: 'activeIndexes' });
print(`search index: ${active.search} · vector index: ${active.vector} (${active.vectorMode})`);

// ── 1. Insert ─────────────────────────────────────────────────────────────────
// No vector in the document: the autoEmbed index embeds `embeddingText` with Voyage AI on insert.
// The $jsonSchema validator checks it (required fields, SKU pattern, `output` required for lighting).
db.products.insertOne({
  _id: 'NW-100321', schemaVersion: NumberInt(1), productId: 'NWP-08032', sku: 'NW-100321',
  listPrice: 59.95,  // public price (guests see it; members would see their offer price)
  retailerId: 'northwind-outdoor', category: 'lighting',
  name: 'Northwind Firefly Solar Lantern — Sage', title: 'Northwind Firefly Solar Lantern',
  brand: 'Northwind', brandGenericDesignation: 'Core', manufacturer: 'Cedarline',
  description: 'Collapses flat to slide into a pack, then pops up into a soft, glare-free glow you can hang from the ceiling of your shelter. '
    + 'A built-in solar panel charges it on the hike in, and the USB-C port turns it into a power bank for a GPS or smartphone. '
    + 'Firefly lantern, 300 lumens, solar + USB-C. Made by Cedarline.',
  attributes: { output: '300 lumens', power: 'Solar + USB-C', color: 'Sage' },
  handlingFlags: ['Rechargeable', 'Waterproof'],
  status: 'active',
  sources: {
    erp: { system: 'ERP item master (simulated)', itemId: 'ERP-100321', syncedAt: '2026-12-16T15:00:00Z' },
    pim: { system: 'Catalog/PIM (simulated)', contentVersion: 1, syncedAt: '2026-12-16T15:00:00Z' },
  },
  availability: { pickupStores: ['Boulder', 'Denver'], shipToHome: true },
  embeddingText: 'Handling: Rechargeable; Waterproof. Product: Northwind Firefly Solar Lantern — Sage. Category: Headlamps. Type: Core. '
    + 'Brightness: 300 lumens. Power: Solar + USB-C. Color: Sage. Collapses flat to slide into a pack, then pops up into a soft, glare-free glow '
    + 'you can hang from the ceiling of your shelter. A built-in solar panel charges it on the hike in, and the USB-C port turns it into a power '
    + 'bank for a GPS or smartphone. Firefly lantern, 300 lumens, solar + USB-C. Made by Cedarline.',
  updatedAt: new Date(),
});

// Stock per location (optional, so the product page shows a buy box and pickup promise).
// ATP = on hand − reserved − safety stock, 0 where the location isn't online-enabled.
const stock = [['BOU', 6, 2, true], ['DEN', 4, 2, true], ['FTC', 3, 1, false], ['SLC', 20, 0, true]];
db.inventory.insertMany(stock.map(([loc, onHand, safetyStock, onlineEnabled]) => ({
  _id: `${loc}:NW-100321`, schemaVersion: NumberInt(1), sku: 'NW-100321', productId: 'NWP-08032', locationId: loc,
  onHand: NumberInt(onHand), reserved: NumberInt(0), safetyStock: NumberInt(safetyStock), onlineEnabled,
  atp: NumberInt(onlineEnabled ? onHand - safetyStock : 0), updatedAt: new Date(),
})));

// Keyword search and browse run on the derived `product_families` collection (one doc per product).
// To make the new product show up there (Atlas Search tab, Smart search keywords, category counts),
// rebuild it from a terminal:
//   MONGODB_URI_PUBLIC= MONGODB_URI_ACCOUNT= MONGODB_URI_WRITER= uv run scripts/build_families.py

// ── 2. Exact lookup (immediate: B-tree _id index, no search index involved) ──────
printjson(db.products.find({ _id: 'NW-100321' }, { name: 1, category: 1, attributes: 1 }).toArray());

// Search indexes update asynchronously (usually a few seconds; autoEmbed also calls Voyage AI).
// If steps 3–4 return nothing yet, wait a moment and run them again.

// ── 3. Atlas Search: by words, with a typo ───────────────────────────────────────
printjson(db.products.aggregate([
  { $search: { index: active.search, compound: { should: [
    { text: { query: 'solar lantern', path: ['name', 'description'] } },
    { text: { query: 'solar lantrn', path: ['name', 'description'], fuzzy: { maxEdits: 1, prefixLength: 1 } } },
  ] } } },
  { $limit: 3 },
  { $project: { _id: 1, name: 1, score: { $meta: 'searchScore' } } },
]).toArray());

// ── 4. Vector Search: by meaning. None of these words are in the product's text. ─
// With autoEmbed, send the query as text: Atlas embeds it with the index's model.
printjson(db.products.aggregate([
  { $vectorSearch: {
    index: active.vector, path: 'embeddingText',
    query: 'something to light up my campsite at night and recharge my mobile',
    filter: { status: { $eq: 'active' } },
    numCandidates: 200, limit: 5,
  } },
  { $project: { _id: 1, name: 1, score: { $meta: 'vectorSearchScore' } } },
]).toArray());

// ── 5. Cleanup after the session ─────────────────────────────────────────────────
// db.products.deleteOne({ _id: 'NW-100321' });
// db.inventory.deleteMany({ sku: 'NW-100321' });
// then rerun build_families.py (above) to drop the product's family document.
