# Security & Operations: least-privilege users and blue/green search indexes

## 1. Database-enforced access boundary

The application decides *who* is entitled (demo persona, or a verified identity in production). **MongoDB enforces *what* each connection can read**, so a bug in application code cannot leak account data to an anonymous request.

| DB user | Role | Privileges (demo DB only, scoped to the cluster) | Used by |
|---|---|---|---|
| `catalog_public_app` | custom `catalogPublicRead` | `find` on `products`, `product_families`, `catalog_meta` | App: every catalog, search, vector and hybrid query |
| `catalog_account_app` | custom `catalogAccountRead` | `find` on `products`, `product_families`, `offers`, `account_lists`, `catalog_meta` | App: only after an entitled persona is resolved (offers, family `$lookup`, reorder list) |
| `catalog_writer` | `readWrite` + `dbAdmin` on the demo DB | Write data, validators, B-tree and search indexes | `seed.py`, `sap_sync.py`, `create_indexes.py` |

The app opens **two connection pools** (`catalog_demo/engines/atlas.py`). Verified on Atlas (`uv run scripts/atlas_smoke.py`):
- `catalog_public_app` reading `offers` → `Unauthorized`.
- `catalog_account_app` writing anything → `Unauthorized`.
- None of the three users can read other databases on the cluster.

Recreate with the Atlas CLI (Project Owner key). Store passwords only in `.env` or a secret manager:
```bash
DB=catalog_demo_masters_pharma
atlas customDbRoles create catalogPublicRead  --privilege "FIND@$DB.products,FIND@$DB.product_families,FIND@$DB.catalog_meta"
atlas customDbRoles create catalogAccountRead --privilege "FIND@$DB.products,FIND@$DB.product_families,FIND@$DB.offers,FIND@$DB.account_lists,FIND@$DB.catalog_meta"
# Existing roles: atlas customDbRoles update <role> --append --privilege "FIND@$DB.product_families"
atlas dbusers create -u catalog_public_app  -p "$(openssl rand -hex 18)" --role catalogPublicRead@admin  --scope DemoCluster
atlas dbusers create -u catalog_account_app -p "$(openssl rand -hex 18)" --role catalogAccountRead@admin --scope DemoCluster
```

**Adding a second profile's database** (e.g. `PROFILE=northwind-outdoor` → `catalog_demo_northwind_outdoor`). Each profile has its own database, so existing users get `Unauthorized` on it until you extend their roles:
```bash
DB2=catalog_demo_northwind_outdoor
atlas customDbRoles update catalogPublicRead  --append --privilege "FIND@$DB2.products,FIND@$DB2.product_families,FIND@$DB2.catalog_meta"
atlas customDbRoles update catalogAccountRead --append --privilege "FIND@$DB2.products,FIND@$DB2.product_families,FIND@$DB2.offers,FIND@$DB2.account_lists,FIND@$DB2.catalog_meta"
# --role replaces the user's roles, so list both databases:
atlas dbusers update catalog_writer --role "readWrite@$DB,dbAdmin@$DB,readWrite@$DB2,dbAdmin@$DB2"
```
With a single `MONGODB_URI` user, give that user `readWrite` + `dbAdmin` on `$DB2`. Then run `PROFILE=northwind-outdoor uv run scripts/seed.py` and `create_indexes.py`.

**Inventory (ATP) on Northwind.** The storefront reads `inventory`, `pickup_capacity` and (presenter view) `reservations`, so add `FIND@$DB2.inventory,FIND@$DB2.pickup_capacity,FIND@$DB2.reservations` to both `catalogPublicRead` and `catalogAccountRead`. The simulation and the change-stream worker write to `inventory`, `pickup_capacity`, `reservations`, `reservation_releases` (in transactions), `products`, `product_families` and `catalog_meta` (resume tokens), and open change streams on `inventory` and `reservations`, through `MONGODB_URI_INVENTORY` (falls back to `MONGODB_URI_WRITER`). For a tighter boundary, give it its own role:
```bash
atlas customDbRoles create catalogInventorySim --privilege "FIND@$DB2.inventory,UPDATE@$DB2.inventory,INSERT@$DB2.inventory,CHANGE_STREAM@$DB2.inventory,FIND@$DB2.pickup_capacity,UPDATE@$DB2.pickup_capacity,INSERT@$DB2.pickup_capacity,REMOVE@$DB2.pickup_capacity,FIND@$DB2.reservations,INSERT@$DB2.reservations,UPDATE@$DB2.reservations,REMOVE@$DB2.reservations,CHANGE_STREAM@$DB2.reservations,INSERT@$DB2.reservation_releases,FIND@$DB2.products,UPDATE@$DB2.products,FIND@$DB2.product_families,UPDATE@$DB2.product_families,INSERT@$DB2.product_families,REMOVE@$DB2.product_families,FIND@$DB2.catalog_meta,UPDATE@$DB2.catalog_meta,INSERT@$DB2.catalog_meta"
```
**Stock on Masters (restricted).** With `fulfillment.requiresAccount: true`, the app reads `inventory`, `reservations` and `pickup_capacity` through the **account** client, so only `catalogAccountRead` needs `FIND@$DB.inventory,FIND@$DB.reservations,FIND@$DB.pickup_capacity`; `catalogPublicRead` gets no access to stock at all, and the database enforces that boundary like it does for prices. (The coarse `availability` summary on product documents stays readable by the public user but is never returned to public personas.) The simulation, cart and change-stream writes use the inventory writer role below with `$DB` in place of `$DB2`.

**Merchandising (both profiles).** Each keyword search reads its pin rule, so `catalogPublicRead` needs `FIND@$DB.search_rules` (and `$DB2`). Edits to `synonyms` and `search_rules` go through the writer (`INSERT,REMOVE@….synonyms`, `FIND,INSERT,UPDATE,REMOVE@….search_rules`). The endpoints are on with demo personas and off with `AUTH_MODE=oidc` unless `MERCHANDISING=on`; in production they need their own business-user authorisation. Guest carts (Northwind) are identified only by a random browser token: fine for a demo, not an account.

**Cart and checkout (both profiles).** The cart endpoints run through the same inventory writer and also read and write `carts` and `orders`, and insert `reservation_releases` markers on remove and checkout. Add to that role: `FIND@$DB2.carts,INSERT@$DB2.carts,UPDATE@$DB2.carts,REMOVE@$DB2.carts,FIND@$DB2.orders,INSERT@$DB2.orders,FIND@$DB2.reservation_releases`. Masters now has `inventory`, `reservations`, `pickup_capacity` and these collections too (`$DB` instead of `$DB2`). The public and account roles don't need them: only entitled personas reach the cart, and only through the writer. `CART=off` removes the cart write endpoints.

Enabling pre-images on `reservations` (`collMod … changeStreamPreAndPostImages`) is done by `seed.py` with the writer (`dbAdmin`). In production the change-stream worker runs as its own process with this role, not inside the web app.
Set `INVENTORY_SIMULATION=off` to remove the write endpoints entirely.

**Production notes:**
- **One role pair per retailer database.** Custom roles name specific collections.
- **Credentials:** rotate them (`atlas dbusers update <user> -p …`), or use OIDC / AWS IAM authentication instead of passwords.
- **Same database for `offers` on purpose.** `offers` stays in the catalog database so the family page can `$lookup` it in one round trip (`$lookup` can't cross databases). The boundary is enforced per collection instead.
- **Entitlement still comes from identity.** The roles enforce *which connection* can read prices. Deciding *which account's* prices a user may see comes from verified identity: with `AUTH_MODE=oidc` the `accountId` is taken from the signed token, never from the client (section 3).

## 2. Blue/green search-index deployment

Search and vector index definitions are generated from the profile. Changing a definition (a new attribute, synonym mapping, analyzer or embedding dimension) rebuilds the index, and on a large catalog that takes time. To keep that out of the live path:

1. **Content-addressed names.** Each index is named `<base>_<sha1(definition)[0:8]>`, for example `catalog_search_77c8502d`. An unchanged definition is a no-op.
2. **Build alongside.** `uv run scripts/create_indexes.py` creates the new version *next to* the live one, and the live one keeps serving.
3. **Cut over when ready.** Once the new version is `READY` and queryable, the script writes a single pointer document, `catalog_meta.activeIndexes = { search, vector, previous, activatedAt, embeddingModel, dims }`. If a build fails or times out, the pointer is **not** switched.
4. **Apps follow the pointer.** Each app instance re-reads it every `INDEX_POINTER_REFRESH_MS` (default 30 s), and all query builders use the active names.
5. **Retention and rollback.** The previous version is kept. `--rollback` flips back instantly with no rebuild; `--prune` drops everything except the active versions once you're satisfied. `--status` lists versions and the pointer.

Both implementations compute the same index names and share the same pointer document, so indexes deployed by one are used by the other.

Rehearsed on Atlas (M20, MongoDB 9.0.7): continuous keyword + vector queries ran through the app while the pointer was rolled back and then forward again. Result: **45 query pairs, 0 errors**, with the app switching between `catalog_search` and `catalog_search_77c8502d`.

**Caveats:**
- **Index count.** Blue/green temporarily needs two of each index. M0/Flex tiers have a small search-index limit; dedicated tiers are fine.
- **Re-embedding is a data migration, not just an index change.** Changing the embedding model or dimensions requires re-embedding the documents (`seed` or a background job) *and* a new vector index version.

## 3. Verified identity and audit log

`catalog_demo/identity.py` decides who is calling; `access.py` then applies the same role rules as before.

| `AUTH_MODE` | Caller identified by | Notes |
|---|---|---|
| `demo` (default) | `x-demo-persona` header from the persona switcher | Not authentication. Labeled in the UI. |
| `oidc` | `Authorization: Bearer <JWT>` from the identity provider (Okta, Entra ID, Auth0, …) | Persona header ignored; UI hides the switcher. |

In `oidc` mode the server:
- Verifies the token against the provider's JWKS (`OIDC_JWKS_URL`, keys cached): signature, `iss` = `OIDC_ISSUER`, `aud` = `OIDC_AUDIENCE`, and `exp` (`OIDC_LEEWAY_S` clock skew, default 30 s). Only asymmetric algorithms are accepted (`OIDC_ALGORITHMS`, default `RS256`); `none` and `HS*` are refused at startup.
- Maps claims with the profile's `identity` section. Masters: `account_id` → account, `license_status` `verified` → `licensed-buyer`, `pending` → `pending-registration`. Any other status, or a buyer status without an account ID, gets `unmappedRole` (no prices).
- Treats a missing or invalid token as a **public visitor** (`access.persona.authStatus` = `none` / `invalid`), so anonymous browsing keeps working.

**Claim names are placeholders.** `account_id` and `license_status` must be agreed with the identity team: typically custom claims issued after state/DEA license verification. Change them in the profile only.

**Audit log.** Every request that returns account fields (prices, stock) writes one JSON line to stderr (`catalog_demo/audit.py`):
```json
{"event":"account_fields_returned","at":"…","path":"/api/search","authStatus":"verified","subject":"user-42","personaId":"oidc:user-42","role":"licensed-buyer","accountId":"ACCT-1001","skuCount":12}
```
It never contains price or stock values. In production, forward these lines to the log / SIEM pipeline.

**Not included:** a browser sign-in flow (OIDC authorization code + PKCE). The API accepts tokens from any client that has them; in `oidc` mode this demo UI shows public content only.
