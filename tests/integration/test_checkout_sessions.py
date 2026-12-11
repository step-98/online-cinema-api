import stripe
from sqlalchemy import select

from src.models.orders import OrderModel
from tests.helpers import paid_event, signed_webhook

TOTAL_CENTS = 1499


async def checkout(client, user, order_id):
    return await client.post(f"/payments/orders/{order_id}/checkout/", headers=user.headers)


async def cancel(client, user, order_id):
    return await client.post(f"/orders/{order_id}/cancel/", headers=user.headers)


async def webhook(client, order_id, payment_intent):
    return await client.post("/payments/webhook/", **signed_webhook(paid_event(order_id, TOTAL_CENTS, payment_intent)))


async def stored_session_id(session_factory, order_id):
    async with session_factory() as session:
        return await session.scalar(select(OrderModel.checkout_session_id).where(OrderModel.id == order_id))


async def order_status(client, user, order_id):
    orders = (await client.get("/orders/", headers=user.headers)).json()
    return next(order["status"] for order in orders if order["id"] == order_id)


async def payment_statuses(client, user):
    return sorted(p["status"] for p in (await client.get("/payments/", headers=user.headers)).json())


async def test_asking_to_pay_twice_reuses_the_open_session(client, pending_order, user, stripe_mock, session_factory):
    first = await checkout(client, user, pending_order["id"])
    second = await checkout(client, user, pending_order["id"])

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert stripe_mock["checkout"] == [pending_order["id"]]  # Stripe was asked for one session only
    assert await stored_session_id(session_factory, pending_order["id"]) == first.json()["session_id"]


async def test_an_expired_session_is_replaced_by_a_new_one(client, pending_order, user, stripe_mock, session_factory):
    order_id = pending_order["id"]
    first = (await checkout(client, user, order_id)).json()
    stripe_mock["sessions"][first["session_id"]].status = "expired"

    second = await checkout(client, user, order_id)

    assert second.status_code == 200 and second.json()["session_id"] != first["session_id"]
    assert len(stripe_mock["checkout"]) == 2
    assert await stored_session_id(session_factory, order_id) == second.json()["session_id"]
    assert stripe_mock["keys"] == [
        f"checkout-order-{order_id}-after-none",
        f"checkout-order-{order_id}-after-{first['session_id']}",
    ]


async def test_a_paid_session_blocks_a_second_payment(client, pending_order, user, stripe_mock):
    first = (await checkout(client, user, pending_order["id"])).json()
    stripe_mock["sessions"][first["session_id"]].status = "complete"

    r = await checkout(client, user, pending_order["id"])

    assert r.status_code == 409
    assert len(stripe_mock["checkout"]) == 1


async def test_checkout_fails_cleanly_when_stripe_cannot_be_asked_about_the_old_session(
    client, pending_order, user, stripe_mock
):
    await checkout(client, user, pending_order["id"])
    stripe_mock["fail"]["retrieve"] = stripe.APIConnectionError("Stripe is down")

    r = await checkout(client, user, pending_order["id"])

    assert r.status_code == 502
    assert len(stripe_mock["checkout"]) == 1  # no second session was created behind our back


async def test_canceling_an_order_expires_its_open_session(client, pending_order, user, stripe_mock):
    session_id = (await checkout(client, user, pending_order["id"])).json()["session_id"]

    r = await cancel(client, user, pending_order["id"])

    assert r.status_code == 200
    assert stripe_mock["expire"] == [session_id]
    assert stripe_mock["sessions"][session_id].status == "expired"  # the payment link no longer works
    assert await order_status(client, user, pending_order["id"]) == "canceled"


async def test_an_order_without_a_session_is_canceled_without_calling_stripe(client, pending_order, user, stripe_mock):
    r = await cancel(client, user, pending_order["id"])

    assert r.status_code == 200 and stripe_mock["expire"] == []


async def test_canceling_works_when_the_session_is_already_closed(client, pending_order, user, stripe_mock):
    session_id = (await checkout(client, user, pending_order["id"])).json()["session_id"]
    stripe_mock["sessions"][session_id].status = "expired"

    r = await cancel(client, user, pending_order["id"])

    assert r.status_code == 200
    assert await order_status(client, user, pending_order["id"]) == "canceled"


async def test_the_order_stays_pending_when_its_session_cannot_be_closed(client, pending_order, user, stripe_mock):
    await checkout(client, user, pending_order["id"])
    stripe_mock["fail"]["expire"] = stripe.APIConnectionError("Stripe is down")

    r = await cancel(client, user, pending_order["id"])

    assert r.status_code == 502
    assert await order_status(client, user, pending_order["id"]) == "pending"  # not canceled while the link still works

    del stripe_mock["fail"]["expire"]
    assert (await cancel(client, user, pending_order["id"])).status_code == 200


async def test_a_payment_for_a_canceled_order_is_refunded(client, pending_order, user, stripe_mock):
    await checkout(client, user, pending_order["id"])
    await cancel(client, user, pending_order["id"])

    r = await webhook(client, pending_order["id"], "pi_late")

    assert r.status_code == 200
    assert stripe_mock["refund"] == ["pi_late"]
    assert await order_status(client, user, pending_order["id"]) == "canceled"  # the order is not revived
    assert await payment_statuses(client, user) == ["refunded"]

    await webhook(client, pending_order["id"], "pi_late")  # Stripe delivers the event a second time
    assert stripe_mock["refund"] == ["pi_late"]
    assert await payment_statuses(client, user) == ["refunded"]


async def test_a_failed_refund_makes_stripe_deliver_the_event_again(client, pending_order, user, stripe_mock):
    await cancel(client, user, pending_order["id"])
    stripe_mock["fail"]["refund"] = stripe.APIConnectionError("Stripe is down")

    failed = await webhook(client, pending_order["id"], "pi_late")

    assert failed.status_code == 502  # an error answer is what makes Stripe try again
    assert await payment_statuses(client, user) == []

    del stripe_mock["fail"]["refund"]
    retried = await webhook(client, pending_order["id"], "pi_late")
    assert retried.status_code == 200
    assert stripe_mock["refund"] == ["pi_late"]
    assert await payment_statuses(client, user) == ["refunded"]


async def test_a_second_payment_for_an_already_paid_order_is_refunded(client, pending_order, user, stripe_mock):
    await webhook(client, pending_order["id"], "pi_first")

    await webhook(client, pending_order["id"], "pi_second")  # paid again, through another session

    assert stripe_mock["refund"] == ["pi_second"]
    assert await order_status(client, user, pending_order["id"]) == "paid"
    assert await payment_statuses(client, user) == ["refunded", "successful"]
