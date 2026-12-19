"""Shared singletons for the API and the Streamlit app, plus plugin loading."""
from __future__ import annotations

import importlib
import threading

from .db import connect
from .wallet import Wallet, get_wallet as _get_wallet

_lock = threading.Lock()
_conn = None

# Feature modules that register event handlers or extend the schema on import.
PLUGINS = ["tumar.receipts", "tumar.webhooks", "tumar.audit"]


def load_plugins(conn=None) -> None:
    for name in PLUGINS:
        try:
            mod = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name == name:
                continue
            raise
        if conn is not None and hasattr(mod, "ensure_schema"):
            mod.ensure_schema(conn)
        if hasattr(mod, "register"):
            mod.register()


def get_conn():
    global _conn
    with _lock:
        if _conn is None:
            _conn = connect()
            load_plugins(_conn)
        return _conn


def get_wallet() -> Wallet:
    return _get_wallet()
