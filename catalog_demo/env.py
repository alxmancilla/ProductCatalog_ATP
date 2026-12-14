"""Shared paths and a minimal .env loader (no dependency). Existing environment variables win."""
from __future__ import annotations

import os
import re
from pathlib import Path

# python/catalog_demo/env.py → repository root
REPO_ROOT = Path(os.environ.get('CATALOG_REPO_ROOT') or Path(__file__).resolve().parents[1])
PROFILES_DIR = Path(os.environ.get('CATALOG_PROFILES_DIR') or REPO_ROOT / 'profiles')
PUBLIC_DIR = Path(os.environ.get('CATALOG_PUBLIC_DIR') or REPO_ROOT / 'public')
ATLAS_DIR = REPO_ROOT / 'atlas'

_LINE = re.compile(r'^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$')


def _value(raw: str) -> str:
    """Quoted values are taken literally; unquoted values drop a trailing ` # comment` (like other .env loaders)."""
    if raw[:1] in ('"', "'") and raw[-1:] == raw[:1] and len(raw) >= 2:
        return raw[1:-1]
    return re.sub(r'\s+#.*$', '', raw)


def load_env_file(file: str | Path = REPO_ROOT / '.env') -> None:
    file = Path(file)
    if not file.exists():
        return
    for line in file.read_text(encoding='utf-8').split('\n'):
        m = _LINE.match(line)
        if m and m.group(1) not in os.environ:
            os.environ[m.group(1)] = _value(m.group(2))
