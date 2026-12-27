"""ARTA.Credits, which keeps what each owner can spend. Everything can be repeated."""

from datetime import datetime
from typing import Any

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import Unavailable

BY = "billing"
_client = httpx.AsyncClient(
    # Tries again only when it couldn't connect
    transport=httpx.AsyncHTTPTransport(retries=2),
    timeout=10,
)


async def set_plan(
    project: str, owner: str, allowance: int | None, session: int | None
) -> None:
    """Changes only this, and not what an admin chose for this owner"""
    own = (await _ask(project, "GET", f"/owners/{owner}"))["own_rules"]
    new = {**own, "allowance": allowance, "session_allowance": session}
    if new == {"session_allowance": None, **own}:
        return
    await _ask(project, "PUT", f"/owners/{owner}/rules", {**new, "changed_by": BY})


async def give(
    project: str, owner: str, reference: str, kind: str, amount: int, ends: datetime
) -> None:
    body = {
        "reference": reference,
        "kind": kind,
        "amount": amount,
        "expires_at": ends.isoformat(),
        "given_by": BY,
    }
    await _ask(project, "POST", f"/owners/{owner}/grants", body)


async def take_back(project: str, owner: str, reference: str) -> None:
    path = f"/owners/{owner}/grants/{reference}/revoke"
    await _ask(project, "POST", path, {"revoked_by": BY})


async def _ask(
    project: str, method: str, path: str, body: dict[str, Any] | None = None
) -> Any:
    headers = {"API-KEY": Config.CREDITS_ADMIN_KEY, "X-PROJECT": project}
    if Config.CREDITS_BYPASS_SECRET:
        headers["x-vercel-protection-bypass"] = Config.CREDITS_BYPASS_SECRET
    try:
        response = await _client.request(
            method, Config.CREDITS_URL + path, headers=headers, json=body
        )
        response.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        logger.error(f"ARTA.Credits failed: {type(error).__name__}")
        raise Unavailable(code="CREDITS_UNAVAILABLE") from None
    return response.json() if response.content else None
