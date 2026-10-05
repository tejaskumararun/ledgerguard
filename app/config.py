"""Settings read from the environment, or from .env in the project root."""
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")          # never overrides variables already set


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    secret_key: str                 # signs the session cookie
    max_transfer: Decimal           # largest amount the money forms accept
    pool_size: int = 5


def load_settings() -> Settings:
    secret_key = os.getenv("LG_SECRET_KEY", "")
    if secret_key == "replace-me" or len(secret_key) < 32:
        raise RuntimeError(
            "LG_SECRET_KEY in .env must be at least 32 characters. Generate one with:\n"
            '  python -c "import secrets; print(secrets.token_urlsafe(48))"')
    return Settings(
        db_host=os.getenv("LG_DB_HOST", "127.0.0.1"),
        db_port=int(os.getenv("LG_DB_PORT", "3306")),
        db_name=os.getenv("LG_DB_NAME", "ledgerguard"),
        db_user=os.getenv("LG_DB_USER", "ledgerguard_app"),
        db_password=os.getenv("LG_DB_PASSWORD", ""),
        secret_key=secret_key,
        max_transfer=Decimal(os.getenv("LG_MAX_TRANSFER", "100000")),
    )
