# Retailer Profile Guide — reusing the demo for another catalog

The application code is shared. Everything retailer-specific is in `profiles/<id>/`:

| File | Purpose |
| --- | --- |
| `profile.json` | Retailer identity, categories, attributes, search weights, facets, synonyms, personas/roles, public vs restricted fields, example queries, content guardrails |
| `synthetic.json` | Templates used to generate **fictional** products and account offers at any scale |

Select a profile with `PROFILE=<id>`; without it, `northwind-outdoor` is used. `profiles/northwind-outdoor/` is a fictional outdoor-gear retailer that proves the same code works for a non-pharmaceutical catalog with different categories, roles, and restricted fields. Northwind shows member price and pickup availability only; it has no quantity band. It has 8 categories and hand-written family descriptions (see `_story` below), so it also works as the Voyage AI / Atlas Search showcase (`docs/DEMO_SCRIPT_NORTHWIND_VOYAGE.md`).

## Steps to onboard a new retailer (≈1–2 hours for a demo)

1. **Copy** `profiles/northwind-outdoor` to `profiles/<new-id>` (it is the smaller example).
2. **`retailer`**: name, tagline, audience note, disclaimer (always state data is fictional).
3. **`catalog`**: `targetScale`, `defaultSeedCount`, `currency`, `skuPrefix`, `skuPattern` (regex used for exact-lookup detection *and* the schema validator), `productIdPrefix`.
4. **`commonAttributes`**: shared fields. `search` = lexical boost, `autocomplete` = type-ahead, `facet` = filter.
5. **`categories[]`**: `id`, `label`, `weight` (share of generated data), `attributes[]` with `facet`, `required` (enforced by the validator), `search` boost, `type: "number"` (not faceted).
6. **`synonyms`**: equivalent term groups. These are loaded into the Atlas Search `synonyms` collection.
7. **`semanticHints`**: optional. Used **only** by the simulated local embedder and for "matched concepts" explanations. Real Voyage embeddings don't need them.
8. **`vectorFilterFields`**: fields indexed as `filter` in the vector index (structured pre-filters for `$vectorSearch`).
9. **`contentPolicy.semanticBlockedTerms`**: phrases that semantic search refuses (Masters blocks clinical/substitution intent). Leave empty if not needed.
10. **`roles` / `personas`**: a role with `accountFields: true` can see restricted fields. Each such persona needs a fictional `accountId`.
    - **`identity`** (used with `AUTH_MODE=oidc`): `claims` names the token claims for `accountId`, `status` and `name`; `statusRoles` maps status values to roles (Masters: `verified` → `licensed-buyer`, `pending` → `pending-registration`); `unmappedRole` (a role without account fields) applies to any other status or a missing account ID. Personas are not used in this mode.
11. **`visibility`**: `publicProductFields` is the whitelist returned to everyone. `restrictedFields` lists the account-specific fields returned only to entitled roles. The fields themselves come from the `offers` collection. Profile validation rejects a field that is listed both ways.
12. **`discoveryExamples`**: chips shown in the UI. The `semantic[].expect` entries also serve as the evaluation set (`uv run scripts/eval_semantic.py`), so give each query an expected `category`, `anyFlag` or `attribute`. The Explain mode lesson cards (`public/learn.js`) reuse these examples and `rag.exampleQuestions` for their "Try this" lists. Put a good short keyword first in `keyword`, and include a misspelled keyword (as Northwind does with `hedlamp`) to show typo tolerance. The Atlas Search lesson picks a misspelling from a short built-in list (`hedlamp`, `sleping`, `atorvastatn`); add your own spelling to that list in `lesson()`.
13. **`synthetic.json`**: per category, `families` (base products) × `pools` (variant dimensions such as size, pack, or maker), along with `nameTemplate` and `descriptionTemplate` (`{field}` / `{attributes.x}`). `_basePrice` and `_priceFactor` only feed synthetic offers and are never stored on products. Capacity = families × pool sizes. The generator reports an error if you ask for more.
    - Any family key starting with `_` is available to templates but never stored as its own field. Northwind uses `_line` (product line) and `_story` (a sentence or two of natural-language copy, used as `"{_story} {_line} …"` in `descriptionTemplate`). Rich, everyday wording in descriptions is what lets vector search and the reranker beat keyword search; attribute-only descriptions mostly repeat the name.
    - A family can override a category pool (e.g. Northwind's hydration vest uses `pools.volume` = `5 L` / `12 L` instead of the pack sizes).
    - With the simulated local embedder, `semanticHints` terms match as substrings, so a product name like "River…" counts toward a "river" concept. If a `discoveryExamples.semantic` test picks the wrong category, check the stories and names for hint words.
14. Run `PROFILE=<new-id> uv run scripts/eval_semantic.py` and `PROFILE=<new-id> uv run python -m catalog_demo.server`. `uv run pytest` checks the shipped profiles; add tests for your profile next to `tests/test_catalog.py` if you need them.
15. For Atlas: `uv run scripts/print_indexes.py`, then `uv run scripts/seed.py`, then `uv run scripts/create_indexes.py`.


### Shopper-experience settings
- `synthetic.json → categories.<id>.titleTemplate`: the shopper-facing **title** of a product family, without pack details (for example `{activeIngredient} {attributes.strength} {attributes.dosageForm}`). The SKU-level `name` keeps the full detail.
- `search.collapseField` (default `productId`): how results are grouped into families. The family page builds its selectors automatically from attributes that vary within the family.
- `categories[].icon` (`tablet`, `box`, `vial`, `tube`, `syringe`, `tent`, `boot`, `pack`, `bag`, `jacket`, `stove`, `drop`, `lamp`) and `categories[].documents` (document types listed on the family page).
- `accountData.reorder` (`label`, `itemsPerAccount`): the account reorder list, gated like other account data.
- `pricing` (optional): `listPrice` (`field`, `markup` over the base price, `label`, `memberLabel`) gives every product a public price, shown to everyone, with members' offer prices shown as a saving; add the field to `publicProductFields`. `unitPrice` (`countFrom`: attribute paths holding the pack count, `unitLabelFrom`, `defaultUnit`) shows a price per tablet / dose / unit.
- `catalog.ndc` (optional, `field`, `label`, `labelerPrefix`): generate a fictional NDC per product and treat it as an identifier; also add the field to `identifierFields` and `publicProductFields`. Lookups accept it with or without dashes.
- `synthetic.json → categories.<id>.pools.<pool>.priceFactors`: per-value price multipliers (e.g. `{"4-person": 1.4}`), so variants of one family are priced differently.
- `ordering.guestCheckout: true`: guests get a browser-scoped cart at list price (needs `pricing.listPrice`). `ordering.quickOrder` (`enabled`, `label`, `hint`, `maxLines`): the paste-a-list order pad for wholesale buyers.
- `ordering`: the buy button and the cart. `enabled` (needs a `fulfillment` section, because a cart reserves stock), `label` ("Add to cart" / "Add to order"), `cartLabel`, `checkoutLabel`, `disabledReason` (shown to personas who can't buy: only roles with `accountFields` can), `note` (what the demo checkout doesn't do), `maxLines` (cart size, enforced by the validator), `cartTtlHours` (abandoned carts expire), `orderPrefix` (order numbers). With `enabled: false` the button stays disabled with `disabledReason`.
- `fulfillment` (optional, enables available to promise): `timezone` (cut-offs are store-local), `locations[]` with `id`, `name`, `type` (`store` / `warehouse`), `onlineEnabled`, `pickup`, `shipFrom`, `safetyStock`, `transitDays: [min, max]` (business days), `shipCutoff` / `pickupCutoff` (`"HH:MM"`), `pickupCapacity` (pickup reservations per day); `holdMinutes` (how long a reservation holds stock before the TTL index expires it; default 15); `lowStockThreshold`; `collection` (default `inventory`); `shipLabel` (default "Ship to home"; Masters uses "Delivery"); `requiresAccount: true` to treat availability and delivery dates as restricted data (only roles with `accountFields` see them). A delivery-only retailer (no `pickup` locations, like Masters) shows no pickup promise. Give a persona a `homeStore` (a pickup location id). To make the summary filterable, add a common attribute `{"key": "pickupStores", "label": "Pickup today at", "path": "availability.pickupStores", "facet": true}`, add `availability.pickupStores` to `vectorFilterFields` and `availability` to `publicProductFields`. See the README's ATP section.
- `embedding.leadAttributes` / `embedding.flagPhrases`: which attributes lead the embedding text, and plain-language phrases for handling flags. The phrases also power "Narrow down" suggestions.

## Example: adding a category attribute through configuration only

To let Masters buyers filter Ancillary Supplies by sterility method, add the attribute to the category:

```json
{ "key": "sterilization", "label": "Sterilization", "facet": true, "search": 1 }
```

…and give the relevant family or pool a value in `synthetic.json`:

```json
"attributes": { "supplyType": "Syringe", "material": "…", "sterilization": "EO gas" }
```

You do not need to change any code. The UI facet, the Atlas Search `token` mapping, the lexical search path, the detail-page row, and the embedding text all come from the profile. Existing documents without the field stay valid because the validator only requires attributes marked `required`. Mark it `required` only after you backfill the field. To add a whole new **category**, add it to `categories[]` and add a matching generator under `synthetic.json → categories`.

## What NOT to put in a profile

- Real customer, patient, price or inventory data; another retailer's proprietary content.
- Production authorization logic. The profile describes *what* is restricted. *Who* is entitled must come from the retailer's identity and entitlement system (see the production notes in the README).
