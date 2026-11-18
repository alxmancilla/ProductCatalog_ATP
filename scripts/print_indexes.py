"""Write the profile-generated Atlas definitions to atlas/<profile>/ for review or manual creation in the Atlas UI.

Usage: uv run scripts/print_indexes.py [--out DIR]
"""
from pathlib import Path

from _common import arg

from catalog_demo.embed import create_embedder
from catalog_demo.env import ATLAS_DIR
from catalog_demo.jsutil import dumps
from catalog_demo.pipelines import product_indexes, search_index_definition, synonym_docs, vector_index_definition
from catalog_demo.profile import load_profile
from catalog_demo.schema import build_account_lists_json_schema, build_json_schema, build_offers_json_schema

profile = load_profile()
dims = create_embedder(profile).dims
out = Path(arg('out') or ATLAS_DIR / profile['id'])
out.mkdir(parents=True, exist_ok=True)
files = {
    'search-index.catalog_search.json': search_index_definition(profile),
    # Same mappings, on product_families (keyword search and browse page over families).
    'search-index.catalog_family_search.product_families.json': search_index_definition(profile),
    # Both sizes: 1024d for Voyage AI (default output_dimension), 512d for SIMULATED local embeddings.
    **{f'vector-index.catalog_vector.{d}d.json': vector_index_definition(profile, d, mode='app') for d in dict.fromkeys([dims, 1024, 512])},
    # EMBEDDING_MODE=atlas: Atlas Automated Embedding on embeddingText (no stored vectors needed).
    'vector-index.catalog_vector.autoEmbed.json': vector_index_definition(profile, 1024, mode='atlas'),
    'products.validator.json': build_json_schema(profile),
    'synonyms.documents.json': synonym_docs(profile),
    'offers.validator.json': build_offers_json_schema(profile),
    'account_lists.validator.json': build_account_lists_json_schema(profile),
    'account_lists.indexes.json': [{'key': {'accountId': 1, 'type': 1}, 'name': 'account_type', 'unique': True}],
    'btree-indexes.json': {'products': product_indexes(profile),
                           'offers': [{'key': {'accountId': 1, 'sku': 1}, 'name': 'account_sku', 'unique': True}]},
}
for name, body in files.items():
    (out / name).write_text(dumps(body, indent=2) + '\n', encoding='utf-8')
print(f'Wrote {len(files)} files to {out}')
