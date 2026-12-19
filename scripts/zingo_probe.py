"""Print raw zingo-cli output so we can check the parser against the real format.

Usage: python scripts/zingo_probe.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zenith.config import settings  # noqa: E402
from zenith.wallet import ZingoWallet  # noqa: E402

w = ZingoWallet(settings.watch_data_dir, settings.spend_data_dir)
for cmd in (["height"], ["balance"], ["value_transfers"]):
    print(f"===== {' '.join(cmd)} =====")
    try:
        print(w._run(settings.watch_data_dir, *cmd))
    except Exception as e:
        print("ERROR:", e)
print("===== parsed incoming =====")
try:
    for p in w.incoming():
        print(p)
except Exception as e:
    print("ERROR:", e)
