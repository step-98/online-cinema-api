import stripe
from sqlalchemy.ext.asyncio import AsyncSession

from src import stripe_gateway
from src.config import Settings
from src.models.orders import OrderModel, OrderStatusEnum
from src.models.payments import PaymentModel, PaymentStatusEnum


async def finish_refund(db: AsyncSession, settings: Settings, payment: PaymentModel) -> None:
    if payment.external_payment_id is None:
        raise ValueError(f"Payment {payment.id} has no Stripe id, so there is nothing to refund.")

    try:
        await stripe_gateway.create_refund(settings, payment.external_payment_id)
    except stripe.StripeError as error:
        if getattr(error, "code", None) != "charge_already_refunded":
            raise

    payment.status = PaymentStatusEnum.REFUNDED
    order = await db.get(OrderModel, payment.order_id)
    if order is not None:
        order.status = OrderStatusEnum.CANCELED
    await db.commit()
