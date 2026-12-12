from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import stripe
from sqlalchemy import update

from src import tasks
from src.models.payments import PaymentModel, PaymentStatusEnum
from tests.helpers import paid_event, signed_webhook


@pytest.fixture
async def paid_payment(client, pending_order, user):
    await client.post("/payments/webhook/", **signed_webhook(paid_event(pending_order["id"], 1499, "pi_key")))
    return (await client.get("/payments/", headers=user.headers)).json()[0]["id"]


@pytest.fixture
def reconcile(monkeypatch, session_factory):

    @asynccontextmanager
    async def test_session():
        async with session_factory() as session:
            yield session

    async def keep_the_engine(*args):
        return None

    monkeypatch.setattr("src.tasks.get_db_contextmanager", test_session)
    monkeypatch.setattr("src.tasks.engine", SimpleNamespace(dispose=keep_the_engine))
    return tasks._reconcile_pending_refunds


async def set_status(session_factory, payment_id, new_status):
    async with session_factory() as session:
        await session.execute(update(PaymentModel).where(PaymentModel.id == payment_id).values(status=new_status))
        await session.commit()


async def payment_status(client, user):
    return (await client.get("/payments/", headers=user.headers)).json()[0]["status"]


async def test_the_job_finishes_a_refund_left_pending(
    client, paid_payment, user, stripe_mock, session_factory, reconcile
):
    await set_status(session_factory, paid_payment, PaymentStatusEnum.REFUND_PENDING)

    assert await reconcile() == 1

    assert stripe_mock["refund"] == ["pi_key"]
    assert await payment_status(client, user) == "refunded"
    assert (await client.get("/orders/", headers=user.headers)).json()[0]["status"] == "canceled"
    assert await reconcile() == 0  # nothing is left to finish


async def test_the_job_leaves_a_refund_pending_when_stripe_is_down(
    client, paid_payment, user, stripe_mock, session_factory, reconcile
):
    await set_status(session_factory, paid_payment, PaymentStatusEnum.REFUND_PENDING)
    stripe_mock["fail"]["refund"] = stripe.APIConnectionError("Stripe is down")

    assert await reconcile() == 0
    assert await payment_status(client, user) == "refund_pending"

    del stripe_mock["fail"]["refund"]
    assert await reconcile() == 1
    assert await payment_status(client, user) == "refunded"


async def test_the_job_ignores_payments_that_are_not_pending(client, paid_payment, user, stripe_mock, reconcile):
    assert await reconcile() == 0

    assert stripe_mock["refund"] == []
    assert await payment_status(client, user) == "successful"


def test_the_job_is_scheduled():
    from src.celery_app import celery_app

    entries = celery_app.conf.beat_schedule
    assert entries["reconcile-pending-refunds"]["task"] == "src.tasks.reconcile_pending_refunds"
    assert entries["reconcile-pending-refunds"]["schedule"] <= 900
