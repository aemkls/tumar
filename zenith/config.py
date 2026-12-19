"""Settings come from environment variables (see .env.example)."""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_dotenv()


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: os.getenv("ZENITH_DB", "zenith.db"))
    # "mock" for local demo and tests, "zingo" for a real testnet wallet
    wallet_backend: str = field(default_factory=lambda: os.getenv("ZENITH_WALLET", "mock"))
    merchant_address: str = field(default_factory=lambda: os.getenv("ZENITH_MERCHANT_UA", "utest1demo_merchant_address"))
    merchant_name: str = field(default_factory=lambda: os.getenv("ZENITH_MERCHANT_NAME", "Zenith Demo SaaS"))
    zingo_cli: str = field(default_factory=lambda: os.getenv("ZINGO_CLI", "zingo-cli"))
    zingo_server: str = field(default_factory=lambda: os.getenv("ZINGO_SERVER", "https://testnet.zec.rocks:443"))
    zingo_chain: str = field(default_factory=lambda: os.getenv("ZINGO_CHAIN", "testnet"))
    # watch-only wallet (UFVK) used to detect payments
    watch_data_dir: str = field(default_factory=lambda: os.getenv("ZINGO_WATCH_DIR", "wallets/watch"))
    # spending wallet used only to send refunds
    spend_data_dir: str = field(default_factory=lambda: os.getenv("ZINGO_SPEND_DIR", "wallets/spend"))
    mock_ledger: str = field(default_factory=lambda: os.getenv("ZENITH_MOCK_LEDGER", "mock_ledger.json"))
    fixed_rate: str | None = field(default_factory=lambda: os.getenv("ZENITH_ZEC_KZT"))
    invoice_ttl_min: int = field(default_factory=lambda: int(os.getenv("ZENITH_INVOICE_TTL_MIN", "60")))
    min_confirmations: int = field(default_factory=lambda: int(os.getenv("ZENITH_MIN_CONF", "1")))


settings = Settings()
