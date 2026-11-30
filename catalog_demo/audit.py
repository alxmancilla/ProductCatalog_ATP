"""
Audit trail for account-field access (prices, stock): one JSON line per request that returned them.
Records who, which account, which endpoint and how many SKUs — never the values.
Default sink is stderr; production forwards these lines to the log/SIEM pipeline.
"""
from __future__ import annotations

import json
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Callable

_request: ContextVar[dict | None] = ContextVar('audit_request', default=None)


def _stderr(record: dict) -> None:
    print(json.dumps(record, separators=(',', ':')), file=sys.stderr, flush=True)


_sink: Callable[[dict], None] = _stderr


def set_sink(fn: Callable[[dict], None] | None) -> None:
    global _sink
    _sink = fn or _stderr


def begin(path: str):
    return _request.set({'path': path, 'persona': None, 'skus': set()})


def record_account_fields(persona: dict, skus) -> None:
    """Called wherever account fields are attached to products; tasks spawned by the request share the same dict."""
    req = _request.get()
    if req is None:
        _sink(_entry(persona, set(skus), None))
        return
    req['persona'] = persona
    req['skus'].update(skus)


def end(token) -> None:
    req = _request.get()
    _request.reset(token)
    if req and req['skus']:
        _sink(_entry(req['persona'], req['skus'], req['path']))


def _entry(persona: dict, skus: set, path: str | None) -> dict:
    return {
        'event': 'account_fields_returned',
        'at': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
        'path': path,
        'authStatus': persona.get('authStatus') or 'demo',
        'subject': persona.get('subject'),
        'personaId': persona['id'],
        'role': persona['role'],
        'accountId': persona.get('accountId'),
        'skuCount': len(skus),
    }
