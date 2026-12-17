"""Presenter walk-through: create an Atlas Vector Search index with Automated Embedding (autoEmbed) live.

  PROFILE=northwind-outdoor uv run scripts/demo_autoembed.py           # show → create → wait READY → cut over
  PROFILE=northwind-outdoor uv run scripts/demo_autoembed.py --yes     # no pauses between steps
  PROFILE=northwind-outdoor uv run scripts/demo_autoembed.py --back    # roll back to the previous (app-embedded) index

Uses the blue/green deployment in create_indexes.py: the new index builds next to the live one, the running
app keeps serving, and switches to query-text $vectorSearch once the pointer moves (refresh the Voyage AI tab).
"""
import os
import subprocess
import sys
from pathlib import Path

from _common import flag

from catalog_demo.embed import create_embedder
from catalog_demo.jsutil import dumps
from catalog_demo.pipelines import VECTOR_INDEX_BASE, vector_index_definition, versioned_index_name
from catalog_demo.profile import load_profile

HERE = Path(__file__).resolve().parent


def step(title: str):
    print(f'\n\033[1m── {title}\033[0m')
    if not flag('yes'):
        input('   (Enter to continue) ')


def run_indexes(*args: str, mode: str | None = None):
    env = {**os.environ, **({'EMBEDDING_MODE': mode} if mode else {})}
    sys.stdout.flush()
    subprocess.run([sys.executable, str(HERE / 'create_indexes.py'), *args], env=env, check=True)


profile = load_profile()
print(f"Profile: {profile['retailer']['name']} ({profile['id']})")

if flag('back'):
    step('Roll back to the previous vector index (app-supplied Voyage AI vectors)')
    run_indexes('--rollback')
    sys.exit(0)

step('1/3 · Current indexes and the active blue/green pointer')
run_indexes('--status')

dims = create_embedder(profile).dims
definition = vector_index_definition(profile, dims, mode='atlas')
step('2/3 · The autoEmbed index definition: no vectors in the documents, Atlas calls Voyage AI itself')
print(f'   name: {versioned_index_name(VECTOR_INDEX_BASE, definition)}   type: vectorSearch   collection: products')
print(dumps(definition, indent=2))
print('   Path `embeddingText` is plain text on every product; queries send text ($vectorSearch.query), not a vector.')

step('3/3 · Create it, wait until READY, then switch the app over (the live index keeps serving meanwhile)')
run_indexes(mode='atlas')
print('\nDone. Refresh the Voyage AI tab: "Vector index" now shows autoEmbed. Undo with --back.')
