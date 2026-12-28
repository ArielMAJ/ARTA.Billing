"""Everything that changes between one environment and another."""

import os
import re

from sqlalchemy import URL, AsyncAdaptedQueuePool, NullPool
from sqlalchemy.engine import make_url


def _text(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _is_on(name: str, default: bool = False) -> bool:
    return _text(name, str(default)).lower() == "true"


def _hashes(name: str) -> tuple[str, ...]:
    found = tuple(part.strip() for part in _text(name).split(",") if part.strip())
    if not all(re.fullmatch(r"[0-9a-f]{64}", one) for one in found):
        # Without the value, which could be a key in the wrong place
        raise ValueError(f"{name} is wrong. Use the hashes")
    return found


def _database_url() -> URL:
    """`DATABASE_URL` is what Neon fills in on Vercel. The rest is for Docker."""
    if whole := _text("DATABASE_URL"):
        url = make_url(whole).set(drivername="postgresql+asyncpg")
        # asyncpg has other names for the options of libpq
        needs_tls = url.query.get("sslmode", "disable") != "disable"
        return url.set(query={"ssl": "require"} if needs_tls else {})
    return URL.create(
        "postgresql+asyncpg",
        username=_text("POSTGRES_USER", "postgres"),
        password=_text("POSTGRES_PASSWORD", "postgres"),
        host=_text("POSTGRES_HOST", "localhost"),
        port=int(_text("POSTGRES_PORT", "5432")),
        database=_text("POSTGRES_DATABASE", "billing"),
    )


class Config:
    ENVIRONMENT = _text("ENVIRONMENT", "DEV")
    VERSION = "0.5.0"

    HOST = _text("APPLICATION_HOST", "127.0.0.1")
    PORT = int(_text("APPLICATION_PORT", "3000"))
    RELOAD = _is_on("RELOAD")
    LOG_LEVEL = _text("LOG_LEVEL", "INFO")
    ENABLE_DOCS = _is_on("ENABLE_DOCS")

    DATABASE_URL = _database_url()
    # False on Vercel, where each instance is short and Neon has its own pool
    POOLING = _is_on("DATABASE_ENABLE_CONNECTION_POOLING", True)
    ENGINE_ARGS: dict = {
        "pool_pre_ping": True,
        **(
            {"poolclass": AsyncAdaptedQueuePool, "pool_size": 5, "max_overflow": 10}
            if POOLING
            else {
                "poolclass": NullPool,
                # The pool of Neon gives the same connection to many, one at a time
                "connect_args": {
                    "statement_cache_size": 0,
                    "prepared_statement_cache_size": 0,
                    "prepared_statement_name_func": lambda: "",
                },
            }
        ),
    }

    REDIS_URL = _text("REDIS_URL")
    # The one that the proxy always replaces, such as x-real-ip on Vercel
    CLIENT_ADDRESS_HEADER = _text(
        "CLIENT_ADDRESS_HEADER", "x-real-ip" if os.getenv("VERCEL") else ""
    )
    LIMITS_MULTIPLIER = int(_text("LIMITS_MULTIPLIER", "1"))

    # Hashes of the keys of who takes care of all the projects, such as ARTA.Backoffice
    ADMIN_KEYS_SHA256 = _hashes("ADMIN_KEYS_SHA256")
    # Projects that exist without being registered: `gestao:HASH,other:HASH`
    PROJECTS = _text("PROJECTS")

    # Where the credits are. The key is the one of who takes care of all the projects
    CREDITS_URL = _text("ARTA_CREDITS_URL").rstrip("/")
    CREDITS_ADMIN_KEY = _text("ARTA_CREDITS_ADMIN_KEY")
    CREDITS_BYPASS_SECRET = _text("ARTA_CREDITS_BYPASS_SECRET")

    # Stripe fills these in when it is connected on Vercel
    STRIPE_SECRET_KEY = _text("STRIPE_SECRET_KEY")
    STRIPE_WEBHOOK_SECRET = _text("STRIPE_WEBHOOK_SECRET")
    # Only another one in tests
    STRIPE_API_URL = _text("STRIPE_API_URL", "https://api.stripe.com").rstrip("/")

    # ARTA.Notifications, which sends the emails about payments to who gets its reports
    NOTIFICATIONS_URL = _text("NOTIFICATIONS_URL").rstrip("/")
    NOTIFICATIONS_API_KEY = _text("NOTIFICATIONS_API_KEY")
    NOTIFICATIONS_BYPASS_SECRET = _text("NOTIFICATIONS_BYPASS_SECRET")
    # Of those emails: en, pt-BR or es
    OWNER_LANGUAGE = _text("OWNER_LANGUAGE", "en")

    # So that nobody can read from the database who had a trial. Never changes
    HASH_KEY = _text("HASH_KEY")
