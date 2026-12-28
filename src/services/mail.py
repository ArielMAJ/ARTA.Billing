"""What goes out by ARTA.Notifications, the only one that sends emails."""

import httpx
from loguru import logger

from src.config.env import Config

_client = httpx.AsyncClient(
    transport=httpx.AsyncHTTPTransport(retries=2),
    timeout=20,
)


def is_ready() -> bool:
    return bool(Config.NOTIFICATIONS_URL and Config.NOTIFICATIONS_API_KEY)


async def send(path: str, body: dict) -> None:
    headers = {"API-KEY": Config.NOTIFICATIONS_API_KEY}
    if Config.NOTIFICATIONS_BYPASS_SECRET:
        headers["x-vercel-protection-bypass"] = Config.NOTIFICATIONS_BYPASS_SECRET
    response = await _client.post(
        f"{Config.NOTIFICATIONS_URL}{path}", json=body, headers=headers
    )
    if not response.is_success:
        logger.error(f"{path} didn't send an email: {response.status_code}")
