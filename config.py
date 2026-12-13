import os
import secrets
from datetime import timedelta
from dotenv import load_dotenv

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _resolve_secret_key() -> str:
    """Resolve SECRET_KEY from environment or a locally generated runtime key file.

    Never returns a hardcoded static secret string.
    """
    env_key = os.environ.get("SECRET_KEY")
    if env_key and len(env_key.strip()) >= 16:
        return env_key.strip()

    key_dir = os.path.join(BASE_DIR, "logs")
    os.makedirs(key_dir, exist_ok=True)
    key_file = os.path.join(key_dir, ".runtime_secret_key")
    if os.path.exists(key_file):
        with open(key_file, "r", encoding="utf-8") as fh:
            stored = fh.read().strip()
            if len(stored) >= 32:
                return stored

    generated = secrets.token_hex(32)
    with open(key_file, "w", encoding="utf-8") as fh:
        fh.write(generated)
    return generated


class Config:
    """Application configuration loaded from environment variables."""

    BASE_DIR = BASE_DIR
    SECRET_KEY = _resolve_secret_key()
    DATABASE_PATH = os.environ.get(
        "DATABASE_PATH", os.path.join(BASE_DIR, "smart_canteen.db")
    )
    DATA_DIR = os.path.join(BASE_DIR, "data")
    SAVED_MODELS_DIR = os.path.join(BASE_DIR, "saved_models")
    REPORTS_DIR = os.path.join(BASE_DIR, "reports")
    LOGS_DIR = os.path.join(BASE_DIR, "logs")

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    CSRF_ENABLED = True
    DEFAULT_SHORTAGE_PENALTY = float(os.environ.get("DEFAULT_SHORTAGE_PENALTY", "25.0"))
    DEFAULT_HORIZON_DAYS = int(os.environ.get("DEFAULT_HORIZON_DAYS", "7"))
    APP_ENV = os.environ.get("FLASK_ENV", "development")


class TestingConfig(Config):
    """Isolated configuration for automated unit and acceptance tests."""

    TESTING = True
    CSRF_ENABLED = False
    SECRET_KEY = secrets.token_hex(32)
