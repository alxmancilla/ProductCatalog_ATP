"""
Small helpers that reproduce JavaScript semantics (from the original Node.js version), so data generation,
simulated embeddings and index-definition hashes stay the same as for catalogs and indexes already deployed.
"""
from __future__ import annotations

import json
import math
import unicodedata
from datetime import datetime, timezone
from typing import Any

M32 = 0xFFFFFFFF


def imul(a: int, b: int) -> int:
    """Math.imul on unsigned 32-bit values (result as unsigned 32-bit)."""
    return (a * b) & M32


def js_str(v: Any) -> str:
    """String(v) / template-literal conversion."""
    if v is None:
        return 'undefined'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return ','.join('' if x is None else js_str(x) for x in v)
    if isinstance(v, dict):
        return '[object Object]'
    return str(v)


def to_fixed(x: float, digits: int) -> float:
    """Number(x.toFixed(digits))."""
    return float(f'{x:.{digits}f}')


def js_round(x: float) -> int:
    """Math.round (ties toward +Infinity, unlike Python's banker's rounding)."""
    return math.floor(x + 0.5)


def _plain(o: Any) -> Any:
    if isinstance(o, float) and o.is_integer() and abs(o) < 1e21:
        return int(o)
    if isinstance(o, dict):
        return {k: _plain(v) for k, v in o.items() if v is not None}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    return o


def js_json(o: Any) -> str:
    """JSON.stringify(o) — compact, same number formatting. Used for content-addressed index names."""
    return json.dumps(_plain(o), separators=(',', ':'), ensure_ascii=False)


def iso(d: datetime) -> str:
    """Date#toJSON(): 2026-11-01T06:00:00.000Z"""
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    d = d.astimezone(timezone.utc)
    return d.strftime('%Y-%m-%dT%H:%M:%S.') + f'{d.microsecond // 1000:03d}Z'


def json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        return iso(o)
    if isinstance(o, (set, frozenset)):
        return list(o)
    try:  # bson types (ObjectId, Binary, Decimal128) when running against Atlas
        from bson import ObjectId, Decimal128
        if isinstance(o, ObjectId):
            return str(o)
        if isinstance(o, Decimal128):
            return float(o.to_decimal())
    except ImportError:  # pragma: no cover
        pass
    if isinstance(o, bytes):
        return f'<{len(o)} bytes>'
    raise TypeError(f'Object of type {type(o).__name__} is not JSON serializable')


def dumps(o: Any, indent: int | None = None) -> str:
    return json.dumps(o, default=json_default, ensure_ascii=False, indent=indent,
                      separators=None if indent else (',', ':'))


# Approximation of ICU root collation (String#localeCompare): whitespace < punctuation < symbols
# < digits < letters, accents/case ignored at the primary level, lower case first on ties.
_PUNCT = "_-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$"


def locale_key(s: str | None):
    s = s or ''
    primary = []
    for ch in unicodedata.normalize('NFKD', s):
        if unicodedata.combining(ch):
            continue
        c = ch.lower()
        if c.isspace():
            primary.append((0, 0))
        elif c in _PUNCT:
            primary.append((1, _PUNCT.index(c)))
        elif c.isdigit():
            primary.append((3, ord(c)))
        elif c.isalpha():
            primary.append((4, ord(c)))
        else:
            primary.append((2, ord(c)))
    tertiary = [1 if ch.isupper() else 0 for ch in s]
    return (primary, tertiary)


def get_path(o: Any, path: str) -> Any:
    """path.split('.').reduce((x, k) => x?.[k], o)"""
    for k in path.split('.'):
        if not isinstance(o, dict):
            return None
        o = o.get(k)
    return o


def set_path(obj: dict, path: str, value: Any) -> None:
    parts = path.split('.')
    o = obj
    for p in parts[:-1]:
        if o.get(p) is None:
            o[p] = {}
        o = o[p]
    o[parts[-1]] = value


def uniq(seq) -> list:
    """[...new Set(seq)] for hashable values, preserving first-seen order."""
    return list(dict.fromkeys(seq))
