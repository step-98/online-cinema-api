import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src import stripe_gateway
from src.config import Settings, get_settings
from src.database import get_db
from src.models.accounts import UserGroupEnum, UserModel
from src.models.cart import CartItemModel, CartModel
from src.models.orders import OrderItemModel, OrderModel, OrderStatusEnum
from src.models.payments import PaymentItemModel, PaymentModel, PaymentStatusEnum
from src.refunds import finish_refund
from src.schemas.accounts import MessageResponseSchema
from src.schemas.payments import CheckoutSessionSchema, PaymentSchema
from src.security.dependencies import get_current_user, require_group
from src.tasks import queue_task, send_payment_confirmation_email

router = APIRouter(prefix="/payments", tags=["payments"])
logger = logging.getLogger(__name__)

_ORDER_OPTIONS = selectinload(OrderModel.items).selectinload(OrderItemModel.movie)


async def _load_order(db: AsyncSession, order_id: int, *, lock: bool = False) -> OrderModel | None:
    statement = select(OrderModel).where(OrderModel.id == order_id).options(_ORDER_OPTIONS)
    if lock:
        statement = statement.with_for_update()
    return await db.scalar(statement)


def _payment_service_unavailable(order_id: int, error: stripe.StripeError) -> HTTPException:
    logger.error("Stripe call failed for order %s: %s", order_id, error)
    return HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        detail="The payment service is unavailable. Please try again later.",
    )


def _new_payment(
    order: OrderModel, payment_status: PaymentStatusEnum, external_id: str, amount: Decimal | None = None
) -> PaymentModel:
    return PaymentModel(
        user_id=order.user_id,
        order_id=order.id,
        status=payment_status,
        amount=order.total_amount if amount is None else amount,
        external_payment_id=external_id,
        items=[PaymentItemModel(order_item_id=item.id, price_at_payment=item.price_at_order) for item in order.items],
    )


async def _already_recorded(db: AsyncSession, external_id: str) -> bool:
    found = await db.scalar(select(PaymentModel.id).where(PaymentModel.external_payment_id == external_id))
    return found is not None


def _order_id_of(session: dict) -> int | None:
    try:
        return int((session.get("metadata") or {})["order_id"])
    except (KeyError, TypeError, ValueError):
        return None


@router.post(
    "/orders/{order_id}/checkout/",
    response_model=CheckoutSessionSchema,
    summary="Pay for an Order (Stripe Checkout)",
    description="Returns the Stripe page where the user pays. An order has one payment page at a time: "
    "asking again returns the same page while it is open, and a new one only after it has expired. "
    "The order becomes paid only after Stripe confirms the payment through the webhook.",
    responses={
        400: {"description": "The order is not pending or has no movies left."},
        404: {"description": "Order not found."},
        409: {"description": "The order has just been paid and the payment is being confirmed."},
        502: {"description": "The payment service is unavailable."},
    },
)
async def create_checkout_session(
    order_id: int,
    user: UserModel = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> CheckoutSessionSchema:
    order = await _load_order(db, order_id, lock=True)
    # Someone else's order looks the same as a missing one.
    if order is None or order.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Order not found.")
    if order.status != OrderStatusEnum.PENDING:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Only a pending order can be paid (this order is {order.status.value}).",
        )
    if not order.items:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="This order has no movies left (they were removed from the catalog).",
        )

    if order.checkout_session_id:
        try:
            existing = await stripe_gateway.retrieve_checkout_session(settings, order.checkout_session_id)
        except stripe.StripeError as error:
            raise _payment_service_unavailable(order.id, error) from error
        if existing.status == "open":
            return CheckoutSessionSchema(checkout_url=existing.url, session_id=existing.id)
        if existing.status == "complete":
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail="This order has just been paid and the payment is being confirmed.",
            )

    order.total_amount = sum((item.price_at_order for item in order.items), Decimal("0"))

    try:
        session = await stripe_gateway.create_checkout_session(
            settings,
            order,
            idempotency_key=f"checkout-order-{order.id}-after-{order.checkout_session_id or 'none'}",
        )
    except stripe.StripeError as error:
        raise _payment_service_unavailable(order.id, error) from error

    order.checkout_session_id = session.id
    await db.commit()
    return CheckoutSessionSchema(checkout_url=session.url, session_id=session.id)


async def _refund_unapplied_payment(
    db: AsyncSession, settings: Settings, order: OrderModel, payment_intent_id: str, paid: Decimal
) -> None:
    try:
        await stripe_gateway.create_refund(settings, payment_intent_id)
    except stripe.StripeError as error:
        if getattr(error, "code", None) != "charge_already_refunded":
            logger.error("Could not refund payment %s for order %s: %s", payment_intent_id, order.id, error)
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                detail="The payment could not be refunded yet; Stripe will deliver the event again.",
            ) from error

    db.add(_new_payment(order, PaymentStatusEnum.REFUNDED, payment_intent_id, amount=paid))
    await db.commit()
    logger.warning(
        "Payment %s of %s for order %s was refunded: it could not be applied", payment_intent_id, paid, order.id
    )


async def _handle_paid(db: AsyncSession, settings: Settings, session: dict) -> None:
    order_id = _order_id_of(session)
    if order_id is None:
        return
    payment_intent = session.get("payment_intent")
    external_id = payment_intent or session["id"]
    if await _already_recorded(db, external_id):
        return

    order = await _load_order(db, order_id)
    if order is None:
        return

    paid = Decimal(session["amount_total"]) / 100
    if order.status != OrderStatusEnum.PENDING or paid != order.total_amount:
        if not payment_intent:
            logger.error("Order %s: a payment that cannot be applied came without a payment intent", order_id)
            return
        if order.status == OrderStatusEnum.PENDING:
            order.status = OrderStatusEnum.CANCELED
        await _refund_unapplied_payment(db, settings, order, payment_intent, paid)
        return

    db.add(_new_payment(order, PaymentStatusEnum.SUCCESSFUL, external_id))
    order.status = OrderStatusEnum.PAID

    await db.execute(
        delete(CartItemModel).where(
            CartItemModel.movie_id.in_([item.movie_id for item in order.items]),
            CartItemModel.cart_id.in_(select(CartModel.id).where(CartModel.user_id == order.user_id)),
        )
    )
    await db.commit()

    email = await db.scalar(select(UserModel.email).where(UserModel.id == order.user_id))
    if email:
        queue_task(send_payment_confirmation_email, email, order.id, str(order.total_amount))


async def _handle_expired(db: AsyncSession, session: dict) -> None:
    order_id = _order_id_of(session)
    if order_id is None or await _already_recorded(db, session["id"]):
        return

    order = await _load_order(db, order_id)
    if order is None or order.status != OrderStatusEnum.PENDING:
        return

    db.add(_new_payment(order, PaymentStatusEnum.CANCELED, session["id"]))
    await db.commit()


@router.post(
    "/webhook/",
    response_model=MessageResponseSchema,
    summary="Stripe Webhook",
    description="Called by Stripe, not by users. The signature is verified before anything is done.",
    responses={400: {"description": "Invalid payload or signature."}},
)
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(None, alias="Stripe-Signature"),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> MessageResponseSchema:
    payload = await request.body()

    try:
        stripe.WebhookSignature.verify_header(
            payload.decode("utf-8"),
            stripe_signature,
            settings.STRIPE_WEBHOOK_SECRET,
            tolerance=stripe.Webhook.DEFAULT_TOLERANCE,
        )
        event = json.loads(payload)
    except (ValueError, stripe.SignatureVerificationError) as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Invalid webhook payload or signature.") from error

    session = event["data"]["object"]
    if event["type"] == "checkout.session.completed" and session.get("payment_status") == "paid":
        await _handle_paid(db, settings, session)
    elif event["type"] == "checkout.session.expired":
        await _handle_expired(db, session)

    return MessageResponseSchema(message="ok")


@router.get("/", response_model=list[PaymentSchema], summary="My Payments")
async def list_my_payments(
    user: UserModel = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[PaymentModel]:
    result = await db.scalars(
        select(PaymentModel)
        .where(PaymentModel.user_id == user.id)
        .order_by(PaymentModel.created_at.desc(), PaymentModel.id.desc())
    )
    return list(result.all())


@router.get(
    "/all/",
    response_model=list[PaymentSchema],
    summary="All Payments (moderators)",
    description="Moderators and admins only. Filter by user, status and creation date.",
    dependencies=[Depends(require_group(UserGroupEnum.MODERATOR))],
    responses={403: {"description": "Not enough permissions."}},
)
async def list_all_payments(
    user_id: int | None = Query(None),
    payment_status: PaymentStatusEnum | None = Query(None, alias="status"),
    date_from: date | None = Query(None, description="Created on or after this date (UTC)"),
    date_to: date | None = Query(None, description="Created on or before this date (UTC)"),
    db: AsyncSession = Depends(get_db),
) -> list[PaymentModel]:
    filters = []
    if user_id is not None:
        filters.append(PaymentModel.user_id == user_id)
    if payment_status is not None:
        filters.append(PaymentModel.status == payment_status)
    if date_from is not None:
        filters.append(PaymentModel.created_at >= datetime.combine(date_from, time.min, timezone.utc))
    if date_to is not None:
        filters.append(PaymentModel.created_at < datetime.combine(date_to + timedelta(days=1), time.min, timezone.utc))
    result = await db.scalars(
        select(PaymentModel).where(*filters).order_by(PaymentModel.created_at.desc(), PaymentModel.id.desc())
    )
    return list(result.all())


@router.post(
    "/{payment_id}/refund/",
    response_model=PaymentSchema,
    summary="Refund a Payment (moderators)",
    description="Moderators and admins only. Refunds the payment in Stripe, marks it refunded "
    "and cancels the order, so the user can buy the movies again. The attempt is recorded first (the payment "
    "becomes refund_pending), so a failure halfway is never lost: repeating the request finishes it, and Stripe "
    "never refunds the same payment twice. A scheduled job also finishes refunds left pending.",
    dependencies=[Depends(require_group(UserGroupEnum.MODERATOR))],
    responses={
        400: {"description": "Only a successful payment, or one whose refund is pending, can be refunded."},
        403: {"description": "Not enough permissions."},
        404: {"description": "Payment not found."},
        500: {"description": "The refund was issued in Stripe but could not be recorded; repeat the request."},
        502: {"description": "The payment service is unavailable; the refund stays pending, repeat the request."},
    },
)
async def refund_payment(
    payment_id: int,
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> PaymentModel:
    payment = await db.get(PaymentModel, payment_id)
    if payment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Payment not found.")
    refundable = (PaymentStatusEnum.SUCCESSFUL, PaymentStatusEnum.REFUND_PENDING)
    if payment.status not in refundable or not payment.external_payment_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Only a successful payment, or one whose refund is pending, can be refunded.",
        )

    if payment.status == PaymentStatusEnum.SUCCESSFUL:
        payment.status = PaymentStatusEnum.REFUND_PENDING
        await db.commit()

    try:
        await finish_refund(db, settings, payment)
    except stripe.StripeError as error:
        logger.error("Stripe refund failed for payment %s: %s", payment_id, error)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail="The payment service is unavailable. The refund is pending: please repeat the request later.",
        ) from error
    except SQLAlchemyError as error:
        await db.rollback()
        logger.error("Payment %s was refunded in Stripe but the refund could not be recorded: %s", payment_id, error)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The refund was issued in Stripe but could not be recorded. "
            "Repeat the request to finish recording it.",
        ) from error
    return payment
