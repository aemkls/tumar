"""ZEC/KZT rate. Prices are shown in KZT but settled in ZEC: this is not KZT settlement."""
import time

import requests

from .config import settings

_cache: dict[str, tuple[float, float]] = {}
FALLBACK_RATE = 150_000.0  # used only if the API and ZENITH_ZEC_KZT are both unavailable


def zec_kzt_rate(ttl: int = 300) -> float:
    if settings.fixed_rate:
        return float(settings.fixed_rate)
    hit = _cache.get("kzt")
    if hit and time.time() - hit[1] < ttl:
        return hit[0]
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "zcash", "vs_currencies": "kzt"},
            timeout=5,
        )
        r.raise_for_status()
        rate = float(r.json()["zcash"]["kzt"])
    except Exception:
        rate = hit[0] if hit else FALLBACK_RATE
    _cache["kzt"] = (rate, time.time())
    return rate
