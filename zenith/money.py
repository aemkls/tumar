"""Amounts are kept in zatoshis (1 ZEC = 100_000_000 zat) to avoid float errors."""
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

ZAT_PER_ZEC = 100_000_000
# ZIP-317 minimum fee for a simple shielded transaction.
DEFAULT_FEE_ZAT = 10_000


def zec_to_zat(zec) -> int:
    d = Decimal(str(zec))
    if d < 0:
        raise ValueError("negative amount")
    return int((d * ZAT_PER_ZEC).quantize(Decimal(1), rounding=ROUND_DOWN))


def zat_to_zec_str(zat: int) -> str:
    """Decimal ZEC string with no trailing zeros and no exponent (ZIP-321 friendly)."""
    if zat < 0:
        raise ValueError("negative amount")
    d = (Decimal(zat) / ZAT_PER_ZEC).quantize(Decimal("0.00000001"))
    s = format(d, "f").rstrip("0").rstrip(".")
    return s or "0"


def kzt_to_zat(kzt, zec_kzt_rate) -> int:
    """Convert a KZT price to zatoshis at the given ZEC/KZT rate, rounded half up."""
    rate = Decimal(str(zec_kzt_rate))
    if rate <= 0:
        raise ValueError("rate must be positive")
    zat = Decimal(str(kzt)) / rate * ZAT_PER_ZEC
    return int(zat.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def zat_to_kzt(zat: int, zec_kzt_rate) -> float:
    return float(Decimal(zat) / ZAT_PER_ZEC * Decimal(str(zec_kzt_rate)))
