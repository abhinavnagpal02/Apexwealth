"""
Central place all configuration is read from environment variables.
Loads a .env file (if present) so local development doesn't require
exporting variables by hand.
"""
import logging
import os
from dotenv import load_dotenv

load_dotenv()  # no-op if .env doesn't exist; real deployments use real env vars


def _require(name: str, default: str | None = None) -> str:
    val = os.getenv(name)
    if val is None:
        if default is None:
            raise RuntimeError(f"Missing required environment variable: {name}")
        # Keep running with the development default, but say so: these
        # defaults are public, so a real deployment must set its own value.
        logging.getLogger("uvicorn.error").warning(
            "%s is not set in backend/.env; using the public development default.", name
        )
        return default
    return val


MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "apexwealth")
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")

JWT_SECRET = _require("JWT_SECRET", "dev-only-secret-change-me")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "120"))

ADMIN_SECRET_KEY = _require("ADMIN_SECRET_KEY", "dev-only-admin-key-change-me")

# --- Market simulator ---
# Background task that randomly moves every stock price each interval, so
# portfolios drift and rebalancing alerts fire without manual price edits.
MARKET_SIM_ENABLED = os.getenv("MARKET_SIM_ENABLED", "true").lower() in ("1", "true", "yes")
MARKET_SIM_INTERVAL_SECONDS = int(os.getenv("MARKET_SIM_INTERVAL_SECONDS", "30"))
MARKET_SIM_MAX_MOVE_PERCENT = float(os.getenv("MARKET_SIM_MAX_MOVE_PERCENT", "3"))

# --- Schema auto-reload ---
# Re-run database/apexwealth_schema.sql whenever it changes (see app/schema_sync.py).
# The script drops and recreates every table, so each reload wipes all user data.
SCHEMA_AUTO_RELOAD = os.getenv("SCHEMA_AUTO_RELOAD", "true").lower() in ("1", "true", "yes")
SCHEMA_FILE = os.getenv(
    "SCHEMA_FILE",
    os.path.join(os.path.dirname(__file__), "..", "..", "database", "apexwealth_schema.sql"),
)
