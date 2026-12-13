import asyncio
from decimal import Decimal

import stripe

from src.config import Settings
from src.models.orders import OrderModel


def to_cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value())


async def create_checkout_session(settings: Settings, order: OrderModel, idempotency_key: str):
    return await asyncio.to_thread(
        stripe.checkout.Session.create,
        api_key=settings.STRIPE_SECRET_KEY,
        idempotency_key=idempotency_key,
        mode="payment",
        line_items=[
            {
                "quantity": 1,
                "price_data": {
                    "currency": settings.STRIPE_CURRENCY,
                    "unit_amount": to_cents(item.price_at_order),
                    "product_data": {"name": item.movie.name},
                },
            }
            for item in order.items
        ],
        success_url=settings.PAYMENT_SUCCESS_URL,
        cancel_url=settings.PAYMENT_CANCEL_URL,
        client_reference_id=str(order.id),
        metadata={"order_id": str(order.id)},
    )


async def retrieve_checkout_session(settings: Settings, session_id: str):
    return await asyncio.to_thread(
        stripe.checkout.Session.retrieve,
        session_id,
        api_key=settings.STRIPE_SECRET_KEY,
    )


async def expire_checkout_session(settings: Settings, session_id: str):
    return await asyncio.to_thread(
        stripe.checkout.Session.expire,
        session_id,
        api_key=settings.STRIPE_SECRET_KEY,
    )


async def create_refund(settings: Settings, payment_intent_id: str):
    return await asyncio.to_thread(
        stripe.Refund.create,
        api_key=settings.STRIPE_SECRET_KEY,
        payment_intent=payment_intent_id,
        idempotency_key=f"refund-{payment_intent_id}",
    )
