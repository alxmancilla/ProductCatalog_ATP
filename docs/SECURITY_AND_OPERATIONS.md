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
atlas dbusers create -u catalog_writer      -p "$(openssl rand -hex 18)" --role "readWrite@$DB,dbAdmin@$DB" --scope DemoCluster
```

**Production notes:**
- **One role pair per retailer database.** Custom roles name specific collections.
- **Credentials:** rotate them (`atlas dbusers update <user> -p …`), or use OIDC / AWS IAM authentication instead of passwords.
- **Same database for `offers` on purpose.** `offers` stays in the catalog database so the family page can `$lookup` it in one round trip (`$lookup` can't cross databases). The boundary is enforced per collection instead.
- **Entitlement still comes from identity.** The roles enforce *which connection* can read prices. Deciding *which account's* prices a user may see must come from verified identity, for example by passing `accountId` from the token, never from the client.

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
