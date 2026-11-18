"""Shared bootstrap for the command-line scripts."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from catalog_demo.env import load_env_file  # noqa: E402

load_env_file()


def arg(name: str, default: str | None = None) -> str | None:
    flag = f'--{name}'
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else default


def flag(name: str) -> bool:
    return f'--{name}' in sys.argv


def writer_uri() -> str | None:
    """Writes use the dedicated writer user (readWrite + dbAdmin on the demo DB only)."""
    return os.environ.get('MONGODB_URI_WRITER') or os.environ.get('MONGODB_URI')
