"""Wallet backends.

MockWallet   - JSON file ledger, for tests and for developing UI without a node.
ZingoWallet  - wraps zingo-cli on testnet. Detection uses a watch-only wallet
               created from a unified full viewing key (UFVK), so the server that
               sees payments cannot spend. Refunds use a separate spending wallet.

zingo-cli output formats change between versions. The parsing here is defensive;
run `python scripts/zingo_probe.py` first and adjust `_extract_incoming` if needed.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Protocol

from .config import settings


@dataclass
class Incoming:
    txid: str
    amount_zat: int
    memo: str | None
    height: int | None
    confirmations: int
    output_index: int = 0


class Wallet(Protocol):
    def incoming(self) -> list[Incoming]: ...
    def send(self, address: str, amount_zat: int, memo: str | None) -> str: ...
    def sync(self) -> None: ...


class MockWallet:
    def __init__(self, path: str | None = None):
        self.path = Path(path or settings.mock_ledger)

    def _load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text())
        return {"incoming": [], "sent": []}

    def _save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=2))

    def sync(self) -> None:
        pass

    def incoming(self) -> list[Incoming]:
        return [Incoming(**x) for x in self._load()["incoming"]]

    def simulate_payment(self, amount_zat: int, memo: str | None, confirmations: int = 1) -> str:
        data = self._load()
        txid = uuid.uuid4().hex + uuid.uuid4().hex
        data["incoming"].append(asdict(Incoming(txid, amount_zat, memo, None, confirmations)))
        self._save(data)
        return txid

    def send(self, address: str, amount_zat: int, memo: str | None) -> str:
        data = self._load()
        txid = uuid.uuid4().hex + uuid.uuid4().hex
        data["sent"].append({"txid": txid, "address": address, "amount_zat": amount_zat,
                             "memo": memo, "at": int(time.time())})
        self._save(data)
        return txid


class ZingoError(RuntimeError):
    pass


class ZingoWallet:
    def __init__(self, data_dir: str, spend_dir: str | None = None):
        self.data_dir = data_dir
        self.spend_dir = spend_dir

    def _run(self, data_dir: str, *args: str, timeout: int = 300) -> str:
        cmd = [settings.zingo_cli, "--chain", settings.zingo_chain,
               "--server", settings.zingo_server, "--data-dir", data_dir, *args]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if p.returncode != 0:
            raise ZingoError(p.stderr.strip() or p.stdout.strip())
        return p.stdout

    @staticmethod
    def _json(out: str):
        start = min((i for i in (out.find("{"), out.find("[")) if i >= 0), default=-1)
        if start < 0:
            raise ZingoError(f"no JSON in zingo-cli output: {out[:200]}")
        return json.loads(out[start:])

    def sync(self) -> None:
        self._run(self.data_dir, "sync", "run")

    def _height(self) -> int | None:
        try:
            data = self._json(self._run(self.data_dir, "height"))
            return int(data.get("height") or data.get("last_synced_height"))
        except Exception:
            return None

    def incoming(self) -> list[Incoming]:
        data = self._json(self._run(self.data_dir, "value_transfers"))
        return self._extract_incoming(data, self._height())

    @staticmethod
    def _extract_incoming(data, tip: int | None) -> list[Incoming]:
        items = data.get("value_transfers", data) if isinstance(data, dict) else data
        out: list[Incoming] = []
        # (txid, output_index) is the dedupe key in the payments table, so the index must not
        # depend on where the tx sits in the list (new txs shift positions between syncs)
        per_tx: dict[str, int] = {}
        for vt in items:
            kind = str(vt.get("kind", "")).lower()
            if kind and "receiv" not in kind:
                continue
            txid = vt.get("txid") or vt.get("txid_hex")
            value = vt.get("value", vt.get("amount"))
            if txid is None or value is None:
                continue
            memos = vt.get("memos") or ([vt["memo"]] if vt.get("memo") else [])
            memo = "\n".join(m for m in memos if m) or None
            height = vt.get("blockheight") or vt.get("height")
            status = str(vt.get("status", "")).lower()
            if tip and height:
                conf = max(0, tip - int(height) + 1)
            else:
                conf = 1 if ("confirm" in status or not status) and "pending" not in status else 0
            idx = per_tx.get(txid, 0)
            per_tx[txid] = idx + 1
            out.append(Incoming(txid=txid, amount_zat=int(value), memo=memo,
                                height=int(height) if height else None,
                                confirmations=conf, output_index=idx))
        return out

    def send(self, address: str, amount_zat: int, memo: str | None) -> str:
        if not self.spend_dir:
            raise ZingoError("no spending wallet configured for refunds")
        args = [address, str(amount_zat)] + ([memo] if memo else [])
        out = self._run(self.spend_dir, "quicksend", *args, timeout=600)
        m = re.search(r"[0-9a-f]{64}", out)
        if not m:
            raise ZingoError(f"send failed: {out[:300]}")
        return m.group(0)


def get_wallet() -> Wallet:
    if settings.wallet_backend == "zingo":
        return ZingoWallet(settings.watch_data_dir, settings.spend_data_dir)
    return MockWallet()
