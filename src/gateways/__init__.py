from src.exceptions.errors import NotFound
from src.gateways.base import Gateway
from src.gateways.stripe import Stripe

GATEWAYS: dict[str, Gateway] = {one.name: one for one in (Stripe(),)}
"""To use another one, write it as in `stripe.py` and add it here and in `Offer`"""


def gateway(name: str) -> Gateway:
    if name not in GATEWAYS:
        raise NotFound()
    return GATEWAYS[name]
