import logging
import sys

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from loguru import logger
from starlette.exceptions import HTTPException

from src.config.env import Config
from src.entrypoints import admin, monitoring, owners, webhooks
from src.exceptions import errors
from src.middleware.protection import Protection

logger.remove()
# Without the address of every request that leaves
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("stripe").setLevel(logging.WARNING)
# `diagnose` would write the values of the variables, which can be of people
logger.add(sys.stderr, level=Config.LOG_LEVEL, diagnose=False, backtrace=False)


def get_app() -> FastAPI:
    # Only other services call it, and never a browser, so it has no CORS headers
    app = FastAPI(
        title="ARTA Billing",
        version=Config.VERSION,
        openapi_url="/openapi.json" if Config.ENABLE_DOCS else None,
    )
    app.add_middleware(Protection)
    app.add_exception_handler(errors.ApiError, errors.on_api_error)
    app.add_exception_handler(RequestValidationError, errors.on_wrong_input)
    app.add_exception_handler(HTTPException, errors.on_http_error)
    for router in (
        monitoring.router,
        webhooks.router,
        owners.router,
        admin.router,
        admin.every_project,
        admin.every_alert,
    ):
        app.include_router(router)
    if len(Config.HASH_KEY) < 32:
        # Without it, who had a trial could be read from the database
        raise RuntimeError("HASH_KEY needs 32 characters or more")
    for name in ("CREDITS_URL", "CREDITS_ADMIN_KEY", "REDIS_URL", "STRIPE_SECRET_KEY"):
        if not getattr(Config, name):
            logger.warning(f"{name} is missing")
    return app
