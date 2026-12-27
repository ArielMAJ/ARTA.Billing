"""The only address that anyone can call. Nothing is done without the signature."""

from fastapi import APIRouter, Request

from src.exceptions.errors import ApiError
from src.gateways import gateway
from src.gateways.base import WrongSignature
from src.services import billing

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.post("/{name}")
async def hear(name: str, request: Request) -> dict[str, str]:
    one = gateway(name)
    try:
        news = one.read(await request.body(), request.headers)
    except WrongSignature:
        raise ApiError("Wrong signature.", code="WRONG_SIGNATURE") from None
    if news:
        await billing.hear(name, news)
    return {"status": "ok"}
