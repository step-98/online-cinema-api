from types import SimpleNamespace

import pytest
import stripe
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.payments import PaymentModel, PaymentStatusEnum
from tests.helpers import paid_event, signed_webhook


@pytest.fixture
async def paid_payment(client, pending_order, user):
    await client.post("/payments/webhook/", **signed_webhook(paid_event(pending_order["id"], 1499, "pi_key")))
    return (await client.get("/payments/", headers=user.headers)).json()[0]["id"]


def stripe_refund_succeeds(monkeypatch):
    calls = []
    monkeypatch.setattr("stripe.Refund.create", lambda **kw: calls.append(kw) or SimpleNamespace(id="re_1"))
    return calls


async def payment_status(client, user):
    return (await client.get("/payments/", headers=user.headers)).json()[0]["status"]


async def set_status(session_factory, payment_id, new_status):
    async with session_factory() as session:
        await session.execute(update(PaymentModel).where(PaymentModel.id == payment_id).values(status=new_status))
        await session.commit()


async def test_the_refund_carries_a_stable_idempotency_key(client, paid_payment, moderator, monkeypatch):
    calls = stripe_refund_succeeds(monkeypatch)

    r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

    assert r.status_code == 200
    assert calls == [{"api_key": "sk_test_dummy", "payment_intent": "pi_key", "idempotency_key": "refund-pi_key"}]


async def test_the_attempt_is_recorded_before_stripe_is_asked(
    client, paid_payment, moderator, session_factory, monkeypatch
):
    seen = []

    async def spying_refund(settings, payment_intent_id):
        async with session_factory() as session:
            seen.append(await session.scalar(select(PaymentModel.status).where(PaymentModel.id == paid_payment)))

    monkeypatch.setattr("src.stripe_gateway.create_refund", spying_refund)

    r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

    assert r.status_code == 200 and r.json()["status"] == "refunded"
    assert seen == [PaymentStatusEnum.REFUND_PENDING]


async def test_a_database_failure_after_stripe_leaves_the_refund_pending_and_repeating_finishes_it(
    client, paid_payment, user, moderator, monkeypatch
):
    calls = stripe_refund_succeeds(monkeypatch)
    real_commit, state = AsyncSession.commit, {"calls": 0}

    async def commit_that_fails_when_recording_the_result(self):
        state["calls"] += 1
        if state["calls"] == 2:
            raise SQLAlchemyError("the database went away")
        return await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", commit_that_fails_when_recording_the_result)

    first = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)
    assert first.status_code == 500 and "Repeat the request" in first.json()["detail"]
    assert await payment_status(client, user) == "refund_pending"

    second = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)
    assert second.status_code == 200 and second.json()["status"] == "refunded"
    assert len(calls) == 2 and calls[0]["idempotency_key"] == calls[1]["idempotency_key"]


async def test_a_payment_already_refunded_in_stripe_is_just_recorded(
    client, paid_payment, user, moderator, monkeypatch
):
    def already_refunded(**kwargs):
        raise stripe.InvalidRequestError(
            "Charge has already been refunded.", param=None, code="charge_already_refunded"
        )

    monkeypatch.setattr("stripe.Refund.create", already_refunded)

    r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

    assert r.status_code == 200 and await payment_status(client, user) == "refunded"
    assert (await client.get("/orders/", headers=user.headers)).json()[0]["status"] == "canceled"


async def test_a_stripe_error_leaves_the_refund_pending_and_it_can_be_repeated(
    client, paid_payment, user, moderator, monkeypatch
):
    def no_such_payment(**kwargs):
        raise stripe.InvalidRequestError("No such payment_intent", param="payment_intent", code="resource_missing")

    monkeypatch.setattr("stripe.Refund.create", no_such_payment)
    failed = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)
    assert failed.status_code == 502
    assert await payment_status(client, user) == "refund_pending"

    stripe_refund_succeeds(monkeypatch)
    retried = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)
    assert retried.status_code == 200 and await payment_status(client, user) == "refunded"


async def test_only_a_successful_or_pending_payment_can_be_refunded(client, paid_payment, moderator, session_factory):
    for status_that_cannot_be_refunded in (PaymentStatusEnum.REFUNDED, PaymentStatusEnum.CANCELED):
        await set_status(session_factory, paid_payment, status_that_cannot_be_refunded)

        r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

        assert r.status_code == 400
