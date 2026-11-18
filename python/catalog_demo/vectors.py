"""
Embedding storage format for Atlas.
 - binData (default): BSON BinData subtype 9 (vector), float32 — ~3× smaller than an array of
   doubles (4 bytes/dim vs ~8 bytes/dim + per-element BSON overhead). Indexed by Atlas Vector
   Search as-is; queries keep using plain float arrays (full-fidelity float32).
 - array: plain array of numbers (easier to read in Compass; used in mock mode).
"""
from __future__ import annotations

import os
from typing import Mapping


def storage_format(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return 'array' if (env.get('EMBEDDING_STORAGE') or 'binData').lower() == 'array' else 'binData'


def to_stored_vectors(docs: list[dict], fmt: str | None = None) -> list[dict]:
    """Convert in place before writing to Atlas (requires pymongo ≥ 4.10)."""
    fmt = fmt or storage_format()
    if fmt != 'binData':
        return docs
    from bson.binary import Binary, BinaryVectorDtype
    for d in docs:
        if isinstance(d.get('embedding'), list):
            d['embedding'] = Binary.from_vector(d['embedding'], BinaryVectorDtype.FLOAT32)
            d['embeddingMeta'] = {**(d.get('embeddingMeta') or {}), 'storage': 'binData-float32'}
    return docs


def vector_to_array(v):
    """Read back either storage format as a plain number list (for display / mock math)."""
    if not v or isinstance(v, list):
        return v
    as_vector = getattr(v, 'as_vector', None)
    if callable(as_vector) and getattr(v, 'subtype', None) == 9:
        return list(as_vector().data)
    return v


def approx_vector_bytes(dims: int, fmt: str) -> int:
    """Approximate stored size in bytes of one embedding, for the "under the hood" panel."""
    return dims * 4 + 2 if fmt == 'binData' else dims * (8 + 2 + len(str(dims)) + 1)
