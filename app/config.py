import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    secret_key: str
    max_transfer: Decimal
    pool_size: int = 5


def load_settings() -> Settings:
    return Settings(
        db_host=os.getenv("LG_DB_HOST", "127.0.0.1"),
        db_port=int(os.getenv("LG_DB_PORT", "3306")),
        db_name=os.getenv("LG_DB_NAME", "ledgerguard"),
        db_user=os.getenv("LG_DB_USER", "root"),
        db_password=os.getenv("LG_DB_PASSWORD", ""),
        secret_key=os.getenv("LG_SECRET_KEY", "change-this-secret-key"),
        max_transfer=Decimal(os.getenv("LG_MAX_TRANSFER", "100000")),
    )
