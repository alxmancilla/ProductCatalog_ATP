# Live insert: add a product and find it

A beat for the live session. You add one product, and within about 10 seconds it can be found by item number, by words (even with a typo) and by meaning. You don't write any embedding code and don't touch any index.

| File | Use it for |
|---|---|
| `queries.mongosh.js` | Everything in mongosh: insert the product (+ stock), then the queries. Paste step by step, or run the whole file. |
| `firefly-lantern.json` | The same product as Extended JSON, to paste into **Compass → products → Add data → Insert document** or the Atlas UI. |

The product is the **Northwind Firefly Solar Lantern** (`NW-100321`, family `NWP-08032`, category Headlamps). Its copy deliberately avoids the words *campsite*, *night*, *recharge* and *mobile*, so the vector query matches on meaning only.

## Run of show (≈2 min)

1. **Before:** in the app, Smart search `NW-100321` → *No active product has identifier "NW-100321"*.
2. **Insert:** paste step 1 of `queries.mongosh.js` (product + stock). "No vector in the document. The `autoEmbed` index calls Voyage AI on insert, and the `$jsonSchema` validator checks the document first."
3. **Refresh the families** in a terminal, so keyword search and browse see the new product:
   ```bash
   MONGODB_URI_PUBLIC= MONGODB_URI_ACCOUNT= MONGODB_URI_WRITER= uv run scripts/build_families.py
   ```
4. **Find it** (wait ~10 s for the search indexes):

   | Where | Query | Expected (tested Dec 16 2026) |
   |---|---|---|
   | Smart search | `NW-100321` | the lantern, exact lookup (works immediately, no search index) |
   | Atlas Search tab | `solar lantrn` | #1: the typo is tolerated |
   | Describe it tab | `something to light up my campsite at night and recharge my mobile` | #1 (similarity ≈ 0.82; next best ≈ 0.77) |
   | Ask tab | `Do you have a light that can also charge my phone?` | the answer cites `NW-100321` |
   | Product page | open it as Alex | *Pickup today at Boulder — 4 available* |
   | mongosh | steps 3–4 of the script | the same results straight from `$search` / `$vectorSearch` |

5. **Say:** "The application didn't change. We wrote one document. Atlas made it searchable by words and by meaning, and the same filters, access rules and stock promise apply to it."

## Notes

- If you skip step 3, the vector, SKU and Ask queries still find it. Keyword search doesn't: Smart search falls back to "No keyword matches — closest by meaning", and the Atlas Search tab returns nothing.
- Inserting twice fails with a duplicate-key error on `_id`. Clean up first if you rehearse.
- **Cleanup** (afterwards, or before a rehearsal):
  ```js
  db.products.deleteOne({ _id: 'NW-100321' }); db.inventory.deleteMany({ sku: 'NW-100321' });
  ```
  then rerun `build_families.py`.
- The validator expects `updatedAt` as a date and `schemaVersion` as an int; the JSON file uses `$date` / `$numberInt` for that. Compass inserts the product only. Add the stock with the `insertMany` part of the script, or the product page shows *No inventory*.
