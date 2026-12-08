"""Settings (Exercise 3.2.1). One source: the root .env (or real environment
variables). Never read os.environ anywhere else in src/api."""
import os
from dataclasses import dataclass

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


# The app runs on the contract-shaped database (python -m src.data.seed_database --reset),
# not the Week 2 bank.db, whose columns and status names predate contract v2.2.0.
DEFAULT_DB_PATH = "docs/database/contract_seed.db"


@dataclass(frozen=True)
class Settings:
    app_name: str = "Complaint Resolution Assistant API"
    version: str = "0.3.0"
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "complaints_training"
    db_path: str = DEFAULT_DB_PATH   # SQLite file
    log_level: str = "INFO"
    jwt_secret: str = ""             # signs the agent routes' tokens (src/api/auth.py)


def get_settings():
    return Settings(
        db_host=os.getenv("DB_HOST", "127.0.0.1"),
        db_port=int(os.getenv("DB_PORT", "5432")),
        db_name=os.getenv("DB_NAME", "complaints_training"),
        db_path=os.getenv("DB_PATH", DEFAULT_DB_PATH),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        jwt_secret=os.getenv("JWT_SECRET", ""),
    )
